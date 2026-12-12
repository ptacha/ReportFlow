"""Datenaudit allows exactly eight date presets across normal table actions."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit

from app.core.data_audit import AUDIT_DATE_FORMAT_PRESETS
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui.dialogs import (
    FORM_CONTROL_HEIGHT, DataAuditRulesEditor, SettingsPage, standardize_form_controls,
)


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["datenaudit-date-editor-tests"])


@pytest.fixture(autouse=True)
def callback_errors():
    with capture_qt_callback_exceptions() as errors:
        yield
    assert not errors


def date_combo(editor, row=0):
    control = editor.table.cellWidget(row, 2).findChild(QComboBox, "AuditDateFormatCombo")
    assert control is not None
    return control


def condition_combo(editor, row=0):
    control = editor.table.cellWidget(row, 1).findChild(QComboBox)
    assert control is not None
    return control


def select_condition(editor, condition, row=0):
    control = condition_combo(editor, row)
    index = control.findData(condition)
    assert index >= 0
    control.setCurrentIndex(index)


def audit_editor(value, condition="date_format"):
    editor = DataAuditRulesEditor([{"column": "Datum", "condition": condition, "value": value}])
    editor.set_combo_options(0, ["ID", "Имя файла", "Datum"])
    return editor


def audit_page(value):
    page = SettingsPage("data_audit", {
        "result_column": "Prüfergebnis",
        "rules": [{"column": "Datum", "condition": "date_format", "value": value}],
    })
    page.set_available_columns(["ID", "Имя файла", "Datum"])
    return page


def test_date_value_uses_only_eight_noneditable_presets_without_tooltips(application):
    editor = audit_editor("TT.MM.JJJJ")
    control = date_combo(editor)
    assert not control.isEditable()
    assert [control.itemText(index) for index in range(control.count())] == list(AUDIT_DATE_FORMAT_PRESETS)
    assert len(AUDIT_DATE_FORMAT_PRESETS) == 8
    assert control.lineEdit() is None
    assert not control.toolTip()
    assert condition_combo(editor).itemText(condition_combo(editor).findData("date_format")) == "Datumsformat prüfen"
    page = audit_page("TT.MM.JJJJ")
    page_control = date_combo(page.widgets["rules"])
    standardize_form_controls(page)
    assert page_control.height() == FORM_CONTROL_HEIGHT - 2
    assert page_control.height() == page_control.parentWidget().height() - 2
    assert condition_combo(page.widgets["rules"]).height() == FORM_CONTROL_HEIGHT


@pytest.mark.parametrize("mask", AUDIT_DATE_FORMAT_PRESETS)
def test_each_preset_is_serialized_and_ready(application, mask):
    page = audit_page("TT.MM.JJJJ")
    editor = page.widgets["rules"]
    control = date_combo(editor)
    control.setCurrentIndex(control.findText(mask, Qt.MatchFlag.MatchExactly))
    assert control.currentText() == mask
    assert page.value()["rules"] == [{"column": "Datum", "condition": "date_format", "value": mask}]
    assert page.configuration_ready()
    editor.set_combo_options(0, ["ID", "Имя файла", "Datum", "Zusatz"])
    editor.add_row(["Имя файла", "fixed_value", " RF_Test.pdf "])
    editor._move_row(0, 1)
    assert date_combo(editor, 1).currentText() == mask
    restored = DataAuditRulesEditor(editor.definitions())
    restored.set_combo_options(0, ["ID", "Имя файла", "Datum"])
    assert restored.definitions() == editor.definitions()
    assert date_combo(restored, 1).currentText() == mask


@pytest.mark.parametrize("mask", ["TT_MM_JJJJ", "DD/MM/YYYY", "%Y/%m/%d", " TT.MM.JJJJ "])
def test_unsupported_stored_mask_remains_unselected_through_reload_refresh_and_row_move(application, mask):
    editor = audit_editor(mask)
    control = date_combo(editor)
    assert not control.isEditable() and control.lineEdit() is None
    assert control.currentIndex() == -1 and control.currentText() == ""
    assert control.placeholderText() == "Format auswählen"
    assert control.count() == 8
    assert not editor.is_complete()
    expected = {"column": "Datum", "condition": "date_format", "value": mask}
    assert editor.definitions() == [expected]
    editor.set_combo_options(0, ["ID", "Имя файла", "Datum", "Zusatz"])
    editor.add_row(["Имя файла", "fixed_value", " RF_Test.pdf "])
    editor._move_row(0, 1)
    assert editor.definitions() == [
        {"column": "Имя файла", "condition": "fixed_value", "value": " RF_Test.pdf "}, expected,
    ]
    assert date_combo(editor, 1).currentIndex() == -1
    assert date_combo(editor, 1).count() == 8
    restored = DataAuditRulesEditor(editor.definitions())
    restored.set_combo_options(0, ["ID", "Имя файла", "Datum"])
    assert restored.definitions() == editor.definitions()
    assert date_combo(restored, 1).currentIndex() == -1
    assert date_combo(restored, 1).count() == 8
    assert not restored.is_complete()


def test_custom_typing_cannot_replace_preset_and_selection_emits_once(application):
    page = audit_page("TT.MM.JJJJ")
    editor = page.widgets["rules"]
    control = date_combo(editor)
    control.setEditText("YYYYMMDD")
    QTest.keyClicks(control, "%Y_%Y")
    assert control.currentText() == "TT.MM.JJJJ"
    assert control.lineEdit() is None and control.count() == 8
    assert page.configuration_ready()
    assert page.value()["rules"][0]["value"] == "TT.MM.JJJJ"
    changed = QSignalSpy(editor.changed)
    control.setCurrentIndex(control.findText("TT/MM/JJJJ"))
    assert changed.count() == 1
    assert editor.table.item(0, 2).data(Qt.ItemDataRole.UserRole) == "TT/MM/JJJJ"


@pytest.mark.parametrize("mask", ["", None, " ", "TT.MM", "%Q", "YYYYMMDD", "DD/MM/YYYY", "%d.%m.%Y", " TT.MM.JJJJ ", "tt.mm.jjjj"])
def test_stored_blank_or_invalid_mask_stays_invalid_without_silent_default(application, mask):
    page = audit_page(mask)
    expected = "" if mask is None else mask
    control = date_combo(page.widgets["rules"])
    assert control.currentIndex() == -1 and control.currentText() == ""
    assert control.placeholderText() == "Format auswählen"
    assert control.count() == 8
    assert [control.itemText(index) for index in range(control.count())] == list(AUDIT_DATE_FORMAT_PRESETS)
    assert page.value()["rules"][0]["value"] == expected
    assert not page.configuration_ready()
    control.setCurrentIndex(control.findText("TT.MM.JJJJ"))
    assert page.configuration_ready()


def test_default_date_mask_is_added_only_when_switching_from_empty_value(application):
    editor = audit_editor("", "not_empty")
    select_condition(editor, "date_format")
    assert date_combo(editor).currentText() == "TT.MM.JJJJ"
    assert editor.definitions()[0]["value"] == "TT.MM.JJJJ"


@pytest.mark.parametrize("value", [" RF_", ".pdf ", "   ", 0, False])
def test_condition_switch_keeps_existing_literal_parameter_exact(application, value):
    editor = audit_editor(value, "fixed_value")
    expected = str(value)
    select_condition(editor, "date_format")
    assert date_combo(editor).currentIndex() == -1
    assert date_combo(editor).count() == 8
    assert date_combo(editor).lineEdit() is None
    assert not editor.is_complete()
    assert editor.definitions()[0]["value"] == expected
    select_condition(editor, "starts_with")
    host = editor.table.cellWidget(0, 2)
    assert host.findChild(QComboBox) is None
    control = host.findChild(QLineEdit)
    assert control is not None
    control.editingFinished.emit()
    assert control.text() == expected
    assert editor.definitions()[0]["value"] == expected


def test_other_conditions_restore_their_existing_text_input_behavior(application):
    editor = audit_editor("TT.MM.JJJJ")
    select_condition(editor, "min_length")
    host = editor.table.cellWidget(0, 2)
    assert host.findChild(QComboBox) is None
    control = host.findChild(QLineEdit)
    assert control is not None and control.validator() is not None
    control.setText(" 5 ")
    control.editingFinished.emit()
    assert control.text() == "5"
    assert editor.definitions()[0]["value"] == "5"
    select_condition(editor, "not_empty")
    assert not control.isEnabled()
    assert control.validator() is None
    assert editor.definitions()[0]["value"] == ""


def test_date_callback_tracks_the_live_row_after_removal(application):
    editor = audit_editor("TT.MM.JJJJ")
    editor.add_row(["Datum", "date_format", "JJJJ-MM-TT"])
    surviving = date_combo(editor, 1)
    editor._remove_row(0)
    surviving.setCurrentIndex(surviving.findText("JJJJ/MM/TT"))
    assert editor.definitions() == [{"column": "Datum", "condition": "date_format", "value": "JJJJ/MM/TT"}]
    assert editor.table.item(0, 2).data(Qt.ItemDataRole.UserRole) == "JJJJ/MM/TT"


def test_condition_switch_and_column_choice_use_live_row_after_removal(application):
    page = SettingsPage("data_audit", {
        "result_column": "Prüfergebnis",
        "rules": [
            {"column": "Имя файла", "condition": "not_empty", "value": ""},
            {"column": "Datum", "condition": "not_empty", "value": ""},
        ],
    })
    page.set_available_columns(["ID", "Имя файла", "Datum"])
    editor = page.widgets["rules"]
    surviving_condition = condition_combo(editor, 1)
    surviving_column = editor.table.cellWidget(1, 0).findChild(QComboBox)
    editor._remove_row(0)
    surviving_condition.setCurrentIndex(surviving_condition.findData("date_format"))
    assert date_combo(editor).currentText() == "TT.MM.JJJJ"
    assert page.configuration_ready()
    assert editor.table.item(0, 1).data(Qt.ItemDataRole.UserRole) == "date_format"
    surviving_column.setCurrentIndex(surviving_column.findData("ID"))
    assert editor.table.item(0, 0).data(Qt.ItemDataRole.UserRole) == "ID"
    assert editor.definitions() == [{"column": "ID", "condition": "date_format", "value": "TT.MM.JJJJ"}]
    surviving_condition.setCurrentIndex(surviving_condition.findData("fixed_value"))
    host = editor.table.cellWidget(0, 2)
    assert host.findChild(QComboBox) is None
    value = host.findChild(QLineEdit)
    assert value is not None and value.isEnabled()
    value.setText(" RF_ ")
    value.editingFinished.emit()
    assert value.text() == " RF_ "
    assert editor.definitions() == [{"column": "ID", "condition": "fixed_value", "value": " RF_ "}]
    assert page.configuration_ready()


@pytest.mark.parametrize("condition,edited,expected", [
    ("min_length", " 7 ", "7"),
    ("fixed_value", " RF_ ", " RF_ "),
])
def test_text_commit_uses_live_row_after_removal(application, condition, edited, expected):
    editor = audit_editor("", "not_empty")
    editor.add_row(["Имя файла", condition, "5"])
    surviving = editor.table.cellWidget(1, 2).findChild(QLineEdit)
    assert surviving is not None
    editor._remove_row(0)
    surviving.setText(edited)
    surviving.editingFinished.emit()
    assert surviving.text() == expected
    assert editor.table.item(0, 2).data(Qt.ItemDataRole.UserRole) == expected
    assert editor.definitions() == [{"column": "Имя файла", "condition": condition, "value": expected}]
