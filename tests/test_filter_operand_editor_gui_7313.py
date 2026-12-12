"""Filter operands remain clear and literal through edits, reorder and persistence."""
from __future__ import annotations

import copy
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton

from app.task_catalog import STEP_TEMPLATES
from app.ui import dialogs


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["filter-operands"])


@pytest.fixture
def page(app):
    widget = dialogs.SettingsPage("filter_rows", copy.deepcopy(STEP_TEMPLATES["filter_rows"]))
    widget.set_available_columns(["Value", "Other"])
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def choice(editor, row, operation):
    combo = editor._combo_at(row, 1)
    combo.setCurrentIndex(combo.findData(operation))


def test_filter_specialization_does_not_change_shared_entry_editor(page):
    editor = page.widgets["conditions"]
    assert isinstance(editor, dialogs.FilterConditionsEditor)
    assert isinstance(editor, dialogs.InlineEntryTableEditor)
    shared = dialogs.InlineEntryTableEditor(["Column", "Value"], {0: [("Value", "Value")]})
    try:
        shared.set_rows([["Value", "A;B,C"]])
        assert isinstance(shared.table.cellWidget(0, 1).findChild(QLineEdit), QLineEdit)
        assert shared.rows() == [["Value", "A;B,C"]]
    finally:
        shared.close()


def test_range_has_two_operands_and_cannot_complete_without_both_bounds(page):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "between", "9007199254740993.0", ""], ["Other", "equals", "A", "kept"]])
    assert not editor.table.isColumnHidden(3)
    assert [editor.table.horizontalHeaderItem(column).text() for column in (2, 3)] == ["Wert", "Zweiter Wert"]
    assert editor._entry(0, 2).findChild(dialogs.QLabel, "FilterRangePrefix").text() == "Von"
    assert editor._entry(0, 3).findChild(dialogs.QLabel, "FilterRangePrefix").text() == "Bis"
    assert editor._entry(0, 3).isEnabled()
    assert not editor._entry(1, 3).isEnabled()
    assert not page.configuration_ready()
    assert not editor._can_add_row()
    editor._entry(0, 3).setText("9007199254740993.0000001")
    assert page.configuration_ready()
    assert editor._can_add_row()
    saved = page.value()["conditions"][0]
    assert saved["value"] == "9007199254740993.0"
    assert saved["value2"] == "9007199254740993.0000001"


@pytest.mark.parametrize("operator", ["between", "length_between", "date_between"])
def test_all_range_variants_preserve_second_value(page, operator):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", operator, "01.11.2026", "03.11.2026"]])
    assert not editor.table.isColumnHidden(3)
    assert editor._entry(0, 3).isEnabled()
    assert page.value()["conditions"] == [{"column": "Value", "operator": operator,
                                          "value": "01.11.2026", "value2": "03.11.2026"}]


@pytest.mark.parametrize("operator", ["empty", "not_empty"])
def test_unary_conditions_disable_operands_without_erasing_stored_values(page, operator):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", operator, "stored literal", "stored upper"]])
    assert not editor._entry(0, 2).isEnabled()
    assert not editor._entry(0, 3).isEnabled()
    assert editor.table.isColumnHidden(3)
    assert page.configuration_ready()
    assert page.value()["conditions"][0]["value2"] == "stored upper"
    choice(editor, 0, "between")
    assert editor._entry(0, 2).isEnabled() and editor._entry(0, 3).isEnabled()
    assert editor.rows() == [["Value", "between", "stored literal", "stored upper"]]


def test_json_list_roundtrip_preserves_every_literal_and_never_uses_repr(page, app):
    literals = ["00123", "1,50", "ACME; GmbH", " A ", "", "'quoted'", '"double"', r"C:\folder\file"]
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "in", literals, "unused preserved"]])
    assert editor.rows()[0][2] == literals
    assert editor.table.cellWidget(0, 2).findChild(QLineEdit) is None
    assert editor.table.cellWidget(0, 2).findChild(QPushButton, "FilterListButton") is not None
    saved = json.loads(json.dumps(page.value()))
    assert saved["conditions"][0]["value"] == literals
    reopened = dialogs.SettingsPage("filter_rows", saved)
    try:
        reopened.set_available_columns(["Value", "Other"])
        assert reopened.value()["conditions"] == saved["conditions"]
        assert reopened.widgets["conditions"].rows()[0][2] == literals
    finally:
        reopened.close()


