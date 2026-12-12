"""One global x3/x6/x9 worker setting for all parallel task runtimes."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from app.core.parallel_workers import WORKER_OPTIONS, normalise_parallel_workers
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture(autouse=True)
def _unconstrained_test_memory(monkeypatch):
    from app.core import run_context
    monkeypatch.setattr(run_context, "available_physical_ram_bytes", lambda: None)


def _runner(tmp_path: Path, count: int) -> ScenarioRunner:
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "workers_369", "name": "Workers", "steps": [], "options": {"parallel_workers": count}}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario)


@pytest.mark.parametrize("saved,selected", [
    (None, 3), (0, 3), (1, 3), (2, 3), (3, 3), (4, 6), (5, 6),
    (6, 6), (7, 9), (8, 9), (9, 9), (100, 9), (-1, 3), ("9", 9), ("bad", 3),
])
def test_worker_choices_normalize_legacy_values_without_exceeding_nine(saved, selected):
    assert WORKER_OPTIONS == (3, 6, 9)
    assert normalise_parallel_workers(saved) == selected


@pytest.mark.parametrize("saved,selected", [(1, 3), (2, 3), (3, 3), (5, 6), (6, 6), (9, 9), (10, 9)])
def test_scenario_runner_uses_selected_worker_count_without_modifying_old_setting(tmp_path, saved, selected):
    runner = _runner(tmp_path, saved)
    try:
        assert runner.parallel_workers == selected
        assert runner.scenario["options"]["parallel_workers"] == saved
    finally:
        runner.close()


def test_nine_worker_io_executor_runs_nine_items_concurrently_in_order(tmp_path):
    runner = _runner(tmp_path, 9)
    gate = Barrier(9, timeout=10)

    def job(value: int) -> int:
        gate.wait()
        return value * 2

    try:
        result = list(runner._parallel_map(job, range(9)))
        assert result == list(range(0, 18, 2))
    finally:
        runner.close()


def test_nine_worker_cpu_executor_receives_actual_nine_process_limit(tmp_path, monkeypatch):
    from app.core import run_context

    configured: list[int] = []

    class TestExecutor(ThreadPoolExecutor):
        def __init__(self, max_workers, mp_context):
            configured.append(max_workers)
            super().__init__(max_workers=max_workers)

    monkeypatch.setattr(run_context, "ProcessPoolExecutor", TestExecutor)
    runner = _runner(tmp_path, 9)
    try:
        assert list(runner._parallel_process_map(lambda x: x + 1, range(7))) == list(range(1, 8))
        assert configured == [3, 3, 3]
    finally:
        runner.close()


def test_scenario_selector_and_theme_use_only_new_three_modes():
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert "for workers in WORKER_OPTIONS:" in source
    assert '6: "#F57C00"' in source
    assert '9: "#111111"' in source
    assert '1: "#0F6CBD"' not in source
    assert "max(1, min(3," not in source


def test_worker_buttons_keep_existing_layout_and_icons_in_gui():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import ScenarioCard, scenario_core_accent

    app = QApplication.instance() or QApplication([])
    card = ScenarioCard(
        "test", "Test", "", "pending", editable=True, locked=False,
        can_start=True, can_stop=False, parallel_workers=9,
    )
    events = []
    card.parallel_workers_changed.connect(lambda scenario_id, workers: events.append((scenario_id, workers)))
    try:
        assert tuple(card.parallel_buttons) == (3, 6, 9)
        assert card.parallel_buttons[9].isChecked()
        for count in (3, 6, 9):
            assert card.parallel_buttons[count].accessibleName() == f"x{count} Worker"
            assert not card.parallel_buttons[count].icon().isNull()
            assert scenario_core_accent(count).isValid()
        card.parallel_buttons[3].click()
        assert events == [("test", 3)]
        assert card.parallel_buttons[3].isChecked()
        card.set_parallel_workers(2, enabled=True)
        assert card.parallel_buttons[3].isChecked()
        card.parallel_buttons[9].click()
        assert events[-1] == ("test", 9)
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()
