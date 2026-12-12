"""Windows/Qt editor regressions for the optional exclusion list."""
from __future__ import annotations

import copy

import pytest

PySide6 = pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from app.models import new_step
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import ExcludedPathsEditor, SettingsPage, StepDialog


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("task_type", ["file_list", "csv_merge"])
def test_exclusions_are_last_settings_section_and_roundtrip(qt_app, task_type):
    settings = copy.deepcopy(STEP_TEMPLATES[task_type])
    settings["excluded_paths"] = [
        {"type": "folder", "path": r"C:\Archiv"},
        {"type": "file", "path": r"C:\Daten\falsch.csv"},
    ]
    settings["excluded_output"] = "excluded_old_name"
    page = SettingsPage(task_type, settings)
    assert page.sections[-1][0] == "Auszuschließende Dateien und Ordner (optional)"
    editor = page.widgets["excluded_paths"]
    assert isinstance(editor, ExcludedPathsEditor)
    assert editor.table.columnCount() == 3
    assert editor.table.horizontalHeaderItem(0).text() == "Typ"
    assert editor.table.horizontalHeaderItem(1).text() == "Pfad"
    assert editor.definitions() == settings["excluded_paths"]
    assert page.widgets["save_excluded_output"].isChecked()
    saved = page.value()
    assert saved["excluded_paths"] == settings["excluded_paths"]
    assert saved["excluded_output"] == "excluded_old_name"

    page.widgets["save_excluded_output"].setChecked(False)
    assert page.value()["excluded_output"] == ""
    page.deleteLater()


def test_new_exclusion_output_gets_unique_name_from_step_id(qt_app):
    settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
    step = new_step("file_list", settings)
    dialog = StepDialog(step, [])
    dialog._ensure_base_pages()
    page = dialog._settings_pages["file_list"]
    page.widgets["save_excluded_output"].setChecked(True)
    output = dialog.value()
    assert output["settings"]["excluded_output"].startswith("Ausgeschlossene_Eintraege_")
    dialog.deleteLater()


def test_exclusion_list_adds_direct_editors_without_a_modal_dialog(qt_app, monkeypatch):
    from PySide6.QtWidgets import QComboBox, QHeaderView, QLineEdit, QToolButton
    from types import SimpleNamespace
    import app.ui.dialogs as dialogs_module
    from app.ui.dialogs import FORM_CONTROL_HEIGHT, _full_width_add_button

    editor = ExcludedPathsEditor()
    try:
        table = editor.table
        header = table.horizontalHeader()
        assert header.sectionResizeMode(0) == QHeaderView.ResizeMode.Fixed
        assert table.columnWidth(0) <= 135
        assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Stretch
        plus = _full_width_add_button(table)
        assert plus is not None and plus.isEnabled()
        plus.click()
        assert table.rowCount() == 2  # One data row and one plus row.
        combo = table.cellWidget(0, 0).findChild(QComboBox, "ExclusionTypeCombo")
        path = table.cellWidget(0, 1).findChild(QLineEdit, "ExclusionPathEdit")
        action_host = table.cellWidget(0, 2)
        browse = action_host.findChild(QToolButton, "ExclusionBrowseButton")
        assert combo is not None and path is not None and browse is not None
        assert table.cellWidget(0, 1).findChild(QToolButton, "ExclusionBrowseButton") is None
        assert [button.property("tableActionIcon") for button in action_host.findChildren(QToolButton)] == ["folder", "delete"]
        assert browse.autoRaise() and browse.width() == browse.height()
        assert combo.height() == path.height() == FORM_CONTROL_HEIGHT
        assert combo.currentData() == "file"
        assert not plus.isEnabled()  # A blank exclusion cannot silently disappear on save.
        path.setText(r"C:\Daten\unwanted.csv")
        assert plus.isEnabled()
        assert editor.definitions() == [{"type": "file", "path": r"C:\Daten\unwanted.csv"}]
        assert len(table.cellWidget(0, 2).findChildren(QToolButton)) == 2

        selected = []
        def fake_file_dialog(*args):
            selected.append("file")
            return (r"C:\New\chosen.csv", "")
        def fake_folder_dialog(*args):
            selected.append("folder")
            return r"C:\New\Archive"
        monkeypatch.setattr(dialogs_module, "QFileDialog", SimpleNamespace(
            getOpenFileName=fake_file_dialog, getExistingDirectory=fake_folder_dialog,
        ))
        browse.click()
        assert editor.definitions() == [{"type": "file", "path": r"C:\New\chosen.csv"}]
        combo.setCurrentIndex(combo.findData("folder"))
        browse.click()
        assert editor.definitions() == [{"type": "folder", "path": r"C:\New\Archive"}]
        assert selected == ["file", "folder"]
        plus.click()
        assert len(editor.definitions()) == 2
        assert editor.definitions()[1] == {"type": "file", "path": ""}
    finally:
        editor.close()


def test_exclusion_list_has_only_browse_and_delete_actions(qt_app):
    from PySide6.QtWidgets import QToolButton
    entries = [{"type": "folder", "path": r"C:\Archiv"}, {"type": "file", "path": r"C:\Alt.csv"}]
    editor = ExcludedPathsEditor(entries)
    try:
        assert editor.definitions() == entries
        for row in range(2):
            cell = editor.table.cellWidget(row, 2)
            assert [button.property("tableActionIcon") for button in cell.findChildren(QToolButton)] == ["folder", "delete"]
        editor._remove_row(0)
        assert editor.definitions() == [entries[1]]
        editor._add_inline_row()
        assert editor.definitions()[-1] == {"type": "file", "path": ""}
        editor._path_edit(1).setText(r"C:\Datei.csv")
        assert editor.definitions()[-1]["path"] == r"C:\Datei.csv"
    finally:
        editor.close()
