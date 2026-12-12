"""Regressions for task-local file/folder exclusions and optional Excel output."""
from __future__ import annotations

import copy
import zipfile
from pathlib import Path

import pandas as pd

from app.core.execution import StepOutcome
from app.dependencies import step_outputs, step_order_is_dependency_safe
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import output_schemas_for_step
from app.source_exclusions import EXCLUDED_SCHEMA, SourceExclusionMatcher
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.core.scenario_validation import validate_scenario


def make_runner(tmp_path: Path) -> ScenarioRunner:
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "exclude_7009", "name": "Exclude", "steps": [], "options": {}}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="exclude_7009")


def rules(*pairs: tuple[str, Path]) -> list[dict[str, str]]:
    return [{"type": kind, "path": str(path)} for kind, path in pairs]


def file_settings(source: Path, excluded, *, enabled=True):
    return {
        **copy.deepcopy(STEP_TEMPLATES["file_list"]),
        "source_directory": str(source), "recursive": True,
        "include_extensions": [".pdf"],
        "excluded_paths": excluded,
        "excluded_output": "omitted" if enabled else "",
    }


def csv_settings(source: Path, excluded, *, enabled=True):
    return {
        **copy.deepcopy(STEP_TEMPLATES["csv_merge"]),
        "source_directory": str(source), "recursive": True,
        "discovered_columns": ["ID"], "selected_columns": ["ID"],
        "excluded_paths": excluded,
        "excluded_output": "omitted" if enabled else "",
    }


def frames(runner: ScenarioRunner, result: StepOutcome):
    assert isinstance(result, StepOutcome)
    return runner._store().head(result.value, 100), runner._store().head(result.extras["omitted"], 100)


