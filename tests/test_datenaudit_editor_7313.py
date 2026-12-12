"""Datenaudit keeps literal filename parameters while validating editor readiness."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit

from app.core.data_audit import audit_parameter_text, audit_problem
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui.dialogs import DataAuditRulesEditor, InlineEntryTableEditor, SettingsPage


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["datenaudit-editor-tests"])


@pytest.fixture(autouse=True)
def callback_errors():
    with capture_qt_callback_exceptions() as errors:
        yield
    assert not errors


def value_editor(editor):
    control = editor.table.cellWidget(0, 2).findChild(QLineEdit)
    assert control is not None
    return control


def audit_editor(condition, value):
    editor = DataAuditRulesEditor([{"column": "Имя файла", "condition": condition, "value": value}])
    editor.set_combo_options(0, ["ID", "Имя файла", "Datum", "Betrag"])
    return editor


@pytest.mark.parametrize("condition,parameter,filename", [
    ("starts_with", " RF_", " RF_Test.pdf"),
    ("ends_with", ".pdf ", "RF_Test.pdf "),
    ("fixed_value", " RF_Test.pdf ", " RF_Test.pdf "),
    ("starts_with", " ", " RF_Test.pdf"),
    ("ends_with", " ", "RF_Test.pdf "),
    ("fixed_value", "   ", "   "),
])
def test_literal_filename_parameters_survive_edit_commit_and_column_refresh(application, condition, parameter, filename):
    editor = audit_editor(condition, parameter)
    control = value_editor(editor)
    assert control.text() == parameter
    assert editor.is_complete()
    assert editor.definitions()[0]["value"] == parameter
    control.editingFinished.emit()
    application.processEvents()
    assert control.text() == parameter
    assert editor.definitions()[0]["value"] == parameter
    # Refreshing available input columns rebuilds row widgets through serialization.
    editor.set_combo_options(0, ["ID", "Имя файла", "Datum", "Betrag", "Zusatz"])
    definition = editor.definitions()[0]
    assert definition == {"column": "Имя файла", "condition": condition, "value": parameter}
    assert not audit_problem(definition["column"], condition, definition["value"], filename)


@pytest.mark.parametrize("parameter,expected", [(0, "0"), (False, "False"), (None, "")])
def test_loaded_parameter_scalars_match_core_normalization(application, parameter, expected):
    editor = audit_editor("fixed_value", parameter)
    control = value_editor(editor)
    assert control.text() == expected == audit_parameter_text(parameter)
    assert editor.definitions()[0]["value"] == expected
    assert editor.is_complete() is bool(expected)
    control.editingFinished.emit()
    assert control.text() == expected
    assert editor.definitions()[0]["value"] == expected


def test_audit_column_and_condition_names_keep_their_existing_trimming(application):
    editor = DataAuditRulesEditor([{"column": " Имя файла ", "condition": " fixed_value ", "value": " RF_Test.pdf "}])
    editor.set_combo_options(0, ["Имя файла"])
    assert editor.definitions() == [{"column": "Имя файла", "condition": "fixed_value", "value": " RF_Test.pdf "}]


@pytest.mark.parametrize("condition,parameter,expected", [
    ("min_length", " 5 ", "5"),
])
def test_nonliteral_audit_parameters_keep_their_existing_trimming(application, condition, parameter, expected):
    editor = audit_editor(condition, parameter)
    control = value_editor(editor)
    assert editor.definitions()[0]["value"] == expected
    control.editingFinished.emit()
    assert control.text() == expected


def test_other_inline_entry_editors_keep_their_existing_trimming(application):
    editor = InlineEntryTableEditor(["Text"], {})
    editor.set_rows([["  Text  "]])
    control = editor.table.cellWidget(0, 0).findChild(QLineEdit)
    assert control is not None
    assert editor.rows() == [["Text"]]
    control.editingFinished.emit()
    assert control.text() == "Text"


def test_windows_filename_rule_is_available_for_user_filename_column_without_parameter(application):
    editor = audit_editor("min_length", "5")
    condition = editor.table.cellWidget(0, 1).findChild(QComboBox)
    column = editor.table.cellWidget(0, 0).findChild(QComboBox)
    assert condition is not None and column is not None
    assert column.findData("Имя файла") >= 0
    index = condition.findData("windows_filename")
    assert index >= 0
    condition.setCurrentIndex(index)
    control = value_editor(editor)
    assert not control.isEnabled()
    assert control.validator() is None
    assert not control.toolTip()
    assert editor.definitions() == [{"column": "Имя файла", "condition": "windows_filename", "value": ""}]
    assert editor.is_complete()


def test_audit_page_rejects_blank_result_column_and_recovers_when_named(application):
    page = SettingsPage("data_audit", {
        "result_column": "Prüfergebnis", "rules": [{"column": "Имя файла", "condition": "not_empty", "value": ""}],
    })
    page.set_available_columns(["ID", "Имя файла", "Datum", "Betrag"])
    name = page.widgets["result_column"]
    assert page.configuration_ready()
    for blank in ("", " "):
        name.setText(blank)
        assert not page.configuration_ready()
    name.setText("Prüfergebnis")
    assert page.configuration_ready()


@pytest.mark.parametrize("condition,value", [("min_length", "abc"), ("allowed_list", "; ;"), ("fixed_value", "")])
def test_audit_page_uses_core_parameter_validation(application, condition, value):
    page = SettingsPage("data_audit", {
        "result_column": "Prüfergebnis", "rules": [{"column": "Имя файла", "condition": condition, "value": value}],
    })
    page.set_available_columns(["Имя файла"])
    assert not page.configuration_ready()


def test_audit_page_accepts_a_literal_space_as_meaningful_filename_prefix(application):
    page = SettingsPage("data_audit", {
        "result_column": "Prüfergebnis", "rules": [{"column": "Имя файла", "condition": "starts_with", "value": " "}],
    })
    page.set_available_columns(["Имя файла"])
    assert page.configuration_ready()
    assert page.value()["rules"] == [{"column": "Имя файла", "condition": "starts_with", "value": " "}]
