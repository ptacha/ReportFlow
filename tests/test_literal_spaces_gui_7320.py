"""Significant spaces survive editing, JSON persistence and task parameter reuse."""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit

from app.core.data_audit import audit_problem
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui import dialogs
from app.ui.text_extraction_editor import TextExtractionEditor
from app.ui.whitespace_line_edit import WhitespaceHighlightedLineEdit, WhitespaceHighlightedPlainTextEdit


_APP = None


@pytest.fixture
def app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/segoeui.ttf"
    if font.exists():
        QFontDatabase.addApplicationFont(str(font))
    _APP.setFont(QFont("Segoe UI", 11))
    with capture_qt_callback_exceptions() as errors:
        yield _APP
    assert not errors


FIELDS = [
    ("csv_merge", "missing_value_custom", {"missing_value_mode": "custom"}),
    ("multi_source_consolidate", "custom_separator", {"separator_mode": "custom", "value_conflict": "join_unique"}),
    ("data_join", "right_suffix", {"name_conflict_action": "suffix"}),
    ("concat_column_values", "custom_separator", {"separator_mode": "custom"}),
    ("xml_read", "separator_custom", {"separator_mode": "custom", "multiple_mode": "join"}),
    ("xml_read", "missing_value_custom", {"missing_value_mode": "custom"}),
    ("extract_text_parts", "fixed_value", {"error_mode": "fixed"}),
]


@pytest.mark.parametrize("kind,key,settings", FIELDS)
@pytest.mark.parametrize("literal", [" a / b ", " "])
def test_literal_fields_preserve_typed_spaces_after_focus_loss_and_json(app, tmp_path, kind, key, settings, literal):
    page = dialogs.SettingsPage(kind, settings)
    reopened = None
    try:
        page.resize(1100, 900)
        page.show()
        page.activateWindow()
        QApplication.setActiveWindow(page)
        app.processEvents()
        field = page.widgets[key]
        assert isinstance(field, WhitespaceHighlightedLineEdit)
        field.setFocus()
        app.processEvents()
        assert field.hasFocus()
        QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(field, literal)
        field.clearFocus()
        app.processEvents()
        assert field.text() == literal
        saved = page.value()
        file = tmp_path / "task.json"
        file.write_text(json.dumps(saved), encoding="utf-8")
        loaded = json.loads(file.read_text(encoding="utf-8"))
        reopened = dialogs.SettingsPage(kind, loaded)
        assert loaded[key] == reopened.widgets[key].text() == reopened.value()[key] == literal
    finally:
        if reopened is not None:
            reopened.close()
        page.close()


@pytest.mark.parametrize("key,mask", [
    ("source_date_format", " %d.%m.%Y "), ("target_date_format", " %d.%m.%Y "),
    ("source_time_format", " %H:%M "), ("target_time_format", " %H:%M "),
])
def test_custom_masks_keep_literal_spaces_in_both_saved_fields(app, key, mask):
    custom = key + "_custom"
    page = dialogs.SettingsPage("convert_data_type", {key: "__custom__", custom: mask})
    try:
        field = page.widgets[custom]
        assert isinstance(field, WhitespaceHighlightedLineEdit) and field.isEnabled()
        saved = json.loads(json.dumps(page.value()))
        assert saved[key] == saved[custom] == mask
        reopened = dialogs.SettingsPage("convert_data_type", saved)
        try:
            assert reopened.value()[key] == reopened.widgets[custom].text() == mask
        finally:
            reopened.close()
    finally:
        page.close()


def _audit(values):
    editor = dialogs.DataAuditRulesEditor([{"column": "Text", "condition": "allowed_list", "value": values}])
    editor.set_combo_options(0, ["Text", "Other"])
    return editor


@pytest.mark.parametrize("values", [[" A ", " ", "", "A;B", "😀 X "], [""], [" "]])
def test_audit_literal_list_survives_json_column_refresh_reorder_and_reopen(app, values):
    editor = _audit(values)
    try:
        assert editor.is_complete()
        editor.set_combo_options(0, ["Text", "Other", "Third"])
        editor.add_row(["Other", "fixed_value", "x"])
        editor._move_row(0, 1)
        definition = json.loads(json.dumps(editor.definitions()))[1]
        assert definition["value"] == values
        restored = dialogs.DataAuditRulesEditor([definition])
        try:
            assert restored.definitions()[0]["value"] == values
            for value in values:
                assert not audit_problem("Text", "allowed_list", restored.definitions()[0]["value"], value)
            assert audit_problem("Text", "allowed_list", values, "not allowed")
        finally:
            restored.close()
    finally:
        editor.close()


