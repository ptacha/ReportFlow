"""Real source, conversion, JOIN and Excel chains preserve typed key decisions."""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


LARGE = 9007199254740993


def task(kind, name, inputs=None, **settings):
    options = copy.deepcopy(STEP_TEMPLATES[kind])
    options.update(settings)
    return {"id": name, "name": name, "type": kind, "output": name,
            "inputs": inputs or {}, "settings": options}


def source(name, path, columns):
    return task("csv_load", name, file=str(path), csv_format_mode="manual",
                encoding="utf-8-sig", delimiter=";", header_mode="first_row",
                discovered_columns=columns, selected_columns=columns)


def integer(name, previous):
    return task("convert_data_type", name, {"source": previous},
                rules=[{"column": "K", "operations": ["to_integer"]}])


def joined(name, left, right, *, mode="error", left_operations=(), right_operations=()):
    return task("data_join", name, {"left": left, "right": right}, join_type="left",
                keys=[{"left_column": "K", "right_column": "K",
                       "left_transformations": list(left_operations),
                       "right_transformations": list(right_operations)}],
                multiple_matches=mode, unmatched_output=name + "_left_unmatched",
                right_unmatched_output=name + "_right_unmatched")


def exported(name, path, sheets):
    return task("excel_export", name, {role: value for role, value, _label, _columns in sheets},
                output_file_name=str(path), overwrite=True, include_run_info=False,
                sheets=[{"input": role, "sheet_name": label, "selected_columns": columns,
                         "rename_columns": {}}
                        for role, _value, label, columns in sheets])


def runner_for(tmp_path, steps):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Typed JOIN pipeline")
    scenario["steps"] = steps
    return ScenarioRunner(repository, paths, scenario, run_id="typed_join_pipeline")


def assert_ledger_ok(result):
    ledger = result["datensatzbilanz"]
    assert ledger["status"] == "OK", ledger
    assert ledger["exports"], ledger
    assert all(item["status"] == "OK" and item["unexplained"] == 0
               for item in ledger["exports"]), ledger
    return ledger


def sheet_rows(workbook, name):
    return list(workbook[name].iter_rows(values_only=True))


def test_csv_integer_key_requires_explicit_text_normalization_and_exports_exact_source_text(tmp_path):
    left = tmp_path / "left.csv"
    right = tmp_path / "right.csv"
    left.write_text("K;Original;L\n123;00123;plain\n"
                    f"{LARGE};00017;large\n7;00007;left-only\n", encoding="utf-8-sig")
    right.write_text("K;R\n123;plain-match\n00123;padded-unmatched\n"
                     f"{LARGE};large-match\n8;right-only\n", encoding="utf-8-sig")
    before = {path: path.read_bytes() for path in (left, right)}
    output = tmp_path / "typed_join.xlsx"
    steps = [source("left", left, ["K", "Original", "L"]),
             source("right", right, ["K", "R"]), integer("typed_left", "left"),
             joined("strict", "typed_left", "right"),
             joined("text_key", "typed_left", "right", left_operations=["to_string"]),
             exported("excel", output, [
                 ("source", "text_key", "Joined", ["Original", "L", "K_right", "R"]),
                 ("sheet_2", "strict_left_unmatched", "StrictLeft", ["Original", "L"]),
                 ("sheet_3", "strict_right_unmatched", "StrictRight", ["K", "R"]),
                 ("sheet_4", "text_key_right_unmatched", "TextRight", ["K", "R"]),
             ])]
    runner = runner_for(tmp_path, steps)
    try:
        result = runner.run()
        assert result["status"] == "warning", result
        assert_ledger_ok(result)
        assert runner.values["left"].head(10)["K"].tolist() == ["123", str(LARGE), "7"]
        assert runner.values["left"].logical_types["K"] == "text"
        assert runner.values["typed_left"].logical_types["K"] == "integer"
        assert runner.values["typed_left"].head(10)["K"].tolist() == [123, LARGE, 7]
        strict = runner.values["strict"].head(10)
        assert strict["K"].tolist() == [123, LARGE, 7]
        assert strict["R"].isna().all()
        assert runner.values["strict_left_unmatched"].row_count == 3
        assert runner.values["strict_right_unmatched"].row_count == 4
        normalized = runner.values["text_key"].head(10)
        assert normalized["K"].tolist() == [123, LARGE, 7]
        assert normalized["K_right"].iloc[:2].tolist() == ["123", str(LARGE)]
        assert normalized["R"].iloc[:2].tolist() == ["plain-match", "large-match"]
        assert pd.isna(normalized["R"].iloc[2])
        assert runner.values["text_key_left_unmatched"].head(10)["K"].tolist() == [7]
        assert runner.values["text_key_right_unmatched"].head(10)["K"].tolist() == ["00123", "8"]
        workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
        try:
            assert sheet_rows(workbook, "Joined") == [
                ("Original", "L", "K_right", "R"),
                ("00123", "plain", "123", "plain-match"),
                ("00017", "large", str(LARGE), "large-match"),
                ("00007", "left-only", None, None),
            ]
            assert sheet_rows(workbook, "StrictLeft") == [
                ("Original", "L"), ("00123", "plain"), ("00017", "large"),
                ("00007", "left-only"),
            ]
            assert sheet_rows(workbook, "StrictRight") == [
                ("K", "R"), ("123", "plain-match"), ("00123", "padded-unmatched"),
                (str(LARGE), "large-match"), ("8", "right-only"),
            ]
            assert sheet_rows(workbook, "TextRight") == [
                ("K", "R"), ("00123", "padded-unmatched"), ("8", "right-only"),
            ]
        finally:
            workbook.close()
        assert all(path.read_bytes() == content for path, content in before.items())
    finally:
        runner.close()