def test_legacy_string_list_is_migrated_once_without_splitting_new_json_members(page):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "in", "00123; A,B", ""], ["Other", "in", ["1,50", "A;B"], ""]])
    assert [item["value"] for item in page.value()["conditions"]] == [["00123", "A", "B"], ["1,50", "A;B"]]


@pytest.mark.parametrize("literal", ["1,50", "ACME; GmbH"])
def test_first_switch_from_scalar_to_list_preserves_the_literal_as_one_member(page, literal):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "equals", literal, ""]])
    choice(editor, 0, "in")
    assert editor.rows() == [["Value", "in", [literal], ""]]
    assert page.value()["conditions"][0]["value"] == [literal]


def test_empty_list_blocks_completion_until_an_actual_list_is_saved(page, monkeypatch):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "in", [], ""]])
    assert not page.configuration_ready()
    assert not editor._can_add_row()

    def accept_values(dialog):
        assert isinstance(dialog, dialogs.FilterValueListDialog)
        dialog.values_edit.setPlainText('00123\r\n1,50\r\nACME; GmbH\r\n"quoted"\\path')
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(dialogs, "exec_fixed_dialog", accept_values)
    editor._edit_list(editor.table.cellWidget(0, 2).findChild(QPushButton, "FilterListButton"))
    assert page.configuration_ready()
    assert editor._can_add_row()
    assert page.value()["conditions"][0]["value"] == ["00123", "1,50", "ACME; GmbH", '"quoted"\\path']


def test_list_dialog_cancel_and_unchanged_whitespace_empty_members_are_lossless(page, monkeypatch):
    literals = [" A ", ""]
    dialog = dialogs.FilterValueListDialog(literals)
    try:
        assert dialog.values() == literals
    finally:
        dialog.close()
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "in", literals, ""]])
    monkeypatch.setattr(dialogs, "exec_fixed_dialog", lambda dialog: QDialog.DialogCode.Rejected)
    editor._edit_list(editor.table.cellWidget(0, 2).findChild(QPushButton, "FilterListButton"))
    assert page.value()["conditions"][0]["value"] == literals


def test_list_text_switch_reorder_and_delete_keep_each_rows_own_values(page, monkeypatch):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "in", ["001", "A;B"], ""], ["Other", "in", ["002", "B,C"], ""]])
    editor._move_row(0, 1)
    assert editor.rows() == [["Other", "in", ["002", "B,C"], ""], ["Value", "in", ["001", "A;B"], ""]]
    choice(editor, 0, "equals")
    editor._entry(0, 2).setText("ordinary text")
    choice(editor, 0, "in")
    assert editor.rows()[0][2] == ["002", "B,C"]
    choice(editor, 0, "equals")
    assert editor.rows()[0][2] == "ordinary text"
    editor._move_row(0, 1)
    choice(editor, 1, "in")
    assert editor.rows()[1][2] == ["002", "B,C"]
    editor._remove_row(0)

    def accept_after_remove(dialog):
        assert dialog.values() == ["002", "B,C"]
        dialog.values_edit.setPlainText("003\nC;D")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(dialogs, "exec_fixed_dialog", accept_after_remove)
    editor._edit_list(editor.table.cellWidget(0, 2).findChild(QPushButton, "FilterListButton"))
    assert editor.rows() == [["Other", "in", ["003", "C;D"], ""]]


def test_numeric_and_text_conditions_are_all_retained_with_clear_range_hint(page):
    editor = page.widgets["conditions"]
    operators = {value for _label, value in editor.combo_columns[1]}
    assert operators == {"equals", "not_equals", "greater", "greater_equal", "less", "less_equal", "between", "in",
                         "empty", "not_empty", "contains", "not_contains", "starts_with", "ends_with", "length_equals",
                         "length_not_equals", "length_greater", "length_greater_equal", "length_less", "length_less_equal", "length_between"}
    hint = page.findChild(dialogs.WarningNoteLabel, "FilterConditionHint")
    assert hint.isHidden()
    assert hint.warning_active()
    editor.set_rows([["Value", "equals", "01.10.2026", "31.10.2026"]])
    choice(editor, 0, "between")
    assert not hint.isHidden()
    assert "TT.MM.JJJJ" in hint.text() and "ganzen Tag" in hint.text()
    assert "ein Wert pro Zeile" not in hint.text()
    choice(editor, 0, "in")
    assert not hint.isHidden() and "ein Wert pro Zeile" in hint.text()
    assert "TT.MM.JJJJ" not in hint.text()
    choice(editor, 0, "length_between")
    assert not hint.isHidden() and "Zeichenanzahl zwischen" in hint.text()
    assert "Zwischen (einschließlich)" in hint.text()
    editor._entry(0, 2).setText("5")
    editor._entry(0, 3).setText("10")
    assert "Ganze Zeichenanzahlen" in hint.text()
    assert "TT.MM.JJJJ" not in hint.text()
    choice(editor, 0, "equals")
    assert hint.isHidden()


