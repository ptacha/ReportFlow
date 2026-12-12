
"""Real source pipelines preserve numeric precision and expose useful error coordinates."""
from __future__ import annotations
import copy
import csv
from pathlib import Path

import pytest

from app.calculation_numeric import checked_operation
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES

BIG = 9007199254740993


def task(kind, name, source=None, inputs=None, **settings):
    options = copy.deepcopy(STEP_TEMPLATES[kind])
    options.update(settings)
    return {"id": name, "name": name, "type": kind, "output": name,
            "inputs": inputs if inputs is not None else ({"source": source} if source else {}),
            "settings": options}


def source(folder, role, headers, rows):
    path = folder / (role + ".csv")
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        writer.writerow(headers)
        writer.writerows(rows)
    step = task("csv_load", role, file=str(path), csv_format_mode="manual", encoding="utf-8-sig",
                delimiter=";", header_mode="first_row", discovered_columns=headers, selected_columns=headers)
    step["schema"] = headers
    return step, path


def run_pipeline(folder, steps, last_reference, columns):
    output = folder / "must_not_publish.xlsx"
    steps = [*steps, task("excel_export", "export", inputs={"source": last_reference},
                         output_file_name=str(output), overwrite=True, include_run_info=False,
                         sheets=[{"input": "source", "sheet_name": "Result",
                                  "selected_columns": columns, "rename_columns": {}}])]
    paths = AppPaths(folder, folder / "data", folder / "data/scenarios", folder / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    scenario = {"id": "transform_errors", "name": "Transform errors",
                "options": {"chunk_rows": 500}, "steps": steps}
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="checked")
    try:
        result = runner.run()
        assert result["status"] == "error", result
        assert not output.exists()
        assert result["result_files"] == []
        return result
    finally:
        runner.close()


@pytest.mark.parametrize("left,right", [(BIG, 1), (-BIG, 1), (BIG, 2), (BIG, -2)])
def test_large_integer_division_rejects_digit_loss(left, right):
    with pytest.raises(ValueError, match="verlustfrei") as error:
        checked_operation(left, right, "div")
    assert "Ganzzahlberechnung" in str(error.value)


@pytest.mark.parametrize("left,right,op,expected", [
    (1, 3, "div", 1 / 3), (3, 2, "div", 1.5), (3, 0.5, "add", 3.5),
    (BIG, 3, "div", 3002399751580331.0), (1e100, 2, "div", 5e99),
])
def test_representable_and_ordinary_fractional_arithmetic_is_preserved(left, right, op, expected):
    assert checked_operation(left, right, op) == expected


@pytest.mark.parametrize("op", ["add", "sub", "mul", "div"])
def test_mixed_float_cannot_first_round_an_exact_large_integer(op):
    with pytest.raises(ValueError, match="verlustfrei"):
        checked_operation(BIG, 0.5, op)


def test_late_division_precision_error_stops_before_text_and_excel_publication(tmp_path):
    rows = [[f"r{i}", "2"] for i in range(1, 501)] + [["last", str(BIG)]]
    raw, path = source(tmp_path, "raw", ["ID", "N"], rows)
    before = path.read_bytes()
    typed = task("convert_data_type", "typed", "raw", rules=[{"column": "N", "operations": ["to_integer"]}])
    calculated = task("calculated_or_conditional_column", "calculated", "typed",
                      calculations=[{"name": "Result", "rows": [
                          {"kind": "column", "column": "N", "operation": "div"},
                          {"kind": "constant", "value": "1", "operation": ""},
                      ]}])
    text = task("convert_data_type", "text", "calculated",
                rules=[{"column": "Result", "operations": ["to_string"]}])
    result = run_pipeline(tmp_path, [raw, typed, calculated, text], "text", ["ID", "Result"])
    message = result["error"]["message"]
    for token in ("Result", "Zeile 501", "raw.csv", "Quellzeile 502", "verlustfrei"):
        assert token in message, message
    assert [step["status"] for step in result["steps"]][-3:] == ["error", "skipped", "skipped"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation,bad", [
    ("to_integer", "bad"), ("to_float", "bad"), ("to_date", "31.02.2026"), ("to_boolean", "maybe"),
])
def test_late_conversion_error_includes_exact_file_row_column_and_remedy(tmp_path, operation, bad):
    valid = {"to_integer": "2", "to_float": "2,5", "to_date": "20.10.2026", "to_boolean": "ja"}[operation]
    raw, path = source(tmp_path, "raw", ["ID", "N"], [[f"r{i}", valid] for i in range(1, 501)] + [["bad", bad]])
    before = path.read_bytes()
    typed = task("convert_data_type", "typed", "raw", rules=[{"column": "N", "operations": [operation]}])
    result = run_pipeline(tmp_path, [raw, typed], "typed", ["ID", "N"])
    message = result["error"]["message"]
    for token in ('Spalte "N"', "Eingabezeile 501", "Quellzeile 502", "raw.csv", bad, "Quelldaten korrigieren"):
        assert token in message, message
    assert path.read_bytes() == before