def test_duplicate_keys_created_by_normalization_stop_pipeline_without_mutating_inputs(tmp_path):
    left = tmp_path / "left.csv"
    right = tmp_path / "right.csv"
    left.write_text(f"K;L\n00123;left\n{LARGE};large\n", encoding="utf-8-sig")
    right.write_text(f"K;R\n00123;first\n123;second\n{LARGE};large\n", encoding="utf-8-sig")
    before = {path: path.read_bytes() for path in (left, right)}
    output = tmp_path / "must_not_publish.xlsx"
    steps = [source("left", left, ["K", "L"]), source("right", right, ["K", "R"]),
             joined("duplicate_join", "left", "right", left_operations=["remove_leading_zeros"],
                    right_operations=["remove_leading_zeros"]),
             exported("excel", output, [("source", "duplicate_join", "Data", ["K", "L", "R"])])]
    runner = runner_for(tmp_path, steps)
    try:
        result = runner.run()
        assert result["status"] == "error", result
        assert "Doppelte Schlüssel in der Hilfstabelle" in str(result["error"])
        assert "duplicate_join" not in runner.values
        assert not output.exists()
        assert runner.values["left"].head(10)["K"].tolist() == ["00123", str(LARGE)]
        assert runner.values["right"].head(10)["K"].tolist() == ["00123", "123", str(LARGE)]
        assert all(path.read_bytes() == content for path, content in before.items())
    finally:
        runner.close()


@pytest.mark.parametrize("mode,expected", [("first", "first"), ("last", "last")])
def test_three_csv_sources_typed_first_last_and_explicit_text_join_have_complete_ledger(tmp_path, mode, expected):
    left = tmp_path / "left.csv"
    right = tmp_path / "right.csv"
    third = tmp_path / "third.csv"
    left.write_text("K;Original\n1;00001\n2;00002\n", encoding="utf-8-sig")
    right.write_text("K;R\n1;first\n1;last\n2;two\n", encoding="utf-8-sig")
    third.write_text("K;Extra\n1;third-one\n2;third-two\n", encoding="utf-8-sig")
    before = {path: path.read_bytes() for path in (left, right, third)}
    output = tmp_path / f"three_sources_{mode}.xlsx"
    steps = [source("left", left, ["K", "Original"]), source("right", right, ["K", "R"]),
             source("third", third, ["K", "Extra"]), integer("left_integer", "left"),
             integer("right_integer", "right"),
             joined("first_join", "left_integer", "right_integer", mode=mode),
             joined("second_join", "first_join", "third", left_operations=["to_string"]),
             exported("excel", output, [("source", "second_join", "Data", ["Original", "R", "Extra"])])]
    runner = runner_for(tmp_path, steps)
    try:
        result = runner.run()
        assert result["status"] == "success", result
        ledger = assert_ledger_ok(result)
        report = ledger["exports"][0]
        assert (report["source_rows"], report["included"], report["excluded"], report["rows"]) == (7, 6, 1, 2)
        first_join = runner.values["first_join"].head(10)
        assert first_join["K"].tolist() == [1, 2]
        assert first_join["R"].tolist() == [expected, "two"]
        assert runner.values["right_integer"].head(10)["R"].tolist() == ["first", "last", "two"]
        assert runner.values["second_join"].head(10)["Extra"].tolist() == ["third-one", "third-two"]
        workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
        try:
            assert sheet_rows(workbook, "Data") == [
                ("Original", "R", "Extra"), ("00001", expected, "third-one"),
                ("00002", "two", "third-two"),
            ]
        finally:
            workbook.close()
        assert all(path.read_bytes() == content for path, content in before.items())
    finally:
        runner.close()
