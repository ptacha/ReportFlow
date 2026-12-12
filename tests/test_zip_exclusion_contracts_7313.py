"""ZIP exclusion reports remain regular sources throughout a scenario."""
from __future__ import annotations

import copy
import zipfile
from pathlib import Path

import pytest

from app.core.scenario_analysis import analyze_scenario, ordered_output_refs, unused_result_refs
from app.core.scenario_validation import validate_scenario
from app.dependencies import (
    can_swap_with_next, preview_dependency_steps, step_order_is_dependency_safe, step_outputs,
)
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema, output_schemas_for_step, recalculate_scenario_schemas
from app.source_exclusions import EXCLUDED_SCHEMA
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVNAME, DATEINAME_IM_ARCHIV, ZIP_CONTENT_SCHEMA
from app.task_catalog import STEP_TEMPLATES
from app.texts_de import task_output_values


def zip_step(source: Path, *, report: str = "omitted") -> dict:
    return {
        "id": "zip", "name": "ZIP-Dateiliste", "type": "zip_content",
        "inputs": {}, "output": "members",
        "settings": {
            **copy.deepcopy(STEP_TEMPLATES["zip_content"]),
            "source_directory": str(source), "excluded_paths": [], "excluded_output": report,
        },
    }


def report_consumer() -> dict:
    return {
        "id": "sort", "name": "Sort exclusions", "type": "sort_rows",
        "inputs": {"source": "omitted"}, "output": "sorted",
        "settings": {"columns": [{"column": "_Service.Pfad", "ascending": True}]},
    }


def test_zip_report_has_schema_and_can_feed_a_following_task(tmp_path):
    step = zip_step(tmp_path)
    consumer = report_consumer()
    scenario = {"steps": [step, consumer]}
    assert validate_scenario(scenario, require_export=False) == []
    assert step_outputs(step) == {"members", "omitted"}
    assert ordered_output_refs(step) == ["members", "omitted"]
    assert infer_step_schema(step, {}) == ZIP_CONTENT_SCHEMA
    schemas = output_schemas_for_step(step, ZIP_CONTENT_SCHEMA, {})
    assert schemas == {"members": ZIP_CONTENT_SCHEMA, "omitted": EXCLUDED_SCHEMA}
    recalculate_scenario_schemas(scenario)
    assert consumer["schema"] == EXCLUDED_SCHEMA
    issues = analyze_scenario(scenario, require_export=False, check_local_paths=False)
    assert not [issue for issue in issues if issue.severity == "error"]


def test_zip_report_dependency_controls_preview_and_task_order(tmp_path):
    unrelated = {"id": "unused", "name": "Other", "type": "file_list",
                 "inputs": {}, "output": "other", "settings": {"source_directory": str(tmp_path)}}
    step, consumer = zip_step(tmp_path), report_consumer()
    assert preview_dependency_steps([unrelated, step, consumer], "sort") == [step, consumer]
    assert step_order_is_dependency_safe([step, consumer])
    assert not step_order_is_dependency_safe([consumer, step])
    assert not can_swap_with_next([step, consumer], 0)


def test_zip_report_has_a_distinct_visible_output_and_unused_detection(tmp_path):
    step = zip_step(tmp_path)
    assert task_output_values("zip_content", step["settings"]) == [
        "Ergebnistabelle wird erstellt", "Ausgeschlossene Einträge",
    ]
    assert [reference for _producer, reference in unused_result_refs({"steps": [step]})] == [
        "members", "omitted",
    ]
    assert [reference for _producer, reference in unused_result_refs({"steps": [step, report_consumer()]})] == [
        "members", "sorted",
    ]


def test_zip_report_disabled_does_not_advertise_an_extra_table(tmp_path):
    step = zip_step(tmp_path, report="")
    assert step_outputs(step) == {"members"}
    assert ordered_output_refs(step) == ["members"]
    assert output_schemas_for_step(step, ZIP_CONTENT_SCHEMA, {}) == {"members": ZIP_CONTENT_SCHEMA}
    assert task_output_values("zip_content", step["settings"]) == ["Ergebnistabelle wird erstellt"]


@pytest.mark.parametrize("other_output", ["members", "omitted"])
def test_zip_extra_output_cannot_collide_with_an_existing_table(tmp_path, other_output):
    step = zip_step(tmp_path)
    other = {"id": "other", "name": "Other", "type": "file_list", "inputs": {},
             "output": other_output, "settings": {"source_directory": str(tmp_path)}}
    errors = validate_scenario({"steps": [step, other]}, require_export=False)
    assert any("bereits" in error for error in errors)


def test_zip_extra_output_cannot_reuse_its_primary_name(tmp_path):
    step = zip_step(tmp_path, report="members")
    errors = validate_scenario({"steps": [step]}, require_export=False)
    assert any("Zusätzliche Ergebnistabelle" in error and "bereits vorhanden" in error for error in errors)


