"""Datenaudit: condition evaluation, independent row marks, schema, disk-spanning duplicates."""

from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_PARAMETER_RULES, AUDIT_RESULT_COLUMN_DEFAULT, audit_problem,
    audit_frame, validate_audit_settings,
)
from app.core.scenario_validation import validate_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import CREATABLE_TASK_TYPES, SINGLE_INPUT_TYPES, STEP_TEMPLATES
from app.texts_de import TYPE_CATEGORIES, TYPE_LABELS


@pytest.fixture
def runner(tmp_path: Path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    r = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "audit_7107", "name": "Audit", "steps": [], "options": {"chunk_rows": 2},
    }, run_id="audit_test_7107")
    r.chunk_size = 2
    try:
        yield r
    finally:
        r.close()


def _step(rules, **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES["data_audit"])
    settings["rules"] = rules
    settings.update(overrides)
    return {"type": "data_audit", "name": "Datenaudit", "id": "audit", "output": "audited",
            "inputs": {"source": "source"}, "settings": settings}


def _source(runner, frame):
    runner.values["source"] = runner._persist_tabular_value(frame, "source")


def test_task_is_last_transformation_and_registered():
    assert len(AUDIT_CONDITIONS) == 25
    assert len({code for _label, code in AUDIT_CONDITIONS}) == 25
    assert CREATABLE_TASK_TYPES.index("data_audit") == CREATABLE_TASK_TYPES.index("deduplicate") + 1
    assert TYPE_LABELS["data_audit"] == "Datenaudit"
    assert TYPE_CATEGORIES["data_audit"] == "Transformationen"
    assert "data_audit" in SINGLE_INPUT_TYPES
    assert STEP_TEMPLATES["data_audit"]["result_column"] == AUDIT_RESULT_COLUMN_DEFAULT
    assert STEP_TEMPLATES["data_audit"]["highlight_errors"] is True
    assert STEP_TEMPLATES["data_audit"]["highlight_success"] is False


@pytest.mark.parametrize("condition, text, expected, violated", [
    ("windows_chars", "A:B.pdf", "", True),
    ("windows_chars", "A_B.pdf", "", False),
    ("letters_present", "A123", "", True),
    ("letters_present", "123", "", False),
    ("digits_present", "A123", "", True),
    ("digits_present", "ABC", "", False),
    ("min_length", "ABC", "4", True),
    ("min_length", "ABCD", "4", False),
    ("max_length", "ABCD", "3", True),
    ("max_length", "ABC", "3", False),
    ("exact_length", "ABC", "4", True),
    ("exact_length", "ABCD", "4", False),
    ("not_empty", "  ", "", True),
    ("not_empty", "ABC", "", False),
    ("fixed_value", "OFFEN", "FERTIG", True),
    ("fixed_value", "FERTIG", "FERTIG", False),
    ("single_quote", "O'Hara", "", True),
    ("single_quote", "O_Hara", "", False),
    ("double_quote", 'A"B', "", True),
    ("double_quote", "AB", "", False),
    ("semicolon", "A;B", "", True),
    ("semicolon", "AB", "", False),
    ("comma", "A,B", "", True),
    ("comma", "AB", "", False),
    ("tab", "A\tB", "", True),
    ("tab", "AB", "", False),
    ("edge_spaces", " A ", "", True),
    ("edge_spaces", "A", "", False),
    ("line_break", "A\nB", "", True),
    ("line_break", "AB", "", False),
    ("only_digits", "A123", "", True),
    ("only_digits", "123", "", False),
    ("only_letters", "AB1", "", True),
    ("only_letters", "ABC", "", False),
    ("allowed_list", "WAIT", "FERTIG; OFFEN", True),
    ("allowed_list", "OFFEN", "FERTIG; OFFEN", False),
    ("starts_with", "ABC_Text", "ABC_", False),
    ("starts_with", "Text_ABC", "ABC_", True),
    ("starts_with", "abc_Text", "ABC_", True),
    ("ends_with", "Text_ABC", "_ABC", False),
    ("ends_with", "ABC_Text", "_ABC", True),
    ("ends_with", "Text_abc", "_ABC", True),
])
def test_individual_conditions(condition, text, expected, violated):
    message = audit_problem("Feld", condition, expected, text)
    assert bool(message) is violated
    if message:
        assert message.startswith("Feld: ")
        assert not message.endswith(".")


def test_edge_spaces_label_updated_without_changing_stored_rule_or_behavior():
    labels = {code: label for label, code in AUDIT_CONDITIONS}
    assert labels["edge_spaces"] == "Rand-Leerzeichen vorhanden"
    assert audit_problem("Dateiname", "edge_spaces", "", " ABC ") == (
        "Dateiname: Rand-Leerzeichen vorhanden"
    )
    assert audit_problem("Dateiname", "edge_spaces", "", "ABC") == ""
    rules = [{"column": "Dateiname", "condition": "edge_spaces"}]
    result = audit_frame(pd.DataFrame({"Dateiname": [" ABC ", "ABC"]}), rules, "Auditprobleme")
    assert result["Auditprobleme"].tolist() == ["Dateiname: Rand-Leerzeichen vorhanden", ""]


