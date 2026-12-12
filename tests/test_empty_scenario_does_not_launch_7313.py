"""An empty scenario must never create an execution/preflight error session."""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from app.paths import AppPaths
from app.storage import ScenarioRepository

ROOT = Path(__file__).resolve().parents[1]


def _method_source(path: Path, method: str) -> str:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    found = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == method]
    assert len(found) == 1
    return ast.get_source_segment(source, found[0]) or ""


def test_empty_guard_precedes_any_preflight_or_terminal_mutation():
    window_source = ROOT / "app" / "ui" / "main_window.py"
    terminal_source = ROOT / "app" / "ui" / "terminal_tab.py"
    launch = _method_source(window_source, "run_scenario")
    checking = _method_source(terminal_source, "start_check")
    assert 'if isinstance(steps, list) and not steps:' in launch
    assert launch.index('if isinstance(steps, list) and not steps:') < launch.index('self.tabs.setCurrentWidget(self.history_tab)')
    assert launch.index('if isinstance(steps, list) and not steps:') < launch.index('self.terminal_tab.start_check(')
    direct = _method_source(window_source, "run_scenario_by_id")
    assert direct.index('if isinstance(steps, list) and not steps:') < direct.index('self._select_scenario_by_id(scenario_id)')
    assert checking.index('if isinstance(steps, list) and not steps:') < checking.index('self._live_entries.clear()')
    assert 'not (isinstance(steps, list) and not steps)' in _method_source(window_source, "_scenario_card_values")


def test_validator_still_rejects_empty_scenarios_when_called_directly():
    # The guard belongs to UI execution, not to structural validators: other
    # callers still need a meaningful validation error for malformed pipelines.
    from app.core.scenario_validation import validate_scenario

    errors = validate_scenario({"id": "empty", "name": "Ohne Aufgaben", "steps": []})
    assert any("keine Aufgaben" in error for error in errors)


def test_gui_empty_scenario_has_disabled_play_button_and_no_logs(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires an actual Qt widget environment")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["reportflow-empty-scenario-test"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Leer")
    assert scenario["steps"] == []
    sid = str(scenario["id"])
    window = MainWindow(repo, paths)
    try:
        window._select_scenario_by_id(sid)
        card = window._scenario_cards[sid]
        assert not card.start_button.isEnabled()
        window.terminal_tab.append_log("Vorher", "INFO", "Alter Text")
        existing_log = window.terminal_tab.log.toPlainText()
        log_files_before = set(paths.logs_dir.rglob("*"))
        window.run_scenario()
        window.run_scenario_by_id(sid)
        assert window.terminal_tab.log.toPlainText() == existing_log
        assert not window.terminal_tab.is_checking
        assert not window.workers
        assert set(paths.logs_dir.rglob("*")) == log_files_before
        assert repo.latest_run(sid) is None
        assert window.terminal_tab.start_check(scenario, paths=paths) is False
        assert window.terminal_tab.log.toPlainText() == existing_log
        assert set(paths.logs_dir.rglob("*")) == log_files_before
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
