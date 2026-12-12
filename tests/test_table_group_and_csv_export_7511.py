from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.core.scenario_analysis import analyze_scenario
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_FILE
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.tasks.table_aggregation_runtime import csv_table_export_options, table_group_options
from tests.test_record_balance_7102 import csv as csv_load, env


@pytest.fixture
def runner(tmp_path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    scenario = {"id": "table_7511", "name": "Tabellentest", "steps": [], "options": {}}
    instance = ScenarioRunner(ScenarioRepository(paths), paths, scenario, output_stamp="20261128_134500")
    try:
        yield instance
    finally:
        instance.close()


def aggregation(operation, output, column=""):
    return {"operation": operation, "column": column, "output": output}


def group_step(groups, rules, input_name="input"):
    return {"id": "group", "name": "Gruppierung", "type": "table_group", "output": "grouped",
            "inputs": {"source": input_name}, "settings": {"group_columns": groups, "aggregations": rules}}


def export_step(input_name="input", step_id="export", **kwargs):
    return {"id": step_id, "name": step_id, "type": "csv_table_export", "output": "",
            "inputs": {"source": input_name}, "settings": kwargs}


def read_csv(path: Path, separator=";"):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream, delimiter=separator))


def test_sqlite_grouping_keeps_first_seen_order_exact_keys_and_all_distinct_values(runner):
    source = pd.DataFrame({
        "ID": pd.Series(["002", "001", "002", None, "  ", "002", "002", "002"], dtype="string"),
        "Ausrichtung": ["Hochformat", "Querformat", "Hochformat", "Hochformat", "Hochformat", "Hochformat", "Hochformat", "Querformat"],
        "Wert": pd.Series(["aa", "z", "b", "", "\t", "cc", "b", "a"], dtype="string"),
        "Betrag": pd.Series([5, 1, pd.NA, pd.NA, pd.NA, 3, 2, 8], dtype="Int64"),
    })
    runner.values["input"] = runner._store().from_frame(source, "source")
    rules = [aggregation("count_rows", "Zeilen"), aggregation("count_nonempty", "Mit Inhalt", "Wert"),
             aggregation("count_distinct", "Unterschiedliche", "Wert"), aggregation("sum", "Summe", "Betrag"),
             aggregation("min", "Kleinster Text", "Wert"), aggregation("max", "Größte Zahl", "Betrag")]
    result = runner._table_group(group_step(["ID", "Ausrichtung"], rules)).value
    frame = result.head()
    assert list(result.columns) == ["ID", "Ausrichtung", "Zeilen", "Mit Inhalt", "Unterschiedliche", "Summe", "Kleinster Text", "Größte Zahl"]
    assert frame["ID"].fillna("LEER").tolist() == ["002", "001", "LEER", "002"]
    assert frame["Zeilen"].tolist() == [4, 1, 2, 1]
    assert frame["Unterschiedliche"].tolist() == [3, 1, 0, 1]
    assert frame["Mit Inhalt"].tolist() == [4, 1, 0, 1]
    assert frame["Summe"].fillna(-1).tolist() == [10, 1, -1, 8]
    assert frame["Kleinster Text"].fillna("LEER").tolist() == ["aa", "z", "LEER", "a"]
    assert frame["Größte Zahl"].fillna(-1).tolist() == [5, 1, -1, 8]
    assert result.logical_types["ID"] == "text"
    assert result.logical_types["Summe"] == result.logical_types["Zeilen"] == "integer"


def test_empty_table_has_global_zero_and_no_keyed_groups(runner):
    runner.values["input"] = pd.DataFrame({"Betrag": pd.Series([], dtype="Int64")})
    rules = [aggregation("count_rows", "Zeilen"), aggregation("sum", "Summe", "Betrag")]
    global_result = runner._table_group(group_step([], rules)).value
    assert global_result.head()["Zeilen"].tolist() == [0]
    assert global_result.head()["Summe"].isna().all()
    assert runner._table_group(group_step(["Betrag"], rules)).value.empty


def test_text_numbers_need_explicit_conversion_for_sum_and_conflicts_are_rejected(runner):
    runner.values["input"] = pd.DataFrame({"ID": ["001", "10"]})
    with pytest.raises(ValueError, match="vor der Summenbildung"):
        runner._table_group(group_step([], [aggregation("sum", "Summe", "ID")]))
    with pytest.raises(ValueError, match="mehrfach"):
        table_group_options(group_step(["ID"], [aggregation("count_rows", "ID")])["settings"])
    with pytest.raises(ValueError, match="Eingabespalte"):
        table_group_options(group_step([], [aggregation("max", "Maximum")])["settings"])


def test_disk_chunks_group_without_distinct_cap(runner):
    store = runner._store()
    table = store.new_name("input")
    for start in range(0, 12_000, 400):
        data = [{"Gruppe": f"{index % 20:03d}", "Wert": f"{index:06d}"} for index in range(start, start + 400)]
        store.append_frame(table, pd.DataFrame(data), create=start == 0)
    runner.values["input"] = store.ref(table)
    out = runner._table_group(group_step(["Gruppe"], [aggregation("count_distinct", "Anzahl", "Wert")])).value
    assert out.row_count == 20
    assert out.head(20)["Anzahl"].tolist() == [600] * 20