@pytest.mark.parametrize("operator", sorted(dialogs.LENGTH_OPERATORS))
def test_dates_in_character_count_rules_are_rejected_before_save_with_context(page, operator):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "between", "01.10.2026", "31.10.2026"]])
    choice(editor, 0, operator)
    hint = page.findChild(dialogs.WarningNoteLabel, "FilterConditionHint")
    assert not page.configuration_ready()
    assert not editor._can_add_row()
    assert not hint.isHidden() and hint.warning_active()
    assert "Value" in hint.text()
    assert editor._combo_at(0, 1).currentText() in hint.text()
    assert "Zwischen (einschließlich)" in hint.text()
    assert "Zeichenanzahl" in editor._entry(0, 2).placeholderText()
    assert page.value()["conditions"][0]["operator"] == operator

    # Correct the operands without leaving the field: the warning and readiness
    # must update while typing, and legacy integral decimal notation is valid.
    editor._entry(0, 2).setText("2.0")
    if operator == "length_between":
        assert not page.configuration_ready()
        assert "Bis" in hint.text()
        editor._entry(0, 3).setText("10")
    assert page.configuration_ready()
    assert editor._can_add_row()
    assert not editor.length_validation_errors()
    assert "Zwischen (einschließlich)" not in hint.text()
    assert hint.isHidden() == (operator != "length_between")


def test_switch_from_character_count_to_date_range_keeps_bounds_and_clears_validation(page):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "length_between", "01.10.2026", "31.10.2026"]])
    assert not page.configuration_ready()
    choice(editor, 0, "between")
    assert page.configuration_ready()
    assert editor.rows() == [["Value", "between", "01.10.2026", "31.10.2026"]]
    assert not editor.length_validation_errors()
    assert "Zeichenanzahl" not in editor._entry(0, 2).placeholderText()
    hint = page.findChild(dialogs.WarningNoteLabel, "FilterConditionHint")
    assert "TT.MM.JJJJ" in hint.text()
    assert "Bedingung 1:" not in hint.text()


def test_reopened_invalid_length_condition_shows_warning_immediately(app):
    settings = copy.deepcopy(STEP_TEMPLATES["filter_rows"])
    settings["conditions"] = [{"column": "Value", "operator": "length_between",
                               "value": "01.10.2026", "value2": "31.10.2026"}]
    reopened = dialogs.SettingsPage("filter_rows", settings)
    try:
        reopened.set_available_columns(["Value", "Other"])
        hint = reopened.findChild(dialogs.WarningNoteLabel, "FilterConditionHint")
        assert not reopened.configuration_ready()
        assert not hint.isHidden() and hint.warning_active()
        assert "Value" in hint.text() and "Zeichenanzahl zwischen" in hint.text()
        assert "Zwischen (einschließlich)" in hint.text()
    finally:
        reopened.close()


@pytest.mark.parametrize("operator,literal", [
    ("equals", " A "), ("not_equals", " A "), ("contains", " "),
    ("not_contains", " "), ("starts_with", " "), ("ends_with", " "),
])
def test_literal_spaces_survive_real_editor_finish_json_reopen(page, operator, literal):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", operator, "", ""]])
    entry = editor._entry(0, 2)
    entry.setText(literal)
    entry.editingFinished.emit()
    assert entry.text() == literal
    assert page.configuration_ready()
    saved = json.loads(json.dumps(page.value()))
    assert saved["conditions"][0]["value"] == literal
    reopened = dialogs.SettingsPage("filter_rows", saved)
    try:
        reopened.set_available_columns(["Value", "Other"])
        assert reopened.value()["conditions"] == saved["conditions"]
        assert reopened.widgets["conditions"]._entry(0, 2).text() == literal
    finally:
        reopened.close()