def test_duplicate_condition_marks_first_and_later_occurrences_across_chunks(runner):
    _source(runner, pd.DataFrame({"Name": ["A", "B", "C", "D", "E", "A", "", None, "C"],
                                  "Amount": list(range(9))}))
    step = _step([{"column": "Name", "condition": "duplicate"}], highlight_success=True)
    result = runner._data_audit(step)
    frame = runner._store().head(result.value, 100)
    flagged = [bool(str(item)) for item in frame[AUDIT_RESULT_COLUMN_DEFAULT]]
    assert flagged == [True, False, True, False, False, True, False, False, True]
    assert list(frame["Amount"]) == list(range(9))
    assert result.value.row_count == 9
    assert "Fehlerhafte Zeilen: 4" in result.message
    assert runner._audit_highlight_columns[result.value.table_name] == (AUDIT_RESULT_COLUMN_DEFAULT, True, True)


def test_multiple_conditions_on_one_column_and_clean_rows_blank(runner):
    _source(runner, pd.DataFrame({"Filename": ["A;B:1", "ABC", None], "Other": [1, 2, 3]}))
    rules = [
        {"column": "Filename", "condition": "windows_chars"},
        {"column": "Filename", "condition": "semicolon"},
        {"column": "Filename", "condition": "digits_present"},
        {"column": "Filename", "condition": "not_empty"},
    ]
    output = runner._data_audit(_step(rules)).value
    frame = runner._store().head(output, 100)
    report = frame[AUDIT_RESULT_COLUMN_DEFAULT].tolist()
    assert report[0] == ("Filename: Ungültige Windows-Zeichen (:); "
                         "Filename: Semikolon (;) vorhanden; Filename: Ziffern vorhanden")
    assert report[1] == ""
    assert report[2] == "Filename: Wert fehlt"
    assert frame["Other"].tolist() == [1, 2, 3]
    assert list(output.columns) == ["Filename", "Other", AUDIT_RESULT_COLUMN_DEFAULT]


def test_parameter_validations_and_schema():
    step = _step([{"column": "K", "condition": "min_length", "value": "8"}], result_column="Probleme")
    assert infer_step_schema(step, {"source": ["K", "Number"]}) == ["K", "Number", "Probleme"]
    assert validate_scenario({"steps": [
        {"type": "csv_load", "output": "source", "name": "CSV", "inputs": {}, "settings": {"file": "file.csv", "discovered_columns": ["K", "Number"]}},
        step,
    ]}, require_export=False) == []
    for rule in (
        {"column": "K", "condition": "min_length", "value": "1.2"},
        {"column": "K", "condition": "allowed_list", "value": "; ;"},
        {"column": "K", "condition": "fixed_value", "value": ""},
        {"column": "K", "condition": "starts_with", "value": ""},
        {"column": "K", "condition": "ends_with", "value": ""},
        {"column": "K", "condition": "unknown"},
    ):
        assert validate_audit_settings({"result_column": "Probleme", "rules": [rule]})
    assert len(AUDIT_PARAMETER_RULES) == 8


def test_result_column_cannot_overwrite_existing(runner):
    _source(runner, pd.DataFrame({AUDIT_RESULT_COLUMN_DEFAULT: ["original"], "K": [1]}))
    with pytest.raises(ValueError, match="bereits vorhanden"):
        runner._data_audit(_step([{"column": "K", "condition": "not_empty"}]))


def test_empty_source_produces_result_column(runner):
    _source(runner, pd.DataFrame({"K": pd.Series(dtype="string")}))
    result = runner._data_audit(_step([{"column": "K", "condition": "not_empty"}]))
    assert result.value.row_count == 0
    assert AUDIT_RESULT_COLUMN_DEFAULT in result.value.columns


def _full_pipeline(tmp_path: Path, *, include_audit_column: bool = True, green: bool = True):
    import csv
    csv_path = tmp_path / "source.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["Name", "Barcode"])
        writer.writerows([["A:1.pdf", "001"], ["B.pdf", "001"], ["C.pdf", "002"]])
    destination = tmp_path / "audit.xlsx"
    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update(file=str(csv_path), delimiter=";",
                        discovered_columns=["Name", "Barcode"],
                        selected_columns=["Name", "Barcode"])
    audit_settings = copy.deepcopy(STEP_TEMPLATES["data_audit"])
    audit_settings.update(rules=[
        {"column": "Name", "condition": "windows_chars"},
        {"column": "Barcode", "condition": "duplicate"},
    ], highlight_success=green, highlight_errors=True)
    export_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    selected = ["Name", "Barcode", AUDIT_RESULT_COLUMN_DEFAULT] if include_audit_column else ["Name", "Barcode"]
    export_settings.update(output_file_name=str(destination), include_run_info=False,
                           overwrite=False,
                           sheets=[{"input": "source", "sheet_name": "Audit",
                                    "selected_columns": selected, "rename_columns": {}}])
    scenario = {"id": "full_audit_7107", "name": "Prüflauf", "options": {}, "steps": [
        {"id": "csv", "name": "CSV", "type": "csv_load", "output": "csv_rows",
         "inputs": {}, "settings": csv_settings},
        {"id": "audit", "name": "Datenaudit", "type": "data_audit", "output": "audited",
         "inputs": {"source": "csv_rows"}, "settings": audit_settings},
        {"id": "excel", "name": "Excel", "type": "excel_export", "output": "excel_rows",
         "inputs": {"source": "audited"}, "settings": export_settings},
    ]}
    return scenario, destination