def test_file_list_skips_entire_folder_and_exact_file_and_reports_only_encountered(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    excluded_dir = source / "Archiv"
    excluded_dir.mkdir()
    (excluded_dir / "inside.pdf").write_text("skip", encoding="utf8")
    allowed_dir = source / "Archiv2026"
    allowed_dir.mkdir()
    (allowed_dir / "visible.pdf").write_text("keep", encoding="utf8")
    single = source / "omit.pdf"
    single.write_text("skip", encoding="utf8")
    (source / "ignored.txt").write_text("irrelevant", encoding="utf8")
    runner = make_runner(tmp_path)
    try:
        settings = file_settings(source, rules(("folder", excluded_dir), ("file", single)))
        main, excluded = frames(runner, runner._file_list({"output": "files", "settings": settings}))
        assert main["_Service.Dateiname"].tolist() == ["visible.pdf"]
        assert set(excluded["_Service.Pfad"]) == {str(excluded_dir), str(single)}
        assert set(excluded["_Service.Typ"]) == {"Ordner", "Datei"}
        assert all("inside.pdf" not in item for item in excluded["_Service.Pfad"])
        assert excluded.columns.tolist() == EXCLUDED_SCHEMA
    finally:
        runner.close()


def test_file_list_report_is_optional_and_old_configuration_unchanged(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "good.pdf").touch()
    omitted = source / "omit.pdf"
    omitted.touch()
    runner = make_runner(tmp_path)
    try:
        no_report = runner._file_list({"output": "files", "settings": file_settings(source, rules(("file", omitted)), enabled=False)})
        assert not isinstance(no_report, StepOutcome)
        assert runner._store().head(no_report, 5)["_Service.Dateiname"].tolist() == ["good.pdf"]
        legacy = runner._file_list({"output": "legacy", "settings": {
            "source_directory": str(source), "recursive": True,
            "include_extensions": [".pdf"], "exclude_extensions": [],
        }})
        assert not isinstance(legacy, StepOutcome)
        assert legacy.row_count == 2
    finally:
        runner.close()


def test_csv_merge_prunes_folder_and_excluded_file_before_reading(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    excluded_dir = source / "archiv"
    excluded_dir.mkdir()
    (excluded_dir / "broken.csv").write_text("broken\x00file", encoding="utf8")
    skipped = source / "skip.csv"
    skipped.write_text("malformed\x00\x00", encoding="utf8")
    (source / "good.csv").write_text("ID\n42\n", encoding="utf8")
    runner = make_runner(tmp_path)
    try:
        settings = csv_settings(source, rules(("folder", excluded_dir), ("file", skipped)))
        main, excluded = frames(runner, runner._csv_merge({"output": "merged", "inputs": {}, "settings": settings}))
        assert main["ID"].tolist() == ["42"]
        assert set(excluded["_Service.Pfad"]) == {str(excluded_dir), str(skipped)}
    finally:
        runner.close()


def test_csv_merge_exclusions_apply_to_prior_file_list_not_zip_members(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    direct = source / "direct.csv"
    direct.write_text("ID\n01\n", encoding="utf8")
    other = source / "other.csv"
    other.write_text("ID\n02\n", encoding="utf8")
    archive = source / "archive.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("nested/direct.csv", "ID\n03\n")
    runner = make_runner(tmp_path)
    try:
        input_frame = pd.DataFrame({"Vollständiger Pfad": [str(direct), str(other)]})
        runner.values["file_list"] = runner._persist_tabular_value(input_frame, "paths")
        settings = csv_settings(source, rules(("file", direct)))
        main, omitted = frames(runner, runner._csv_merge({
            "inputs": {"source": "file_list"}, "output": "merged", "settings": settings,
        }))
        assert main["ID"].tolist() == ["02"]
        assert omitted["_Service.Pfad"].tolist() == [str(direct)]
        # The exclusion is explicitly NOT applied to member paths in ZIP archives.
        runner.values["zip_list"] = runner._persist_tabular_value(pd.DataFrame({
            "Archivpfad": [str(archive)], "Pfad im Archiv": ["nested/direct.csv"],
        }), "zip_paths")
        zip_settings = csv_settings(source, rules(("file", direct), ("folder", source)))
        zipped = runner._csv_merge({
            "inputs": {"source": "zip_list"}, "output": "zipped", "settings": zip_settings,
        })
        zip_main, zip_excluded = frames(runner, zipped)
        assert zip_main["ID"].tolist() == ["03"]
        assert zip_excluded.empty
    finally:
        runner.close()


def test_excluding_all_csv_still_generates_report_and_empty_main(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    file = source / "only.csv"
    file.write_text("ID\n12\n", encoding="utf8")
    runner = make_runner(tmp_path)
    try:
        main, omitted = frames(runner, runner._csv_merge({
            "inputs": {}, "output": "merge", "settings": csv_settings(source, rules(("file", file))),
        }))
        assert main.empty
        assert main.columns.tolist() == ["ID"]
        assert omitted["_Service.Pfad"].tolist() == [str(file)]
    finally:
        runner.close()


def test_report_output_is_available_as_standard_excel_source(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "included.pdf").touch()
    omitted = source / "skip.pdf"
    omitted.touch()
    runner = make_runner(tmp_path)
    try:
        file_step = {"id": "list", "type": "file_list", "output": "files", "inputs": {},
                     "settings": file_settings(source, rules(("file", omitted)))}
        assert step_outputs(file_step) == {"files", "omitted"}
        assert output_schemas_for_step(file_step, ["_Service.Dateiname"], {})["omitted"] == EXCLUDED_SCHEMA
        assert step_order_is_dependency_safe([file_step, {"type": "excel_export", "inputs": {"source": "omitted"}}])
        result = runner._file_list(file_step)
        assert isinstance(result, StepOutcome)
        runner.values["omitted"] = result.extras["omitted"]
        excel_step = {
            "id": "excel", "type": "excel_export", "output": "xlsx",
            "inputs": {"source": "omitted"},
            "settings": {
                **copy.deepcopy(STEP_TEMPLATES["excel_export"]),
                "output_file_name": str(tmp_path / "omitted.xlsx"),
                "include_run_info": False, "overwrite": True,
                "sheets": [{"input": "source", "sheet_name": "Ausgeschlossene Einträge",
                            "selected_columns": EXCLUDED_SCHEMA, "rename_columns": {}}],
            },
        }
        workbook_path = runner._excel_export(excel_step).result_file
        workbook = import_openpyxl().load_workbook(workbook_path, read_only=True)
        try:
            sheet = workbook["Ausgeschlossene Einträge"]
            assert [sheet.cell(1, c).value for c in range(1, 4)] == EXCLUDED_SCHEMA
            assert sheet.cell(2, 2).value == str(omitted)
        finally:
            workbook.close()
    finally:
        runner.close()


def test_same_output_name_and_malformed_exclusions_are_rejected(tmp_path: Path):
    first = {"id": "s1", "name": "Liste", "type": "file_list", "inputs": {},
             "output": "dup", "settings": file_settings(tmp_path, [], enabled=True)}
    first["settings"]["excluded_output"] = "dup"
    errors = validate_scenario({"steps": [first]}, require_export=False)
    assert any("bereits vorhanden" in error for error in errors)
    first["settings"]["excluded_output"] = "excluded"
    first["settings"]["excluded_paths"] = [{"type": "folder", "path": ""}]
    errors = validate_scenario({"steps": [first]}, require_export=False)
    assert any("Pfad fehlt" in error for error in errors)


def test_folder_exclusion_does_not_match_sibling_prefix(tmp_path: Path):
    root = tmp_path / "folders"
    root.mkdir()
    included = root / "Archiv2026"
    included.mkdir()
    excluded = root / "Archiv"
    excluded.mkdir()
    matcher = SourceExclusionMatcher({"excluded_paths": rules(("folder", excluded))}, lambda path: Path(path))
    assert matcher.reason(excluded / "a.pdf") == "Ordner ausgeschlossen"
    assert matcher.reason(included / "a.pdf") == ""


def test_complete_scenario_exports_main_and_excluded_tables(tmp_path: Path):
    source = tmp_path / "input"
    source.mkdir()
    (source / "read.pdf").touch()
    excluded_file = source / "skip.pdf"
    excluded_file.touch()
    runner = make_runner(tmp_path)
    workbook_path = tmp_path / "both.xlsx"
    runner.scenario["steps"] = [
        {
            "id": "source", "name": "Dateiliste", "type": "file_list", "inputs": {},
            "output": "files", "settings": file_settings(source, rules(("file", excluded_file))),
        },
        {
            "id": "excel", "name": "Excel", "type": "excel_export",
            "inputs": {"source": "files", "excluded": "omitted"},
            "output": "exported",
            "settings": {
                **copy.deepcopy(STEP_TEMPLATES["excel_export"]),
                "output_file_name": str(workbook_path),
                "include_run_info": False, "overwrite": True,
                "sheets": [
                    {"input": "source", "sheet_name": "Dateien", "selected_columns": ["_Service.Dateiname"],
                     "rename_columns": {}},
                    {"input": "excluded", "sheet_name": "Ausgeschlossene Einträge",
                     "selected_columns": EXCLUDED_SCHEMA, "rename_columns": {}},
                ],
            },
        },
    ]
    try:
        assert validate_scenario(runner.scenario) == []
        result = runner.run()
        assert result["status"] in {"success", "warning"}
        workbook = import_openpyxl().load_workbook(workbook_path, read_only=True)
        try:
            assert workbook["Dateien"]["A2"].value == "read.pdf"
            assert workbook["Ausgeschlossene Einträge"]["B2"].value == str(excluded_file)
        finally:
            workbook.close()
    finally:
        runner.close()
