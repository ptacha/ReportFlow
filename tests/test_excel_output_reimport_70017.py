"""A workbook exported earlier in the scenario can be re-imported later."""
from __future__ import annotations

import copy
from pathlib import Path

from openpyxl import load_workbook

from app.core.scenario_analysis import analyze_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def _steps(csv_file: Path, staging: Path, final: Path) -> list[dict]:
    load_csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    load_csv_settings.update(file=str(csv_file), discovered_columns=["Name"], selected_columns=["Name"])
    export_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    export_settings.update(
        output_file_name=str(staging), include_run_info=False, overwrite=True,
        sheets=[{"input": "source", "sheet_name": "Daten", "selected_columns": ["Name"],
                 "rename_columns": {}}],
    )
    reload_settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
    reload_settings.update(file=str(staging), sheet="Daten", add_source_sheet_column=False,
                           discovered_columns=["Name"])
    final_settings = copy.deepcopy(export_settings)
    final_settings.update(output_file_name=str(final), sheets=[
        {"input": "source", "sheet_name": "Bearbeitet", "selected_columns": ["Name"], "rename_columns": {}}
    ])
    return [
        {"id": "csv", "type": "csv_load", "name": "CSV", "output": "csv_data", "inputs": {},
         "settings": load_csv_settings, "schema": ["Name"]},
        {"id": "excel1", "type": "excel_export", "name": "Excel 1", "output": "stage_table",
         "inputs": {"source": "csv_data"}, "settings": export_settings, "schema": ["Name"]},
        {"id": "load_stage", "type": "excel_load", "name": "Zwischenstand einlesen", "output": "imported",
         "inputs": {}, "settings": reload_settings, "schema": ["Name"]},
        {"id": "filter", "type": "filter_rows", "name": "Weiterverarbeitung", "output": "filtered",
         "inputs": {"source": "imported"}, "settings": {"conditions": [
             {"column": "Name", "operator": "equals", "value": "Anna"}
         ]}, "schema": ["Name"]},
        {"id": "excel2", "type": "excel_export", "name": "Excel 2", "output": "final_table",
         "inputs": {"source": "filtered"}, "settings": final_settings, "schema": ["Name"]},
    ]


def test_preflight_allows_later_excel_import_of_not_yet_created_output(tmp_path: Path):
    csv_file = tmp_path / "daten.csv"
    csv_file.write_text("Name\nAnna\nBernd\n", encoding="utf-8")
    stage, final = tmp_path / "zwischenstand.xlsx", tmp_path / "ergebnis.xlsx"
    scenario = {"id": "stage", "name": "Excel-Kette", "steps": _steps(csv_file, stage, final)}
    assert not stage.exists()
    issues = analyze_scenario(scenario, check_local_paths=True, results_dir=tmp_path)
    assert not [i for i in issues if i.severity == "error"], issues
    assert not final.exists()


def test_end_to_end_excel_export_then_import_then_second_export(tmp_path: Path):
    csv_file = tmp_path / "daten.csv"
    csv_file.write_text("Name\nAnna\nBernd\n", encoding="utf-8")
    stage, final = tmp_path / "zwischenstand.xlsx", tmp_path / "ergebnis.xlsx"
    scenario = {"id": "reimport_70017", "name": "Excel-Kette", "options": {}, "steps": _steps(csv_file, stage, final)}
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    repo = ScenarioRepository(paths)
    assert not [i for i in analyze_scenario(scenario, results_dir=repo.results_dir(scenario["id"]), paths=paths)
                if i.severity == "error"]
    runner = ScenarioRunner(repo, paths, scenario, run_id="import_from_earlier_export")
    try:
        outcome = runner.run()
    finally:
        runner.close()
    assert outcome["status"] == "success", outcome.get("error")
    assert stage.is_file() and final.is_file()
    wb = load_workbook(stage, read_only=True, data_only=True)
    try:
        assert list(wb["Daten"].values) == [("Name",), ("Anna",), ("Bernd",)]
    finally:
        wb.close()
    wb = load_workbook(final, read_only=True, data_only=True)
    try:
        assert list(wb["Bearbeitet"].values) == [("Name",), ("Anna",)]
    finally:
        wb.close()


def test_preflight_does_not_allow_missing_source_before_its_export(tmp_path: Path):
    csv_file = tmp_path / "input.csv"
    csv_file.write_text("Name\nAnna\n", encoding="utf-8")
    stage = tmp_path / "not_yet.xlsx"
    scenario = {"steps": _steps(csv_file, stage, tmp_path / "result.xlsx")}
    items = scenario["steps"]
    scenario["steps"] = [items[0], items[2], items[1], items[3], items[4]]
    issues = analyze_scenario(scenario, require_export=False, results_dir=tmp_path)
    assert any(i.code == "missing_source" and str(stage) in i.message for i in issues)


def test_two_exports_targeting_same_path_still_blocked(tmp_path: Path):
    csv_file = tmp_path / "input.csv"
    csv_file.write_text("Name\nAnna\n", encoding="utf-8")
    stage = tmp_path / "same.xlsx"
    scenario = {"steps": _steps(csv_file, stage, stage)}
    issues = analyze_scenario(scenario, results_dir=tmp_path)
    conflicts = [i for i in issues if i.code == "duplicate_output"]
    assert len(conflicts) == 1
    assert "Excel 1" in conflicts[0].message and "Excel 2" in conflicts[0].message
    assert str(stage) in conflicts[0].message


def test_dynamic_template_does_not_pretend_a_static_missing_file_is_generated(tmp_path: Path):
    csv_file = tmp_path / "input.csv"
    csv_file.write_text("Name\nAnna\n", encoding="utf-8")
    scenario = {"steps": _steps(csv_file, tmp_path / "ergebnis_{datetime}.xlsx", tmp_path / "final.xlsx")}
    scenario["steps"][2]["settings"]["file"] = str(tmp_path / "ergebnis_{datetime}.xlsx")
    issues = analyze_scenario(scenario, results_dir=tmp_path)
    assert any(i.code == "missing_source" for i in issues)