@pytest.mark.parametrize("include_audit_column", [False, True])
def test_pipeline_excel_highlights_all_cells_even_when_audit_column_not_exported(tmp_path, include_audit_column):
    from openpyxl import load_workbook
    scenario, destination = _full_pipeline(tmp_path, include_audit_column=include_audit_column)
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="audit_excel_test")
    try:
        result = runner.run()
        assert result["status"] == "success", result.get("error")
        assert destination.exists()
        workbook = load_workbook(destination)
        try:
            sheet = workbook["Audit"]
            assert sheet.max_row == 4
            for col in range(1, len(scenario["steps"][-1]["settings"]["sheets"][0]["selected_columns"]) + 1):
                assert sheet.cell(2, col).fill.fgColor.rgb == "FFFFE3E3"
                assert sheet.cell(3, col).fill.fgColor.rgb == "FFFFE3E3"
                assert sheet.cell(4, col).fill.fgColor.rgb == "FFE4F5E4"
            if include_audit_column:
                assert ":" in sheet.cell(2, 3).value
                assert sheet.cell(4, 3).value is None
        finally:
            workbook.close()
        assert result.get("record_balance", {}).get("status", "OK") in ("OK", "")
    finally:
        runner.close()


def test_preview_marks_audit_type_and_column(tmp_path):
    scenario, _destination = _full_pipeline(tmp_path)
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="audit_preview")
    try:
        result = runner.preview("audit")
        assert result["status"] == "success", result.get("error")
        assert result["audit_highlight"] == {"column": AUDIT_RESULT_COLUMN_DEFAULT, "success": True, "errors": True}
        assert result["preview_frame"].shape == (3, 3)
    finally:
        runner.close()


def test_task_ui_uses_standard_action_editor_and_inline_label():
    root = Path(__file__).resolve().parents[1] / "app/ui/dialogs.py"
    source = root.read_text(encoding="utf-8")
    assert 'class DataAuditRulesEditor(InlineEntryTableEditor)' in source
    assert 'name_layout.addWidget(name_label)' in source
    assert 'form.addRow(table)' in source
    assert 'Fehlerfreie Zeilen grün hervorheben' in source
    assert 'Fehlerhafte Zeilen hellrot hervorheben' in source
    assert '("Wert aus Liste", "allowed_list")' in (Path(__file__).resolve().parents[1] / "app/core/data_audit.py").read_text(encoding="utf-8")
    assert 'configure_table_actions_column(self.table' in source


def test_all_disabled_editor_fields_are_gray_and_data_audit_value_stays_condition_dependent():
    from app.ui.theme import DISABLED_FIELD_STYLE, INTERACTION_STYLE

    for widget in ('QLineEdit', 'QComboBox', 'QSpinBox', 'QDoubleSpinBox',
                   'QTextEdit', 'QPlainTextEdit', 'QDateEdit', 'QTimeEdit', 'QDateTimeEdit'):
        assert f'{widget}:disabled' in DISABLED_FIELD_STYLE
    assert 'background-color: #ECECEC;' in DISABLED_FIELD_STYLE
    assert DISABLED_FIELD_STYLE.strip() in INTERACTION_STYLE

    dialogs = Path('app/ui/dialogs.py').read_text(encoding='utf-8')
    assert 'editor.setEnabled(active)' in dialogs
    main = Path('main.py').read_text(encoding='utf-8')
    assert '+ DISABLED_FIELD_STYLE' in main


def test_data_audit_value_field_can_be_disabled_and_enabled_in_ui():
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    from app.ui.dialogs import DataAuditRulesEditor

    app = QApplication.instance() or QApplication([])
    editor = DataAuditRulesEditor([
        {'column':'Dateiname', 'condition':'not_empty', 'value':''},
        {'column':'Dateiname', 'condition':'starts_with', 'value':'AB'},
    ])
    try:
        disabled = editor.table.cellWidget(0, 2).findChild(QLineEdit)
        enabled = editor.table.cellWidget(1, 2).findChild(QLineEdit)
        assert disabled is not None and not disabled.isEnabled()
        assert enabled is not None and enabled.isEnabled()
        condition_host = editor.table.cellWidget(0, 1)
        condition = condition_host.findChild(QComboBox)
        condition.setCurrentIndex(condition.findData('fixed_value'))
        assert disabled.isEnabled()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()
