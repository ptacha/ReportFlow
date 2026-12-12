"""Regression: CSV auto mode must never disable the mode selector or hide parse errors.

These GUI tests also cover the full source-selection -> schema-ready -> save path
for both the single-file CSV importer and the CSV folder merge task.
"""
from __future__ import annotations

import ast
import os
import time
from pathlib import Path

import pytest

from app.task_catalog import STEP_TEMPLATES

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

DIALOGS_PATH = Path(__file__).resolve().parents[1] / "app" / "ui" / "dialogs.py"


def wait_for_csv(page, timeout=20):
    from PySide6.QtTest import QTest
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QTest.qWait(10)
        if (not page._csv_structure_token and not page._csv_structure_debounce.isActive()
                and not page._csv_structure_controller._jobs):
            return
    pytest.fail("CSV child did not finish: " + page.widgets["csv_structure_status"].text())


def test_mode_toggle_disables_only_individual_csv_fields():
    """The old bug disabled a shared SettingsGridLayout parent and every radio."""
    tree = ast.parse(DIALOGS_PATH.read_text(encoding="utf-8"))
    cls = next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == "SettingsPage")
    fn = next(x for x in cls.body if isinstance(x, ast.FunctionDef) and x.name == "_connect_csv_format_mode")
    source = ast.get_source_segment(DIALOGS_PATH.read_text(encoding="utf-8"), fn)
    assert "labelForField" in source
    assert "field.parentWidget()" not in source.replace("`field.parentWidget()`", "")
    assert "row.setEnabled" not in source
    assert "field.setEnabled(enabled)" in source
    assert "mode.currentIndexChanged.connect" in source
    for kind in ("csv_load", "csv_merge"):
        assert STEP_TEMPLATES[kind]["csv_format_mode"] == "automatic"


@pytest.mark.parametrize("task", ["csv_load", "csv_merge"])
def test_csv_pick_source_switch_manual_auto_and_save(task, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication([])
    directory = tmp_path / "csv_sources"
    directory.mkdir()
    source = directory / "data.csv"
    source.write_text('"ID";"Name"\n"001";"Berlin"\n"002";"Köln"\n', encoding="utf-8-sig")
    page = SettingsPage(task, dict(STEP_TEMPLATES[task]))
    try:
        page.show()
        app.processEvents()
        mode = page.widgets["csv_format_mode"]
        assert mode.currentData() == "automatic"
        assert mode.isEnabled(), "Mode radio must not inherit disabled CSV-format parent"
        assert all(button.isEnabled() for button in mode._buttons)
        assert all(not page.widgets[k].isEnabled() for k in (
            "encoding", "delimiter", "quote_character", "header_mode", "custom_columns"
        ))

        picker = page.widgets["file" if task == "csv_load" else "source_directory"]
        picker.setText(str(source if task == "csv_load" else directory))
        picker.pathCommitted.emit(picker.text())
        wait_for_csv(page)
        assert page.structure_ready(), page.widgets["csv_structure_status"].text()
        assert page._discovered_columns == ["ID", "Name"]
        assert not page.widgets["csv_structure_status"].text()
        assert page.widgets["csv_structure_status"].isHidden()

        # Physical button click, not merely a synthetic currentIndex assignment.
        mode._buttons[1].click()
        wait_for_csv(page)
        assert mode.currentData() == "manual"
        assert mode.isEnabled()
        for key in ("encoding", "delimiter", "quote_character", "header_mode"):
            assert page.widgets[key].isEnabled(), (task, key)
        assert page.structure_ready()
        assert page.value()["csv_format_mode"] == "manual"

        mode._buttons[0].click()
        wait_for_csv(page)
        assert mode.currentData() == "automatic"
        assert mode.isEnabled()
        assert all(not page.widgets[k].isEnabled() for k in (
            "encoding", "delimiter", "quote_character", "header_mode"
        ))
        assert page.structure_ready()
        assert page.value()["csv_format_mode"] == "automatic"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("task", ["csv_load", "csv_merge"])
def test_ambiguous_csv_shows_reason_and_manual_fallback(task, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication([])
    folder = tmp_path / "csv_sources"
    folder.mkdir()
    source = folder / "uncertain.csv"
    # Legitimate structure, but neither the first record nor subsequent
    # text-only rows show enough evidence that the first row is a header.
    source.write_text("RegionA;RegionB\nBerlin;Bonn\nKöln;Bremen\n", encoding="utf-8-sig")
    page = SettingsPage(task, dict(STEP_TEMPLATES[task]))
    try:
        picker = page.widgets["file" if task == "csv_load" else "source_directory"]
        picker.setText(str(source if task == "csv_load" else folder))
        page._refresh_structure_automatically()  # No modal in initial refresh.
        wait_for_csv(page)
        assert not page.structure_ready()
        assert page._csv_structure_panel.state == "error"
        assert "Kopfzeile" in page.widgets["csv_structure_status"].text()
        mode = page.widgets["csv_format_mode"]
        assert mode.isEnabled()
        mode._buttons[1].click()
        wait_for_csv(page)
        assert page.structure_ready()
        assert page._discovered_columns == ["RegionA", "RegionB"]
        assert page.value()["csv_format_mode"] == "manual"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
