"""New JOIN key rows default to text without changing saved choices."""
from __future__ import annotations

import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import JoinKeyTableEditor, SettingsPage, _full_width_add_button


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["join-default-text-test"])


def add_key(application, editor, key):
    button = _full_width_add_button(editor.table)
    assert button is not None and button.isEnabled()
    button.click()
    application.processEvents()
    row = editor._data_row_count() - 1
    for column in (0, 1):
        combo = editor._combo_at(row, column)
        combo.hidePopup()
        index = combo.findData(key)
        assert index >= 0
        combo.setCurrentIndex(index)
    application.processEvents()
    return row


def page(settings=None):
    widget = SettingsPage("data_join", copy.deepcopy(settings if settings is not None else STEP_TEMPLATES["data_join"]))
    widget.set_available_columns(["ID", "Second"], ["ID", "Second"])
    return widget


def test_actual_add_button_defaults_both_transformations_for_each_new_key(application):
    editor = JoinKeyTableEditor()
    editor.set_combo_options(0, ["ID", "Second"])
    editor.set_combo_options(1, ["ID", "Second"])
    try:
        add_key(application, editor, "ID")
        assert editor.rows() == [["ID", "ID", "to_string", "to_string"]]
        assert editor._combo_at(0, 2).currentText() == "Textkonvertierung"
        assert editor._combo_at(0, 3).currentText() == "Textkonvertierung"
        add_key(application, editor, "Second")
        assert editor.rows()[1] == ["Second", "Second", "to_string", "to_string"]
    finally:
        editor.close()


def test_settings_save_and_reopen_retains_default_text_conversion(application):
    original = page()
    reopened = None
    try:
        add_key(application, original.widgets["keys"], "ID")
        saved = original.value()
        assert saved["keys"] == [{"left_column": "ID", "right_column": "ID",
                                  "left_transformations": ["to_string"], "right_transformations": ["to_string"]}]
        reopened = page(saved)
        assert reopened.widgets["keys"].rows() == [["ID", "ID", "to_string", "to_string"]]
        assert reopened.value()["keys"] == saved["keys"]
    finally:
        original.close()
        if reopened is not None:
            reopened.close()


def test_explicit_none_and_custom_choices_survive_source_refresh_save_and_reopen(application):
    original = page()
    reopened = None
    try:
        editor = original.widgets["keys"]
        first = add_key(application, editor, "ID")
        for column in (2, 3):
            combo = editor._combo_at(first, column)
            combo.setCurrentIndex(combo.findData(""))
        second = add_key(application, editor, "Second")
        for column, value in ((2, "trim"), (3, "uppercase")):
            combo = editor._combo_at(second, column)
            combo.setCurrentIndex(combo.findData(value))
        expected_rows = [["ID", "ID", "", ""], ["Second", "Second", "trim", "uppercase"]]
        original.set_available_columns(["ID", "Second", "NewLeft"], ["ID", "Second", "NewRight"])
        assert editor.rows() == expected_rows
        saved = original.value()
        assert saved["keys"][0]["left_transformations"] == saved["keys"][0]["right_transformations"] == []
        assert saved["keys"][1]["left_transformations"] == ["trim"]
        assert saved["keys"][1]["right_transformations"] == ["uppercase"]
        reopened = page(saved)
        assert reopened.widgets["keys"].rows() == expected_rows
        assert reopened.value()["keys"] == saved["keys"]
        # New rows still receive the default beside explicitly configured rows.
        third = add_key(application, reopened.widgets["keys"], "ID")
        assert reopened.widgets["keys"].rows()[third] == ["ID", "ID", "to_string", "to_string"]
        assert reopened.widgets["keys"].rows()[:2] == expected_rows
    finally:
        original.close()
        if reopened is not None:
            reopened.close()