def test_csv_exports_one_file_preserving_unicode_ids_and_embedded_newlines(runner):
    frame = pd.DataFrame({"ID": ["00012", "01"], "Text": ['Grüße; "Öl"\r\nNeue Zeile', None],
                          PROVENANCE_SOURCE_FILE: ["privat", "privat"]})
    runner.values["input"] = runner._store().from_frame(frame, "input")
    outcome = runner._csv_table_export(export_step())
    path = outcome.result_file
    assert path.name == "tabelle_20261128_134500.csv"
    assert list(path.parent.glob("*.csv")) == [path]
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert read_csv(path) == [["ID", "Text"], ["00012", 'Grüße; "Öl"\r\nNeue Zeile'], ["01", ""]]


def test_preview_has_no_file_and_csv_handles_column_selection_custom_char_and_no_header(runner):
    runner.values["input"] = pd.DataFrame({"ID": ["001", "002"], "Zeile": ["a|b", "c"]})
    step = export_step(output_file_name="auswahl", encoding="utf-8", include_header=False,
                       delimiter_mode="custom", custom_delimiter="|", selected_columns=["Zeile", "ID"])
    runner.preview_mode = True
    result = runner._csv_table_export(step)
    folder = runner.repository.results_dir(runner.scenario_id)
    assert result.result_file is None and not list(folder.glob("*.csv"))
    assert list(result.value.columns) == ["Zeile", "ID"]
    runner.preview_mode = False
    path = runner._csv_table_export(step).result_file
    assert path.name == "auswahl.csv"
    assert not path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert read_csv(path, "|") == [["a|b", "001"], ["c", "002"]]


def test_empty_headerless_export_still_uses_the_requested_encoding(runner):
    runner.values["input"] = pd.DataFrame({"ID": pd.Series([], dtype="string")})
    step = export_step(include_header=False)
    file = runner._csv_table_export(step).result_file
    assert file.read_bytes() == b"\xef\xbb\xbf"
    assert read_csv(file) == []


def test_cancelled_csv_keeps_previous_file_and_leaves_no_staging(runner):
    runner.values["input"] = pd.DataFrame({"ID": ["01", "02", "03"]})
    folder = runner.repository.results_dir(runner.scenario_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "test.csv"
    path.write_bytes(b"Bestand")
    with pytest.raises(FileExistsError):
        runner._csv_table_export(export_step(output_file_name="test.csv"))
    cancelled = iter([False, False, True])
    runner.cancel_check = lambda: next(cancelled, True)
    with pytest.raises(ScenarioCancelled):
        runner._csv_table_export(export_step(output_file_name="test.csv", overwrite=True))
    assert path.read_bytes() == b"Bestand"
    assert not list(folder.glob(".rf_csv_table_*.tmp"))


@pytest.mark.parametrize("name", ["../Tabelle.csv", "C:\\Tabelle.csv", "Tabelle.xlsx", "NUL.csv", "bad?.csv", "{date}.csv"])
def test_csv_export_rejects_invalid_file_names(name):
    with pytest.raises(ValueError):
        csv_table_export_options({"output_file_name": name})


def test_grouped_csv_scenario_tracks_all_origin_rows_and_one_output_file(tmp_path):
    data = tmp_path / "source.csv"
    data.write_text("Gruppe;Text\nB;Hund\nA;Katze\nB;Maus\nB;Hund\n", encoding="utf-8")
    steps = [csv_load("input", data, ["Gruppe", "Text"]),
             group_step(["Gruppe"], [aggregation("count_rows", "Zeilen"), aggregation("count_distinct", "Werte", "Text")]),
             export_step("grouped", output_file_name="auswertung.csv")]
    instance = env(tmp_path, steps, "group_and_csv")
    try:
        run = instance.run()
    finally:
        instance.close()
    assert run["status"] == "success", run.get("error")
    report = run["datensatzbilanz"]["exports"][0]
    assert report["status"] == "OK", report
    assert (report["source_rows"], report["included"], report["rows"], report["created_files"]) == (4, 4, 2, 1)
    assert read_csv(Path(report["file"])) == [["Gruppe", "Zeilen", "Werte"], ["B", "3", "2"], ["A", "1", "1"]]


def test_preflight_detects_duplicate_and_existing_csv_table_destinations(tmp_path):
    data = tmp_path / "source.csv"
    data.write_text("Name\nAnna\n", encoding="utf-8")
    sources = csv_load("input", data, ["Name"])
    first = export_step(output_file_name="bereits.csv")
    second = export_step(step_id="second", output_file_name="bereits.csv")
    (tmp_path / "bereits.csv").write_bytes(b"Bestand")
    scenario = {"id": "check", "name": "Prüfung", "steps": [sources, first, second], "options": {}}
    issues = analyze_scenario(scenario, results_dir=tmp_path)
    assert {issue.code for issue in issues if issue.severity == "error"} >= {"duplicate_output", "output_exists_no_overwrite"}
