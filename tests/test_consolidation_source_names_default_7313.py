"""New consolidation settings keep source names; saved opt-outs survive."""
from __future__ import annotations

import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import SettingsPage, StepDialog


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["consolidation-source-default"])


def test_new_template_enables_source_names_and_persists(application):
    assert STEP_TEMPLATES["multi_source_consolidate"]["prefix_source_columns"] is True
    created = SettingsPage("multi_source_consolidate", copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"]))
    reopened = None
    try:
        assert created.widgets["prefix_source_columns"].isChecked()
        sections = dict(created.sections)
        assert not sections["Umgang mit Werten in gleichnamigen Spalten"].isEnabled()
        saved = created.value()
        assert saved["prefix_source_columns"] is True
        reopened = SettingsPage("multi_source_consolidate", saved)
        assert reopened.widgets["prefix_source_columns"].isChecked()
        assert reopened.value()["prefix_source_columns"] is True
    finally:
        created.close()
        if reopened is not None:
            reopened.close()


@pytest.mark.parametrize("missing_field", [False, True])
def test_saved_disabled_or_missing_source_names_survive_save_and_reopen(application, missing_field):
    settings = copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"])
    if missing_field:
        settings.pop("prefix_source_columns")
    else:
        settings["prefix_source_columns"] = False
    created = SettingsPage("multi_source_consolidate", settings)
    reopened = None
    saved_dialog = None
    try:
        assert not created.widgets["prefix_source_columns"].isChecked()
        saved = created.value()
        assert saved["prefix_source_columns"] is False
        reopened = SettingsPage("multi_source_consolidate", saved)
        assert not reopened.widgets["prefix_source_columns"].isChecked()
        assert reopened.value()["prefix_source_columns"] is False
        assert dict(reopened.sections)["Umgang mit Werten in gleichnamigen Spalten"].isEnabled()
        # Opening an existing task uses its saved settings rather than filling
        # the absent field from the current new-task template.
        saved_dialog = StepDialog({"id": "old", "type": "multi_source_consolidate", "name": "Old consolidation",
                                   "inputs": {}, "output": "old_result", "settings": settings}, [])
        assert saved_dialog.value()["settings"]["prefix_source_columns"] is False
    finally:
        created.close()
        if reopened is not None:
            reopened.close()
        if saved_dialog is not None:
            saved_dialog.close()


def test_new_task_type_selection_uses_default_and_reopens_with_same_choice(application):
    outputs = [{"label": "First source", "value": "first", "schema": ["ID", "Value"]},
               {"label": "Second source", "value": "second", "schema": ["ID", "Value"]}]
    created = StepDialog(available_outputs=outputs)
    reopened = None
    try:
        created._ensure_base_pages()
        created._type_buttons["multi_source_consolidate"].click()
        saved = created.value()
        assert saved["type"] == "multi_source_consolidate"
        assert saved["settings"]["prefix_source_columns"] is True
        reopened = StepDialog(saved, outputs)
        assert reopened.value()["settings"]["prefix_source_columns"] is True
    finally:
        created.close()
        if reopened is not None:
            reopened.close()
