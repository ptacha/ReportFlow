"""Inline parameter A/B fields and one task-global extraction error policy."""
from __future__ import annotations
import copy
import json
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QRadioButton, QToolButton
from app.excel_compat import preload_openpyxl
from app.models import new_step
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui import dialogs
from app.ui.dialogs import SettingsPage, StepDialog, _full_width_add_button
from app.ui.text_extraction_editor import ERROR_ITEMS, FUNCTION_ITEMS, ROW_HEIGHT

def rule(name="Teil", column="Code", function="left", **parameters):
    return {"name": name, "column": column, "function": function, **parameters}

@pytest.fixture(scope="module")
def application():
    preload_openpyxl()
    return QApplication.instance() or QApplication(["inline-text-extraction-tests"])

@pytest.fixture
def create(application, monkeypatch):
    made = []
    def factory(rules=None, columns=("Code", "Other"), **policy):
        page = SettingsPage("extract_text_parts", {"extractions": copy.deepcopy(rules or []), **policy})
        page.set_available_columns(list(columns))
        page.resize(1150, 720)
        page.show()
        QApplication.processEvents()
        made.append(page)
        return page, page.widgets["extractions"]
    monkeypatch.setattr(dialogs, "exec_fixed_dialog", lambda *a, **k: pytest.fail("Rules must be edited inline"))
    with capture_qt_callback_exceptions() as errors:
        yield factory
        for page in made:
            page.close()
            page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
    assert not errors

def choose(control, value):
    index = control.findData(value)
    assert index >= 0
    control.setCurrentIndex(index)
    QApplication.processEvents()

def test_add_is_inline_and_only_needed_fields_are_invalid(create):
    page, editor = create()
    assert not page.configuration_ready()
    assert [editor.table.horizontalHeaderItem(i).text() for i in range(6)] == ["Neue Spalte", "Quellspalte", "Funktion", "Parameter A", "Parameter B", "Aktionen"]
    _full_width_add_button(editor.table).click()
    c = editor.controls(0)
    assert c["column"].currentData() == "Code" and c["parameter_a"].text() == "1"
    assert c["parameter_a"]._prefix.text() == "Anzahl"
    assert not c["parameter_b"].isEnabled() and c["parameter_b"].text() == ""
    assert c["name"].hasFocus() and c["name"].property("extractionInvalid")
    assert not c["parameter_a"].property("extractionInvalid") and not c["parameter_b"].property("extractionInvalid")
    c["name"].setText("Anfang")
    assert page.configuration_ready() and not editor.error_note.isVisible()
    assert page.value() == {"extractions": [rule("Anfang", count=1)], "error_mode": "empty", "fixed_value": ""}
    assert not any("Position und Teilnummer" in label.text() for label in page.findChildren(QLabel))

@pytest.mark.parametrize("function,parameters,prefixes", [
    ("left", {"count": 0}, ("Anzahl", "")), ("right", {"count": 6}, ("Anzahl", "")),
    ("position", {"start": 4, "count": 6}, ("Position", "Anzahl")),
    ("delimiter", {"delimiter": " - ", "part_number": 2}, ("Trennzeichen", "Teilnummer")),
])
def test_function_prefixes_inside_fields_and_settings_reopen(create, function, parameters, prefixes):
    saved_rule = rule(function=function, **parameters)
    page, editor = create([saved_rule], error_mode="fixed", fixed_value=" 0007 ")
    c = editor.controls(0)
    assert page.configuration_ready()
    assert tuple(c[key]._prefix.text() for key in ("parameter_a", "parameter_b")) == prefixes
    assert c["parameter_b"].isEnabled() == (function in {"position", "delimiter"})
    assert [c["function"].itemText(i) for i in range(4)] == [label for label, _ in FUNCTION_ITEMS]
    mode = page.widgets["error_mode"]
    assert isinstance(mode, dialogs.InlineRadioChoice)
    buttons = mode.findChildren(QRadioButton)
    assert len(buttons) == 3
    assert [button.text() for button in buttons] == [label for label, _ in ERROR_ITEMS]
    assert page.widgets["fixed_value"].width() == 220
    actual = json.loads(json.dumps(page.value()))
    assert actual == {"extractions": [saved_rule], "error_mode": "fixed", "fixed_value": " 0007 "}
    assert not ({"error_mode", "fixed_value"} & set(actual["extractions"][0]))
    reopened, _ = create(actual["extractions"], error_mode=actual["error_mode"], fixed_value=actual["fixed_value"])
    assert reopened.value() == actual and editor.table.rowHeight(0) == ROW_HEIGHT

