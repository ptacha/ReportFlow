"""Excel exports must receive unique filenames before they are executed."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.scenario_analysis import analyze_scenario
from app.excel_output_names import unique_excel_output_name
from app.paths import AppPaths


def test_two_default_exports_keep_the_shared_timestamp_but_get_distinct_names(tmp_path):
    existing = ["ergebnis_{datetime}.xlsx"]
    second = unique_excel_output_name("ergebnis_{datetime}.xlsx", existing, results_dir=tmp_path)
    third = unique_excel_output_name("ergebnis_{datetime}.xlsx", existing + [second], results_dir=tmp_path)
    assert second == "ergebnis_{datetime}_2.xlsx"
    assert third == "ergebnis_{datetime}_3.xlsx"

    scenario = {"steps": [
        {"id": "a", "name": "Excel 1", "type": "excel_export", "settings": {"output_file_name": existing[0]}},
        {"id": "b", "name": "Excel 2", "type": "excel_export", "settings": {"output_file_name": second}},
        {"id": "c", "name": "Excel 3", "type": "excel_export", "settings": {"output_file_name": third}},
    ]}
    assert not [i for i in analyze_scenario(scenario, results_dir=tmp_path)
                if i.code == "duplicate_output"]


def test_collision_is_based_on_actual_destination_not_display_spelling(tmp_path):
    result_dir = tmp_path / "results"
    assert unique_excel_output_name(
        "berichte/Report.xlsx", ["berichte/../berichte/report.XLSX"],
        results_dir=result_dir,
    ) == "berichte/Report_2.xlsx"
    assert unique_excel_output_name(
        "Report", ["Report.xlsx"], results_dir=result_dir,
    ) == "Report_2.xlsx"
    assert unique_excel_output_name(
        "berichte/Report.xlsx", ["other/Report.xlsx"], results_dir=result_dir,
    ) == "berichte/Report.xlsx"


def test_explicit_output_directories_and_data_tokens(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "data" / "logs", True)
    results = tmp_path / "data" / "scenarios" / "example" / "results"
    first = "{DATA_DIR}/reports/final_{datetime}.xlsx"
    assert unique_excel_output_name(first, [first], paths=paths, results_dir=results) == "{DATA_DIR}/reports/final_{datetime}_2.xlsx"
    assert unique_excel_output_name(first, ["final_{datetime}.xlsx"], paths=paths, results_dir=results) == first


def test_does_not_change_unrelated_or_invalid_filenames(tmp_path):
    assert unique_excel_output_name("My Output.xlsx", ["Other.xlsx"], results_dir=tmp_path) == "My Output.xlsx"
    assert unique_excel_output_name("", ["Other.xlsx"], results_dir=tmp_path) == ""
    assert unique_excel_output_name("final.csv", ["final.csv"], results_dir=tmp_path) == "final.csv"
    # A collision does not depend on whether a similarly-named file exists
    # on disk. Overwrite policy remains an independent setting.
    (tmp_path / "existing.xlsx").write_bytes(b"anything")
    assert unique_excel_output_name("existing.xlsx", [], results_dir=tmp_path) == "existing.xlsx"


def test_previously_saved_duplicate_is_still_reported_until_edited(tmp_path):
    scenario = {"steps": [
        {"id": "a", "name": "Excel 1", "type": "excel_export", "settings": {"output_file_name": "same.xlsx"}},
        {"id": "b", "name": "Excel 2", "type": "excel_export", "settings": {"output_file_name": "same.xlsx"}},
    ]}
    assert any(i.code == "duplicate_output" for i in analyze_scenario(scenario, results_dir=tmp_path))
    scenario["steps"][1]["settings"]["output_file_name"] = unique_excel_output_name(
        "same.xlsx", ["same.xlsx"], results_dir=tmp_path,
    )
    assert not any(i.code == "duplicate_output" for i in analyze_scenario(scenario, results_dir=tmp_path))


def test_settings_editor_prefills_second_filename_and_corrects_manual_duplicate(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import StepDialog

    app = QApplication.instance() or QApplication(["reportflow-test"])
    dialog = StepDialog(None, [], existing_excel_output_names=["ergebnis_{datetime}.xlsx"], excel_output_results_dir=tmp_path)
    try:
        dialog._select_type("excel_export")
        dialog._go_next()
        editor = dialog._settings_pages["excel_export"].widgets["output_file_name"]
        assert editor.text() == "ergebnis_{datetime}_2.xlsx"
        editor.setText("ergebnis_{datetime}.xlsx")
        editor.editingFinished.emit()
        assert editor.text() == "ergebnis_{datetime}_2.xlsx"
    finally:
        dialog.close()
        app.processEvents()


def test_existing_second_editor_repairs_default_on_open(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.models import new_step
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import StepDialog
    app = QApplication.instance() or QApplication(["reportflow-test"])
    step = new_step("excel_export", dict(STEP_TEMPLATES["excel_export"]))
    dialog = StepDialog(step, [], existing_excel_output_names=["ergebnis_{datetime}.xlsx"], excel_output_results_dir=tmp_path)
    try:
        editor = dialog._settings_pages["excel_export"].widgets["output_file_name"]
        assert editor.text() == "ergebnis_{datetime}_2.xlsx"
    finally:
        dialog.close()
        app.processEvents()


def test_runner_reserves_distinct_exports_using_the_same_datetime(tmp_path):
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    first = "ergebnis_{datetime}.xlsx"
    second = unique_excel_output_name(first, [first], paths=paths,
                                      results_dir=repo.results_dir("one"))
    scenario = {"id": "one", "name": "Two exports", "steps": [
        {"id": "excel_1", "type": "excel_export", "settings": {"output_file_name": first}},
        {"id": "excel_2", "type": "excel_export", "settings": {"output_file_name": second}},
    ], "options": {}}
    runner = ScenarioRunner(repo, paths, scenario, run_id="two_exports")
    try:
        runner._plan_and_reserve_outputs()
        assert runner._planned_output_paths["excel_1"].name == f"ergebnis_{runner._run_output_stamp}.xlsx"
        assert runner._planned_output_paths["excel_2"].name == f"ergebnis_{runner._run_output_stamp}_2.xlsx"
    finally:
        runner.close()


def test_two_excel_exports_create_two_workbooks_in_one_run(tmp_path):
    import copy
    from openpyxl import load_workbook
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository
    from app.task_catalog import STEP_TEMPLATES

    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    repo = ScenarioRepository(paths)
    csv_path = tmp_path / "source.csv"
    csv_path.write_text("Name\nAnna\n", encoding="utf-8")
    settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    settings.update(file=str(csv_path), discovered_columns=["Name"], selected_columns=["Name"])
    excel1 = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel1.update(output_file_name="ergebnis_{datetime}.xlsx", include_run_info=False, overwrite=True,
                  sheets=[{"input": "source", "sheet_name": "Daten", "selected_columns": ["Name"],
                           "rename_columns": {}}])
    excel2 = copy.deepcopy(excel1)
    excel2["output_file_name"] = unique_excel_output_name(
        excel1["output_file_name"], [excel1["output_file_name"]],
        paths=paths, results_dir=repo.results_dir("two"),
    )
    scenario = {"id": "two", "name": "Two Excel files", "options": {}, "steps": [
        {"id": "csv", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "source",
         "schema": ["Name"], "settings": settings},
        {"id": "excel1", "name": "Excel 1", "type": "excel_export", "inputs": {"source": "source"},
         "output": "out1", "schema": ["Name"], "settings": excel1},
        {"id": "excel2", "name": "Excel 2", "type": "excel_export", "inputs": {"source": "source"},
         "output": "out2", "schema": ["Name"], "settings": excel2},
    ]}
    runner = ScenarioRunner(repo, paths, scenario, run_id="run_two_exports")
    try:
        result = runner.run()
        assert result["status"] == "success", result.get("error")
        assert len(result["result_files"]) == 2
        assert {Path(p).name for p in result["result_files"]} == {
            f"ergebnis_{runner._run_output_stamp}.xlsx",
            f"ergebnis_{runner._run_output_stamp}_2.xlsx",
        }
        for output in result["result_files"]:
            book = load_workbook(output, read_only=True, data_only=True)
            try:
                assert list(book.active.values) == [("Name",), ("Anna",)]
            finally:
                book.close()
    finally:
        runner.close()