def test_legacy_audit_list_keeps_previous_matches_and_uses_list_button(app):
    editor = _audit(" A ; B ; ; ")
    try:
        assert editor.definitions()[0]["value"] == ["A", "B"]
        assert editor.table.cellWidget(0, 2).findChild(QLineEdit) is None
        assert not audit_problem("Text", "allowed_list", editor.definitions()[0]["value"], "A")
        assert audit_problem("Text", "allowed_list", editor.definitions()[0]["value"], " A ")
    finally:
        editor.close()


def test_audit_list_dialog_is_shared_marked_and_accepted_values_remain_literal(app, monkeypatch):
    editor = _audit(["old"])
    def accept(dialog):
        assert dialog.windowTitle() == "Datenaudit: Liste bearbeiten"
        assert isinstance(dialog.values_edit, WhitespaceHighlightedPlainTextEdit)
        dialog.values_edit.setPlainText(" A \n \nA;B")
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(dialogs, "exec_fixed_dialog", accept)
    try:
        editor.table.cellWidget(0, 2).findChild(dialogs.QPushButton).click()
        assert editor.definitions()[0]["value"] == [" A ", " ", "A;B"]
    finally:
        editor.close()


def test_audit_condition_switch_preserves_list_and_single_literal(app):
    editor = dialogs.DataAuditRulesEditor([{"column": "Text", "condition": "fixed_value", "value": " A "}])
    editor.set_combo_options(0, ["Text"])
    try:
        condition = editor._combo_at(0, 1)
        condition.setCurrentIndex(condition.findData("allowed_list"))
        assert editor.definitions()[0]["value"] == [" A "]
        editor._set_list_parameter(0, [" B ", " "], cached_text=" A ")
        condition.setCurrentIndex(condition.findData("fixed_value"))
        assert editor.definitions()[0]["value"] == " A "
        condition.setCurrentIndex(condition.findData("allowed_list"))
        assert editor.definitions()[0]["value"] == [" B ", " "]
        condition.setCurrentIndex(condition.findData("date_format"))
        assert editor.table.cellWidget(0, 2).findChild(dialogs.QComboBox, "AuditDateFormatCombo") is not None
        condition.setCurrentIndex(condition.findData("allowed_list"))
        assert editor.definitions()[0]["value"] == [" B ", " "]
    finally:
        editor.close()


@pytest.mark.parametrize("active_condition", ["allowed_list", "fixed_value", "date_format"])
def test_audit_row_move_carries_hidden_list_and_text_caches(app, active_condition):
    editor = dialogs.DataAuditRulesEditor([{"column": "Text", "condition": "fixed_value", "value": " A "}])
    editor.set_combo_options(0, ["Text", "Other"])
    try:
        combo = editor._combo_at(0, 1)
        combo.setCurrentIndex(combo.findData("allowed_list"))
        editor._set_list_parameter(0, [" B ", " "], cached_text=" A ")
        combo.setCurrentIndex(combo.findData(active_condition))
        editor.add_row(["Other", "fixed_value", "unchanged"])
        editor._move_row(0, 1)
        moved = editor._combo_at(1, 1)
        moved.setCurrentIndex(moved.findData("allowed_list"))
        assert editor.definitions()[1]["value"] == [" B ", " "]
        if active_condition == "allowed_list":
            moved.setCurrentIndex(moved.findData("fixed_value"))
            assert editor.definitions()[1]["value"] == " A "
        assert editor.definitions()[0]["value"] == "unchanged"
    finally:
        editor.close()


def test_audit_page_stores_typed_list_and_rejects_empty_list(app):
    page = dialogs.SettingsPage("data_audit", {"result_column": "Audit", "rules": [
        {"column": "Text", "condition": "allowed_list", "value": [" ", " A "]}]})
    try:
        page.set_available_columns(["Text"])
        assert page.configuration_ready()
        assert page.value()["rules"][0]["value"] == [" ", " A "]
        page.widgets["rules"]._set_list_parameter(0, [])
        assert not page.configuration_ready()
    finally:
        page.close()