def test_normalized_join_duplicates_show_original_keys_files_and_rows(tmp_path):
    left, left_path = source(tmp_path, "left", ["K", "L"], [["123", "left"]])
    right, right_path = source(tmp_path, "right", ["K", "R"], [["00123", "first"], ["123", "second"]])
    before = {p: p.read_bytes() for p in (left_path, right_path)}
    joined = task("data_join", "joined", inputs={"left": "left", "right": "right"},
                  keys=[{"left_column": "K", "right_column": "K",
                         "left_transformations": ["remove_leading_zeros"],
                         "right_transformations": ["remove_leading_zeros"]}], multiple_matches="error")
    result = run_pipeline(tmp_path, [left, right, joined], "joined", ["K", "R"])
    message = result["error"]["message"]
    for token in ("Vergleichsschlüssel", "00123", "123", "right.csv", "Quellzeile 2", "Quellzeile 3", "mehrere Treffer"):
        assert token in message, message
    assert "__ReportFlow_" not in message
    assert all(path.read_bytes() == old for path, old in before.items())


def consolidation_steps(tmp_path, values, missing=False):
    steps = []
    for index, value in enumerate(values, 1):
        step, _path = source(tmp_path, f"source{index}", ["K", "V"], [["A", value]])
        steps.append(step)
    settings = dict(keys=[{f"source_{index}": "MISSING" if missing and index == 2 else "K"
                           for index in range(1, len(values) + 1)}],
                    key_transformations=[], merge_key_columns=True,
                    prefix_source_columns=False, value_conflict="error")
    steps.append(task("multi_source_consolidate", "consolidated",
                      inputs={f"source_{index}": f"source{index}" for index in range(1, len(values) + 1)},
                      **settings))
    return steps


def test_consolidation_conflict_samples_include_different_value_even_after_three_equal_sources(tmp_path):
    result = run_pipeline(tmp_path, consolidation_steps(tmp_path, ["first", "first", "first", "different"]),
                          "consolidated", ["K", "V"])
    message = result["error"]["message"]
    for token in ('Spalte "V"', '"K"="A"', "first", "different", "source1.csv", "source4.csv", "Quellzeile 2", "Quelldaten prüfen"):
        assert token in message, message
    assert "__ReportFlow_" not in message


def test_consolidation_missing_column_hides_private_fields_and_identifies_source(tmp_path):
    result = run_pipeline(tmp_path, consolidation_steps(tmp_path, ["one", "two"], missing=True),
                          "consolidated", ["K", "V"])
    message = result["error"]["message"]
    for token in ("MISSING", "source_2", "source2.csv", "Verfügbar: K, V", "Spaltenauswahl"):
        assert token in message, message
    assert "__ReportFlow_" not in message
    assert not message.startswith("'")



def test_consolidation_duplicate_in_second_source_keeps_original_row_provenance(tmp_path):
    first, _first_path = source(tmp_path, "first", ["K", "V"], [["A", "one"]])
    second, _second_path = source(tmp_path, "second", ["K", "V"], [["A", "two"], ["A", "three"]])
    consolidated = task(
        "multi_source_consolidate", "consolidated",
        inputs={"source_1": "first", "source_2": "second"},
        keys=[{"source_1": "K", "source_2": "K"}], key_transformations=[],
        merge_key_columns=True, prefix_source_columns=False,
    )
    result = run_pipeline(tmp_path, [first, second, consolidated], "consolidated", ["K", "V"])
    message = result["error"]["message"]
    for token in ("Doppelte Schlüssel", "Datenquelle 2", '"K"="A"', "second.csv",
                  "Quellzeile 2", "Quellzeile 3", "Entfernung von Duplikaten"):
        assert token in message, message
    assert "__ReportFlow_" not in message

