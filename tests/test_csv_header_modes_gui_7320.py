"""CSV header choices and migration use the same settings as execution."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def page_factory():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication([])
    pages = []

    def create(task, settings):
        page = SettingsPage(task, settings)
        pages.append(page)
        return page

    yield create

    for page in pages:
        page.close()
        page.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("task", ["csv_load", "csv_merge"])
@pytest.mark.parametrize("stored", ["each_file", "first_row", "first_file", "no_header", "none", "no"])
def test_saved_csv_header_choice_is_canonical_on_display_preview_and_save(page_factory, task, stored):
    settings = dict(STEP_TEMPLATES[task], header_mode=stored, csv_format_mode="manual")
    expected = ("no_header" if stored in {"no_header", "none", "no"}
                else "each_file" if task == "csv_merge" else "first_row")
    page = page_factory(task, settings)
    header = page.widgets["header_mode"]
    assert len(header._buttons) == 2
    assert [button.text() for button in header._buttons] == ["Vorhanden", "Nicht vorhanden"]
    assert header.currentData() == expected
    assert page._csv_parser_settings()["header_mode"] == expected
    saved = page.value()
    assert saved["header_mode"] == expected
    assert saved["csv_format_mode"] == "manual"
    assert settings["header_mode"] == stored, "Opening the editor must not mutate its caller's settings"

    reopened = page_factory(task, saved)
    assert reopened.widgets["header_mode"].currentData() == expected
    assert reopened.value()["header_mode"] == expected


@pytest.mark.parametrize("task", ["csv_load", "csv_merge"])
def test_actual_header_radio_clicks_save_only_two_supported_choices(page_factory, task):
    page = page_factory(task, dict(STEP_TEMPLATES[task], csv_format_mode="manual"))
    header = page.widgets["header_mode"]
    assert header.isEnabled()
    header._buttons[1].click()
    assert header.currentData() == "no_header"
    assert page.widgets["custom_columns"].isEnabled()
    assert page.value()["header_mode"] == "no_header"
    assert page._csv_parser_settings()["header_mode"] == "no_header"

    header._buttons[0].click()
    expected = "each_file" if task == "csv_merge" else "first_row"
    assert header.currentData() == expected
    assert not page.widgets["custom_columns"].isEnabled()
    assert page.value()["header_mode"] == expected
    assert page._csv_parser_settings()["header_mode"] == expected


@pytest.mark.parametrize("task", ["csv_load", "csv_merge"])
def test_legacy_header_normalization_preserves_automatic_format_mode(page_factory, task):
    page = page_factory(task, dict(STEP_TEMPLATES[task], header_mode="first_file", csv_format_mode="automatic"))
    mode = page.widgets["csv_format_mode"]
    header = page.widgets["header_mode"]
    expected = "each_file" if task == "csv_merge" else "first_row"
    assert mode.currentData() == "automatic"
    assert mode.isEnabled()
    assert all(button.isEnabled() for button in mode._buttons)
    assert header.currentData() == expected
    assert not header.isEnabled()
    assert all(not button.isEnabled() for button in header._buttons)
    assert not page.widgets["custom_columns"].isEnabled()
    assert page.value()["csv_format_mode"] == "automatic"
    assert page.value()["header_mode"] == expected

    mode._buttons[1].click()
    assert mode.currentData() == "manual"
    assert header.isEnabled()
    assert all(button.isEnabled() for button in header._buttons)
    assert header.currentData() == expected
    assert page.value()["header_mode"] == expected
    mode._buttons[0].click()
    assert mode.currentData() == "automatic"
    assert not header.isEnabled()


def test_obsolete_only_first_file_choices_are_absent_from_dialogs():
    from app.ui import dialogs

    source = Path(dialogs.__file__).read_text(encoding="utf-8")
    assert not hasattr(dialogs, "HEADER_MODE_ITEMS")
    assert "Nur erste Datei mit Kopfzeile" not in source
    assert dialogs.MERGE_HEADER_ITEMS == [("Vorhanden", "each_file"), ("Nicht vorhanden", "no_header")]
    assert dialogs.SINGLE_HEADER_ITEMS == [("Vorhanden", "first_row"), ("Nicht vorhanden", "no_header")]