def test_filter_and_extraction_reuse_marker_with_prefixes_and_literal_delimiter(app):
    filter_editor = dialogs.FilterConditionsEditor(["Spalte", "Bedingung", "Wert", "Zweiter Wert"],
        {0: [("Text", "Text")], 1: [("Enthält", "contains"), ("Zwischen", "between")]})
    extraction = TextExtractionEditor([{"name": "Part", "column": "Text", "function": "delimiter",
        "delimiter": " ", "part_number": 2}], ["Text"])
    try:
        filter_editor.set_rows([["Text", "contains", " .pdf", ""]])
        field = filter_editor._entry(0, 2)
        assert isinstance(field, WhitespaceHighlightedLineEdit)
        field.editingFinished.emit()
        assert filter_editor.definitions()[0]["value"] == " .pdf"
        controls = extraction.controls(0)
        assert isinstance(controls["parameter_a"], WhitespaceHighlightedLineEdit)
        assert controls["parameter_a"]._space_markers_enabled
        assert not controls["parameter_b"]._space_markers_enabled
        assert controls["parameter_a"]._prefix.text() == "Trennzeichen"
        assert extraction.validated_definitions()[0]["delimiter"] == " "
    finally:
        extraction.close()
        filter_editor.close()


def test_multiline_markers_are_decorations_at_utf16_space_positions(app):
    edit = WhitespaceHighlightedPlainTextEdit()
    try:
        value = "😀 X \n \nA;B"
        edit.setPlainText(value)
        edit._space_highlighter.rehighlight()
        app.processEvents()
        first = edit.document().firstBlock()
        ranges = [(r.start, r.length, r.format.background().color().name()) for r in first.layout().formats()]
        assert ranges == [(2, 1, "#fff2a8"), (4, 1, "#fff2a8")]
        second = first.next()
        assert [(r.start, r.length) for r in second.layout().formats()] == [(0, 1)]
        assert edit.toPlainText() == value
        edit.selectAll()
        edit.copy()
        assert app.clipboard().text() == value
    finally:
        edit.close()


def test_list_dialog_fixed_size_hint_respects_its_minimum_width(app):
    dialog = dialogs.FilterValueListDialog([" "])
    try:
        assert dialog.sizeHint().width() >= 530
        assert dialog.values() == [" "]
    finally:
        dialog.close()


def _yellow_pixels(image):
    return {(x, y) for y in range(image.height()) for x in range(image.width())
            if (lambda c: c.red() > 235 and 225 < c.green() < 250 and 130 < c.blue() < 195)(image.pixelColor(x, y))}


@pytest.mark.parametrize("prefix", ["Von", "Bis", "Trennzeichen"])
def test_space_marker_stays_in_editable_area_beside_fixed_prefix(app, prefix):
    edit = dialogs.FilterValueEdit(" A ")
    try:
        edit.setStyleSheet("QLineEdit { background: white; color: black; border: 1px solid #888888; }")
        edit.resize(360, 38)
        edit.set_prefix(prefix)
        edit.show()
        edit.clearFocus()
        app.processEvents()
        pixels = _yellow_pixels(edit.grab().toImage())
        assert pixels
        assert min(x for x, y in pixels) >= edit.textMargins().left() + 2
        assert max(x for x, y in pixels) < edit.width() - 3
        edit.set_space_markers_enabled(False)
        app.processEvents()
        assert not _yellow_pixels(edit.grab().toImage())
        assert edit.text() == " A " and edit._prefix.text() == prefix
    finally:
        edit.close()


def test_multiline_space_only_row_has_visible_yellow_marker(app):
    edit = WhitespaceHighlightedPlainTextEdit()
    try:
        edit.setStyleSheet("QPlainTextEdit { background: white; color: black; }")
        edit.setPlainText(" A \n \nB")
        edit.resize(380, 180)
        edit.show()
        edit.clearFocus()
        app.processEvents()
        pixels = _yellow_pixels(edit.grab().toImage())
        assert pixels
        first = edit.document().firstBlock()
        next_y = round(edit.blockBoundingGeometry(first.next()).translated(edit.contentOffset()).y()) + edit.viewport().y()
        assert any(y >= next_y for x, y in pixels), "A row containing one space must remain visible"
        assert edit.toPlainText() == " A \n \nB"
    finally:
        edit.close()