def test_prefix_cannot_be_selected_or_edited_with_value(create):
    page, editor = create([rule(count=12)])
    field = editor.controls(0)["parameter_a"]
    field.setFocus()
    QTest.keyClick(field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert field.selectedText() == "12"
    QTest.keyClick(field, Qt.Key.Key_Backspace)
    QTest.keyClicks(field, "002")
    assert field.text() == "002" and field._prefix.text() == "Anzahl"
    assert page.value()["extractions"][0]["count"] == 2

def test_function_changes_do_not_reinterpret_stale_parameters_or_change_row_height(create):
    page, editor = create([rule(count="bad", delimiter="stale", part_number=999)])
    c = editor.controls(0)
    height = editor.table.rowHeight(0)
    choose(c["function"], "delimiter")
    assert c["parameter_a"].text() == "" and c["parameter_b"].text() == "1"
    assert not page.configuration_ready()
    c["parameter_a"].setText("; ")
    c["parameter_b"].setText("2")
    assert page.value()["extractions"] == [rule(function="delimiter", delimiter="; ", part_number=2)]
    choose(c["function"], "position")
    assert c["parameter_a"].text() == "1" and c["parameter_b"].text() == "1"
    c["parameter_a"].setText("4")
    c["parameter_b"].setText("6")
    choose(c["function"], "left")
    assert c["parameter_a"].text() == "6" and c["parameter_b"].text() == ""
    assert not c["parameter_b"].isEnabled() and c["parameter_b"]._prefix.text() == ""
    assert page.value()["extractions"] == [rule(count=6)] and editor.table.rowHeight(0) == height

@pytest.mark.parametrize("function,parameters,field", [
    ("left", {"count": -1}, "parameter_a"), ("right", {"count": "2.0"}, "parameter_a"),
    ("left", {"count": 2.0}, "parameter_a"), ("left", {"count": ""}, "parameter_a"),
    ("position", {"count": 3, "start": 0}, "parameter_a"),
    ("delimiter", {"delimiter": "", "part_number": 1}, "parameter_a"),
    ("delimiter", {"delimiter": "-", "part_number": 0}, "parameter_b"),
])
def test_invalid_active_fields_are_red_and_value_safe(create, function, parameters, field):
    page, editor = create([rule(function=function, **parameters)])
    assert not page.configuration_ready() and editor.controls(0)[field].property("extractionInvalid")
    assert editor.error_note.isVisible() and editor.error_note.warning_active()
    assert editor.validation_errors()[0].startswith("Extraktion von Teiltexten: Regel 1")
    assert page.value()["extractions"][0]["name"] == "Teil"

def test_large_integer_and_exact_literal_spaces_and_zeros(create):
    huge = 10 ** 90
    page, editor = create([rule(count=str(huge))])
    assert page.configuration_ready() and page.value()["extractions"][0]["count"] == huge
    c = editor.controls(0)
    choose(c["function"], "delimiter")
    c["parameter_a"].setText(" 00 ")
    c["parameter_b"].setText("002")
    choose(page.widgets["error_mode"], "fixed")
    page.widgets["fixed_value"].setText(" 000123 ")
    assert page.value() == {"extractions": [rule(function="delimiter", delimiter=" 00 ", part_number=2)], "error_mode": "fixed", "fixed_value": " 000123 "}

@pytest.mark.parametrize("names", [["code"], ["Teil", "tEIL"]])
def test_names_unique_against_input_and_other_rules(create, names):
    page, editor = create([rule(name=name, count=2) for name in names])
    assert not page.configuration_ready()
    for row in range(len(names)):
        c = editor.controls(row)
        assert c["name"].property("extractionInvalid")
        assert not c["column"].property("extractionInvalid") and not c["parameter_a"].property("extractionInvalid")

def test_one_global_policy_and_per_rule_overrides_ignored(create):
    source = [rule("A", function="delimiter", delimiter="-", part_number=1, error_mode="abort", fixed_value="bad"), rule("B", count=2, error_mode="invalid", fixed_value=123)]
    page, editor = create(source, error_mode="fixed", fixed_value="0007")
    assert page.configuration_ready()
    assert len(page.findChildren(type(page.widgets["error_mode"]), "ExtractionGlobalErrorMode")) == 1
    assert all("error_mode" not in editor.controls(row) for row in range(2))
    assert page.value()["fixed_value"] == "0007"
    assert all(not ({"error_mode", "fixed_value"} & set(item)) for item in page.value()["extractions"])
    choose(page.widgets["error_mode"], "abort")
    assert not page.widgets["fixed_value"].isEnabled() and page.value()["fixed_value"] == ""
    assert page.value()["error_mode"] == "abort"
    choose(page.widgets["error_mode"], "empty")
    assert page.value()["error_mode"] == "empty" and page.configuration_ready()

def test_invalid_global_policy_does_not_color_valid_parameters(create):
    page, editor = create([rule(count=2)], error_mode="unsupported")
    assert not page.configuration_ready() and page.widgets["error_mode"].property("extractionInvalid")
    assert not editor.controls(0)["parameter_a"].property("extractionInvalid")
    choose(page.widgets["error_mode"], "empty")
    assert page.configuration_ready() and not page.widgets["error_mode"].property("extractionInvalid")

def test_dynamic_sources_preserve_missing_reference_and_revalidate(create):
    page, editor = create([rule(count=2)])
    changes = []
    page.configurationStateChanged.connect(changes.append)
    page.set_available_columns(["Other"])
    c = editor.controls(0)
    assert c["column"].currentData() == "Code" and "nicht verfügbar" in c["column"].currentText()
    assert not page.configuration_ready() and changes[-1] is False
    choose(c["column"], "Other")
    assert page.configuration_ready() and changes[-1] is True
    page.set_available_columns(["Other", "Teil"])
    assert not page.configuration_ready() and c["name"].property("extractionInvalid")

def test_inline_actions_and_default_fit_preserve_values_and_no_orphans(create):
    page, editor = create([rule("A", count=2), rule("B", function="delimiter", delimiter="; ", part_number=2)])
    editor._move_row(1, -1)
    assert [item["name"] for item in page.value()["extractions"]] == ["B", "A"]
    assert page.value()["extractions"][0]["delimiter"] == "; "
    editor._refresh_actions()
    QApplication.processEvents()
    current = [editor.table.cellWidget(row, editor._action_column) for row in range(2)]
    assert {host for host in editor.table.findChildren(type(current[0]), "TableActionCell") if host.isVisible()} == set(current)
    assert editor.table.horizontalScrollBar().maximum() == 0
    editor.table.setColumnWidth(0, editor.table.columnWidth(0) + 20)
    assert not editor._automatic_widths
    editor.reset_column_widths()
    QApplication.processEvents()
    assert editor._automatic_widths and editor.table.horizontalScrollBar().maximum() == 0
    editor._remove_row(1)
    assert page.value()["extractions"] == [rule("B", function="delimiter", delimiter="; ", part_number=2)]

def test_keyboard_standard_add_and_delete_actions(create):
    page, editor = create()
    plus = _full_width_add_button(editor.table)
    plus.setFocus()
    QTest.keyClick(plus, Qt.Key.Key_Space)
    QTest.keyClicks(editor.controls(0)["name"], "Barcode_Anfang")
    assert page.configuration_ready()
    cell = editor.table.cellWidget(0, editor._action_column)
    remove = next(button for button in cell.findChildren(QToolButton) if button.accessibleName().endswith("löschen"))
    assert remove.focusPolicy() == Qt.FocusPolicy.StrongFocus
    remove.setFocus()
    QTest.keyClick(remove, Qt.Key.Key_Space)
    assert editor.raw_definitions() == [] and not page.configuration_ready()

def test_step_dialog_save_gate_and_output_schema(application, tmp_path):
    config = new_step("extract_text_parts", {"extractions": [rule("Prefix", count=3)], "error_mode": "fixed", "fixed_value": "0000"})
    config["inputs"] = {"source": "input"}
    editor = StepDialog(config, [{"value": "input", "label": "Quelle", "schema": ["Code", "Other"]}], tmp_path)
    try:
        editor._show_page(editor.PAGE_SETTINGS)
        page = editor._settings_pages["extract_text_parts"]
        c = page.widgets["extractions"].controls(0)
        assert page.configuration_ready() and editor.settings_save_button.isEnabled()
        c["name"].setText("Code")
        assert not editor.settings_save_button.isEnabled()
        c["name"].setText("Prefix")
        assert editor.settings_save_button.isEnabled()
        saved = json.loads(json.dumps(editor.value()))
        assert saved["inputs"] == {"source": "input"} and saved["schema"] == ["Code", "Other", "Prefix"]
        assert saved["settings"] == {"extractions": [rule("Prefix", count=3)], "error_mode": "fixed", "fixed_value": "0000"}
    finally:
        editor.close()
        editor.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
