"""Ordinary scenario storage failures must preserve the visible Qt application."""
from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.models import new_step
from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.ui.dialogs import NameDialog
from app.ui.main_window import MainWindow


@pytest.fixture
def gui(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["scenario-storage-failure"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Original")
    window = MainWindow(repo, paths)
    window.show()
    app.processEvents()
    hooks, notices, pulses = [], [], []
    monkeypatch.setattr(sys, "excepthook", lambda *args: hooks.append(args))

    def respond_to_dialogs():
        pulses.append(True)
        for widget in app.topLevelWidgets():
            if isinstance(widget, NameDialog) and widget.isVisible():
                widget.name_edit.setText("Geänderter Name")
                widget._accept_if_valid()
            elif isinstance(widget, QMessageBox) and widget.isVisible():
                notices.append((widget.windowTitle(), widget.text(), window.isVisible()))
                widget.accept()

    timer = QTimer(window)
    timer.setInterval(10)
    timer.timeout.connect(respond_to_dialogs)
    timer.start()
    yield app, repo, scenario, window, hooks, notices, pulses
    timer.stop()
    if window._step_editor_active:
        window._cancel_step_editor()
    window.close()
    window.deleteLater()
    app.processEvents()


def _deny_scenario_replace(monkeypatch, failure="permission"):
    from app.core import atomic_json
    replace = atomic_json.os.replace

    def deny(source, destination):
        if Path(destination).name == "scenario.json":
            if failure == "disk_full":
                raise OSError(errno.ENOSPC, "Kein Speicherplatz verfügbar")
            error = PermissionError("Datei ist schreibgeschützt")
            error.winerror = 5
            raise error
        return replace(source, destination)

    monkeypatch.setattr(atomic_json.os, "replace", deny)
    # The separate atomic-write tests exercise retry timing; here the GUI
    # boundary is checked with an actual failed filesystem commit.
    monkeypatch.setattr(atomic_json, "_REPLACE_RETRIES", 1)


@pytest.mark.parametrize("failure", ["permission", "disk_full"])
@pytest.mark.parametrize("action", ["lock", "parallel", "rename", "copy", "create", "current"])
def test_scenario_save_failure_shows_notice_and_keeps_ui_responsive(gui, monkeypatch, action, failure):
    app, repo, scenario, window, hooks, notices, pulses = gui
    sid = scenario["id"]
    primary = repo.scenario_dir(sid) / "scenario.json"
    original_bytes = primary.read_bytes()
    original_workers = window._scenario_cards[sid]._parallel_workers
    _deny_scenario_replace(monkeypatch, failure)
    card = window._scenario_cards[sid]
    if action == "lock":
        card.lock_button.click()
    elif action == "parallel":
        card.parallel_buttons[next(value for value in card.parallel_buttons if value != original_workers)].click()
    elif action == "rename":
        card.edit_button.click()
    elif action == "copy":
        card.copy_button.click()
    elif action == "create":
        window.create_scenario()
    else:
        window.current_scenario["name"] = "Nicht gespeichert"
        assert window._save_current_scenario(processing_changed=False) is False

    before = len(pulses)
    QTest.qWait(60)
    assert len(pulses) > before  # Event processing survives after the notice closes.
    assert window.isVisible()
    assert not hooks
    assert any(title == "Szenario speichern" and "Zugriffsrechte" in text and visible
               for title, text, visible in notices)
    assert primary.read_bytes() == original_bytes
    assert len(repo.list_scenarios()) == 1
    assert not window.current_scenario["locked"]
    assert window.current_scenario["name"] == "Original"
    if action == "parallel":
        assert window._scenario_cards[sid]._parallel_workers == original_workers
        assert window._scenario_cards[sid].parallel_buttons[original_workers].isChecked()
    assert not window.workers


def test_failed_task_save_keeps_editor_values_and_retry_commits_them(gui, monkeypatch):
    app, repo, scenario, window, hooks, notices, pulses = gui
    scenario["steps"] = [new_step("file_list", {"path": str(repo.paths.app_dir)})]
    scenario["steps"][0]["name"] = "Originale Aufgabe"
    repo.save_scenario(scenario)
    window.refresh_scenarios(scenario["id"])
    window.edit_step_by_id(scenario["steps"][0]["id"])
    editor = window._step_editor
    assert editor is not None
    editor.name_edit.setText("Neue Aufgabenbezeichnung")
    with monkeypatch.context() as failing:
        _deny_scenario_replace(failing)
        editor.accept()
    assert window._step_editor is editor
    assert window._step_editor_active
    assert editor.name_edit.text() == "Neue Aufgabenbezeichnung"
    assert repo.get_scenario(scenario["id"])["steps"][0]["name"] == "Originale Aufgabe"
    assert window.current_scenario["steps"][0]["name"] == "Originale Aufgabe"
    assert any("Eingaben" in text for _, text, _ in notices)
    editor.accept()
    assert not window._step_editor_active
    assert repo.get_scenario(scenario["id"])["steps"][0]["name"] == "Neue Aufgabenbezeichnung"
    before = len(pulses)
    QTest.qWait(60)
    assert len(pulses) > before
    assert window.isVisible() and not hooks


@pytest.mark.parametrize("action", ["lock", "parallel"])
def test_backup_failure_after_primary_commit_reconciles_display_with_disk(gui, monkeypatch, action):
    app, repo, scenario, window, hooks, notices, pulses = gui
    from app.core import atomic_json
    replace = atomic_json.os.replace

    def deny_backup(source, destination):
        if Path(destination).name == "scenario.json.bak":
            raise OSError(errno.ENOSPC, "Kein Speicherplatz für Sicherung")
        return replace(source, destination)

    monkeypatch.setattr(atomic_json.os, "replace", deny_backup)
    card = window._scenario_cards[scenario["id"]]
    if action == "lock":
        card.lock_button.click()
    else:
        card.parallel_buttons[6].click()
    stored = repo.get_scenario(scenario["id"])
    assert window.current_scenario == stored
    if action == "lock":
        assert stored["locked"]
        assert not card.edit_button.isEnabled()
    else:
        assert stored["options"]["parallel_workers"] == 6
        assert card.parallel_buttons[6].isChecked()
    assert notices and not hooks and window.isVisible()


@pytest.mark.parametrize("action", ["lock", "parallel", "rename", "copy"])
def test_corrupt_scenario_after_card_creation_is_a_recoverable_read_error(gui, action):
    app, repo, scenario, window, hooks, notices, pulses = gui
    sid = scenario["id"]
    primary = repo.scenario_dir(sid) / "scenario.json"
    primary.write_text("{broken", encoding="utf-8")
    primary.with_suffix(".json.bak").unlink(missing_ok=True)
    card = window._scenario_cards[sid]
    previous_workers = card._parallel_workers
    if action == "lock":
        card.lock_button.click()
    elif action == "parallel":
        card.parallel_buttons[6].click()
    elif action == "rename":
        card.edit_button.click()
    else:
        card.copy_button.click()
    before = len(pulses)
    QTest.qWait(60)
    assert len(pulses) > before
    assert window.isVisible() and not hooks
    assert any(title == "Szenario laden" and "Sicherung" in text and visible
               for title, text, visible in notices)
    assert primary.read_text(encoding="utf-8") == "{broken"
    assert window.current_scenario["name"] == "Original"
    assert not window.current_scenario["locked"]
    if action == "parallel":
        assert card._parallel_workers == previous_workers
