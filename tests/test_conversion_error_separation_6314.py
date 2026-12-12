from __future__ import annotations

import copy
import tempfile
from pathlib import Path

import pandas as pd

from app.conversion_errors import (
    conversion_error_diagnostic_columns,
    conversion_error_schema,
)
from app.core.execution import StepOutcome
from app.core.scenario_validation import validate_scenario
from app.dependencies import step_outputs
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.schema import output_schemas_for_step
from app.storage import ScenarioRepository
from app.texts_de import task_output_values


def _runner():
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "convert_separate", "name": "Convert separate", "steps": [], "options": {}}
    return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="convert_separate")


def _separate_settings(output: str = "conversion_errors") -> dict:
    settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
    settings.update({
        "rules": [
            {"column": "Datum", "operations": ["to_date"]},
            {"column": "Zahl", "operations": ["to_integer"]},
        ],
        "source_date_format": "%d.%m.%Y",
        "target_date_format": "%d.%m.%Y",
        "conversion_error_mode": "separate",
        "conversion_error_output": output,
    })
    return settings


def test_template_and_dialog_offer_separate_error_rows_mode() -> None:
    assert STEP_TEMPLATES["convert_data_type"]["conversion_error_output"] == ""
    dialogs = (Path(__file__).parents[1] / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    assert '("Fehlerhafte Zeilen aussondern", "separate")' in dialogs
    assert 'Konvertierungsfehler_{suffix}' in dialogs


def test_separate_output_participates_in_dependencies_schema_and_display() -> None:
    step = {
        "id": "step_x",
        "type": "convert_data_type",
        "inputs": {"source": "src"},
        "output": "clean",
        "settings": _separate_settings("errors"),
    }
    assert step_outputs(step) == {"clean", "errors"}
    schemas = output_schemas_for_step(step, ["Datum", "Zahl"], {"src": ["Datum", "Zahl"]})
    assert schemas["clean"] == ["Datum", "Zahl"]
    assert schemas["errors"] == conversion_error_schema(["Datum", "Zahl"])
    assert task_output_values("convert_data_type", step["settings"], result_text="Ergebnis") == [
        "Ergebnis",
        "Konvertierungsfehler",
    ]


def test_validation_rejects_missing_or_duplicate_conversion_error_output() -> None:
    base = {
        "id": "s",
        "name": "S",
        "type": "convert_data_type",
        "inputs": {"source": "src"},
        "output": "clean",
        "schema": ["Datum"],
        "settings": _separate_settings(""),
    }
    source = {"id": "a", "name": "A", "type": "file_list", "inputs": {}, "output": "src", "settings": {"source_directory": "."}}
    scenario = {"id": "x", "name": "X", "steps": [source, base]}
    errors = validate_scenario(scenario, require_export=False)
    assert any("Ausgabetabelle für ausgesonderte Konvertierungsfehler fehlt" in error for error in errors)

    base["settings"]["conversion_error_output"] = "clean"
    errors = validate_scenario(scenario, require_export=False)
    assert any("Zusätzliche Ergebnistabelle 'clean' ist bereits vorhanden" in error for error in errors)


def test_separate_mode_keeps_clean_rows_and_extracts_full_bad_rows_with_diagnostics() -> None:
    temp, runner = _runner()
    try:
        frame = pd.DataFrame({
            "ID": [1, 2, 3, 4],
            "Datum": ["01.01.2026", "kein datum", "02.01.2026", "auch falsch"],
            "Zahl": ["10", "20", "x", "1,5"],
            "Quelldatei": ["a.csv", "b.csv", "c.csv", "d.csv"],
            "Quellpfad": [r"C:\\A\\a.csv", r"C:\\B\\b.csv", r"C:\\C\\c.csv", r"C:\\D\\d.csv"],
        })
        source = runner._persist_tabular_value(frame, "src")
        runner.values["src"] = source
        outcome = runner._convert_data_types({
            "id": "convert",
            "name": "Typen",
            "inputs": {"source": "src"},
            "output": "clean",
            "settings": _separate_settings("errors"),
        })
        assert isinstance(outcome, StepOutcome)
        clean = outcome.value.head(20)
        assert clean["ID"].tolist() == [1]
        assert clean["Datum"].iloc[0].isoformat() == "2026-01-01"
        assert clean["Zahl"].tolist() == [10]

        errors = outcome.extras["errors"].head(20)
        diag = conversion_error_diagnostic_columns(frame.columns)
        # Row 4 has two independent errors, so its complete original row is
        # intentionally present twice with different diagnostic columns.
        assert errors[diag["row"]].tolist() == [2, 3, 4, 4]
        assert errors[diag["column"]].tolist() == ["Datum", "Zahl", "Datum", "Zahl"]
        assert errors["Quelldatei"].tolist() == ["b.csv", "c.csv", "d.csv", "d.csv"]
        assert errors["Quellpfad"].tolist()[-1].endswith(r"D\\d.csv")
        assert errors[diag["value"]].tolist() == ["kein datum", "x", "auch falsch", "1,5"]
        assert errors[diag["target_type"]].tolist() == ["Datum", "Ganzzahl", "Datum", "Ganzzahl"]
        assert all(str(value).strip() for value in errors[diag["message"]].tolist())
        assert runner.current_step_warnings
        assert "3 fehlerhafte Zeile(n) ausgesondert" in runner.current_step_warnings[0]
        assert "4 Konvertierungsfehler" in runner.current_step_warnings[0]
    finally:
        runner.close()
        temp.cleanup()


def test_separate_mode_logs_hint_when_source_identity_columns_are_missing() -> None:
    temp, runner = _runner()
    try:
        source = runner._persist_tabular_value(pd.DataFrame({"Datum": ["falsch"], "Zahl": ["1"]}), "src")
        runner.values["src"] = source
        outcome = runner._convert_data_types({
            "inputs": {"source": "src"}, "output": "clean", "settings": _separate_settings("errors")
        })
        assert isinstance(outcome, StepOutcome)
        assert any("keine internen Herkunftsdaten" in line for line in runner.log_messages)
        assert any("Konvertierungsfehler: Eingabezeile 1" in line for line in runner.log_messages)
    finally:
        runner.close()
        temp.cleanup()


def test_error_reporting_does_not_reuse_stale_source_from_previous_step() -> None:
    runner_source = (Path(__file__).parents[1] / "app" / "runner.py").read_text(encoding="utf-8")
    logging_source = (Path(__file__).parents[1] / "app" / "core" / "run_logging.py").read_text(encoding="utf-8")
    assert runner_source.count("self.current_source_label = ''") >= 2
    assert '"input_references": dict((step or {}).get("inputs", {}) or {})' in logging_source
    assert '"version": APP_VERSION' in logging_source


def test_full_run_continues_with_warning_and_records_error_checkpoint() -> None:
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    repo = ScenarioRepository(paths)
    source_file = root / "input.csv"
    source_file.write_text("Datum;Zahl\n01.01.2026;1\nfalsch;2\n", encoding="utf-8")

    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update({
        "file": str(source_file),
        "delimiter": ";",
        "discovered_columns": ["Datum", "Zahl"],
        "selected_columns": ["Datum", "Zahl"],
    })
    convert_settings = _separate_settings("conversion_errors")
    excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel_settings.update({
        "output_file_name": str(root / "result.xlsx"),
        "overwrite": True,
        "include_run_info": False,
        "sheets": [{
            "input": "source",
            "sheet_name": "Ergebnis",
            "selected_columns": ["Datum", "Zahl"],
            "selected_columns_order": ["Datum", "Zahl"],
            "rename_columns": {},
        }],
    })
    scenario = {
        "id": "full_separate",
        "name": "Full separate",
        "options": {},
        "steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "src", "schema": ["Datum", "Zahl"], "settings": csv_settings},
            {"id": "2", "name": "Typen", "type": "convert_data_type", "inputs": {"source": "src"}, "output": "clean", "schema": ["Datum", "Zahl"], "settings": convert_settings},
            {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "clean"}, "output": "excel_result", "schema": ["Datum", "Zahl"], "settings": excel_settings},
        ],
    }
    runner = ScenarioRunner(repo, paths, scenario, run_id="full_separate")
    try:
        run = runner.run()
        assert run["status"] == "warning"
        convert_record = run["steps"][1]
        assert convert_record["status"] == "warning"
        assert convert_record["rows"] == 1
        assert convert_record["additional_outputs"] == ["conversion_errors"]
        assert convert_record["additional_output_rows"]["conversion_errors"] == 1
        assert convert_record["additional_output_checkpoints"]["conversion_errors"]
        assert runner.values["conversion_errors"].head(10)["Datum"].tolist() == ["falsch"]
    finally:
        runner.close()
        temp.cleanup()