def test_conversion_recommendation_is_visible_in_filter_task_even_without_conditions(page):
    note = page.findChild(dialogs.WarningNoteLabel, "FilterTypeWarning")
    assert note is not None and not note.isHidden()
    assert note.warning_active()
    assert "#C00000" in note.styleSheet()
    assert dialogs.TYPE_LABELS["convert_data_type"] in note.text()
    assert "vorher" in note.text() and "Datentyp" in note.text()
    assert "Werteformat" in note.text() and "Leerzeichen" in note.text()
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "equals", "A", ""]])
    assert not note.isHidden()
    assert not page.widgets["filter_type_warning"].isHidden()
    assert "filter_type_warning" not in page.value()


@pytest.mark.parametrize("kind,operator,value,value2", [
    ("integer", "equals", "abc", ""),
    ("integer", "not_equals", "abc", ""),
    ("float", "in", ["1,25", "abc"], ""),
    ("float", "between", "10", "0"),
    ("boolean", "equals", "maybe", ""),
    ("boolean", "in", ["ja", "maybe"], ""),
    ("date", "equals", "31.02.2026", ""),
    ("date", "between", "31.10.2026", "01.10.2026"),
    ("datetime", "greater", "01.10.2026 25:00:00", ""),
])
def test_known_converted_type_blocks_invalid_saved_operands_with_visible_context(app, kind, operator, value, value2):
    settings = copy.deepcopy(STEP_TEMPLATES["filter_rows"])
    settings["conditions"] = [{"column": "Value", "operator": operator, "value": value, "value2": value2}]
    widget = dialogs.SettingsPage("filter_rows", settings)
    try:
        widget.set_available_columns(["Value"], logical_types={"Value": kind})
        editor = widget.widgets["conditions"]
        assert not widget.configuration_ready()
        assert not editor._can_add_row()
        hint = widget.findChild(dialogs.WarningNoteLabel, "FilterConditionHint")
        assert not hint.isHidden() and hint.warning_active()
        assert "Value" in hint.text() and "Bedingung 1:" in hint.text()
        assert widget.value()["conditions"] == settings["conditions"]
    finally:
        widget.close()


def test_type_and_format_refresh_with_same_column_names_revalidates_the_filter(page):
    editor = page.widgets["conditions"]
    editor.set_rows([["Value", "between", "01.10.2026", "31.10.2026"]])
    page.set_available_columns(["Value", "Other"], logical_types={"Value": "date"},
                               display_formats={"Value": "%d.%m.%Y"})
    assert page.configuration_ready()
    page.set_available_columns(["Value", "Other"], logical_types={"Value": "text"})
    assert not page.configuration_ready()
    page.set_available_columns(["Value", "Other"], logical_types={"Value": "date"},
                               display_formats={"Value": "%Y/%m/%d"})
    assert page.configuration_ready()
    assert editor._display_formats == {"Value": "%Y/%m/%d"}
    assert editor.rows()[0][2:] == ["01.10.2026", "31.10.2026"]


def test_step_dialog_passes_selected_source_conversion_metadata_and_refreshes(app, tmp_path):
    settings = copy.deepcopy(STEP_TEMPLATES["filter_rows"])
    settings["conditions"] = [{"column": "Value", "operator": "between",
                               "value": "01.10.2026", "value2": "31.10.2026"}]
    step = {"id": "filter", "name": "Filter", "type": "filter_rows", "output": "filtered",
            "inputs": {"source": "dates"}, "settings": settings}
    outputs = [
        {"label": "Converted DATE", "value": "dates", "schema": ["Value"],
         "logical_types": {"Value": "date"}, "display_formats": {"Value": "%d.%m.%Y"}},
        {"label": "Converted TEXT", "value": "texts", "schema": ["Value"],
         "logical_types": {"Value": "text"}, "display_formats": {}},
    ]
    dialog = dialogs.StepDialog(step, outputs, base_directory=tmp_path)
    try:
        dialog._refresh_schema_selectors(force=True)
        page = dialog._settings_pages["filter_rows"]
        assert page.configuration_ready()
        assert page.widgets["conditions"]._logical_types == {"Value": "date"}
        dialog.source_combo.setCurrentIndex(dialog.source_combo.findData("texts"))
        dialog._refresh_schema_selectors()
        assert not page.configuration_ready()
        assert page.widgets["conditions"]._logical_types == {"Value": "text"}
        dialog.source_combo.setCurrentIndex(dialog.source_combo.findData("dates"))
        dialog._refresh_schema_selectors()
        assert page.configuration_ready()
        assert page.widgets["conditions"]._display_formats == {"Value": "%d.%m.%Y"}
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