@pytest.mark.parametrize("rules, message", [
    ({"folder": "x"}, "Tabelle"),
    ([{"type": "folder", "path": ""}], "Pfad fehlt"),
    ([{"type": "member", "path": "inside.zip/path.txt"}], "Datei oder Ordner"),
])
def test_zip_invalid_exclusion_rules_block_execution(tmp_path, rules, message):
    step = zip_step(tmp_path)
    step["settings"]["excluded_paths"] = rules
    errors = validate_scenario({"steps": [step]}, require_export=False)
    assert any(message in error for error in errors)


def make_runner(tmp_path: Path, steps: list[dict]) -> ScenarioRunner:
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    return ScenarioRunner(repo, paths, {
        "id": "zip_exclusion_contracts", "name": "ZIP exclusions", "steps": steps, "options": {},
    }, run_id="zip_contract_run")


def zip_fixture(tmp_path: Path) -> tuple[dict, Path]:
    source = tmp_path / "archives"
    source.mkdir()
    with zipfile.ZipFile(source / "keep.zip", "w") as handle:
        handle.writestr("folder/read.txt", "included")
    omitted = source / "skip.zip"
    omitted.write_bytes(b"This excluded archive must never be opened")
    step = zip_step(source)
    step["settings"]["excluded_paths"] = [{"type": "file", "path": str(omitted)}]
    return step, omitted


def test_zip_report_is_usable_through_preview_dependency_execution(tmp_path):
    step, omitted = zip_fixture(tmp_path)
    runner = make_runner(tmp_path, [step, report_consumer()])
    try:
        result = runner.preview("sort", full_file_references=True)
        assert result["status"] == "success", result
        assert result["columns"] == EXCLUDED_SCHEMA
        assert result["preview_frame"]["_Service.Pfad"].tolist() == [str(omitted)]
        assert not result["warnings"]
    finally:
        runner.close()


@pytest.mark.parametrize("unused_folder", ["", "removed_folder"])
def test_zip_task_previews_archive_paths_from_previous_task(tmp_path, unused_folder):
    step, omitted = zip_fixture(tmp_path)
    listing = {
        "id": "files", "name": "Dateiliste", "type": "file_list",
        "inputs": {}, "output": "files",
        "settings": {"source_directory": str(omitted.parent)},
    }
    step["inputs"]["source"] = "files"
    step["settings"]["source_directory"] = str(tmp_path / unused_folder) if unused_folder else ""
    runner = make_runner(tmp_path, [listing, step])
    try:
        assert validate_scenario(runner.scenario, require_export=False) == []
        issues = analyze_scenario(runner.scenario, require_export=False, paths=runner.paths)
        assert not [issue for issue in issues if issue.severity == "error"]
        result = runner.preview("zip", full_file_references=True)
        assert result["status"] == "success", result
        assert result["columns"] == ZIP_CONTENT_SCHEMA
        assert result["preview_frame"][ARCHIVNAME].tolist() == ["keep.zip"]
        assert not result["warnings"]
    finally:
        runner.close()


def test_zip_main_and_exclusion_tables_export_together_in_complete_scenario(tmp_path):
    step, omitted = zip_fixture(tmp_path)
    workbook_path = tmp_path / "zip_and_excluded.xlsx"
    export = {
        "id": "excel", "name": "Excel", "type": "excel_export",
        "inputs": {"source": "members", "excluded": "omitted"}, "output": "exported",
        "settings": {
            **copy.deepcopy(STEP_TEMPLATES["excel_export"]),
            "output_file_name": str(workbook_path), "overwrite": True, "include_run_info": False,
            "sheets": [
                {"input": "source", "sheet_name": "Archivinhalt",
                 "selected_columns": [ARCHIVNAME, DATEINAME_IM_ARCHIV], "rename_columns": {}},
                {"input": "excluded", "sheet_name": "Ausgeschlossen",
                 "selected_columns": EXCLUDED_SCHEMA, "rename_columns": {}},
            ],
        },
    }
    runner = make_runner(tmp_path, [step, export])
    try:
        assert validate_scenario(runner.scenario) == []
        result = runner.run()
        assert result["status"] in {"success", "warning"}, result
        assert not any("Beschädigtes ZIP" in str(warning) for warning in result.get("warnings", []))
        workbook = import_openpyxl().load_workbook(workbook_path, read_only=True)
        try:
            assert list(workbook["Archivinhalt"].values) == [
                (ARCHIVNAME, DATEINAME_IM_ARCHIV), ("keep.zip", "read.txt"),
            ]
            rows = list(workbook["Ausgeschlossen"].values)
            assert rows == [tuple(EXCLUDED_SCHEMA), ("Datei", str(omitted), "Datei ausgeschlossen")]
        finally:
            workbook.close()
    finally:
        runner.close()
