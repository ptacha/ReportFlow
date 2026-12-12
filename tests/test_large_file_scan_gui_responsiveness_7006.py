"""Regressions for large-volume file enumeration and cooperative cancellation."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


def _runner(tmp_path: Path, *, progress=None, cancel=None) -> ScenarioRunner:
    paths = AppPaths(
        tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios",
        tmp_path / "data" / "logs", True,
    )
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "scan", "name": "Scan", "steps": [], "options": {}}
    return ScenarioRunner(
        ScenarioRepository(paths), paths, scenario,
        task_progress=progress, cancel_check=cancel, run_id="scan_test",
    )


def _step(path: Path, *, include_hidden=True) -> dict:
    return {
        "output": "matches",
        "settings": {
            "source_directory": str(path), "recursive": True,
            "include_extensions": [".pdf"], "exclude_extensions": [],
            "include_hidden_files": include_hidden,
        },
    }


def test_many_directories_without_pdfs_do_not_flood_gui_or_log(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    folder.mkdir()
    for index in range(650):
        (folder / f"d_{index:04d}").mkdir()
    events = []
    runner = _runner(tmp_path, progress=lambda *args: events.append(args))
    try:
        ref = runner._file_list(_step(folder))
        assert ref.row_count == 0
        assert 1 <= len(events) <= 15, f"excessive GUI progress signals: {len(events)}"
        assert any("651 Ordner" in event[-1] for event in events)
        assert sum("Dateisuche:" in line for line in runner.log_messages) < 8
    finally:
        runner.close()


def test_many_filtered_files_only_report_throttled_progress(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    folder.mkdir()
    for index in range(2200):
        (folder / f"other_{index:04d}.txt").touch()
    events = []
    runner = _runner(tmp_path, progress=lambda *args: events.append(args))
    try:
        ref = runner._file_list(_step(folder))
        assert ref.row_count == 0
        assert len(events) <= 15
        assert any("2200 Dateien geprüft" in event[-1] for event in events)
    finally:
        runner.close()


def test_hidden_pdf_ancestor_metadata_is_preserved(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    hidden = folder / ".versteckt" / "more"
    hidden.mkdir(parents=True)
    (hidden / "a.pdf").touch()
    runner = _runner(tmp_path)
    try:
        ref = runner._file_list(_step(folder, include_hidden=True))
        rows = runner._store().head(ref, 10)
        assert ref.row_count == 1
        assert bool(rows.iloc[0]["_Service.Versteckt"]) is True
        ref2 = runner._file_list(_step(folder, include_hidden=False))
        assert ref2.row_count == 1
        assert bool(runner._store().head(ref2, 10).iloc[0]["_Service.Versteckt"]) is True
    finally:
        runner.close()


def test_scan_cancellation_is_checked_even_with_no_matching_files(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    folder.mkdir()
    for index in range(150):
        (folder / f"d_{index:04d}").mkdir()
    checks = {"count": 0}

    def cancelled() -> bool:
        checks["count"] += 1
        return checks["count"] >= 28

    runner = _runner(tmp_path, cancel=cancelled)
    try:
        with pytest.raises(ScenarioCancelled):
            runner._file_list(_step(folder))
        assert checks["count"] >= 28
    finally:
        runner.close()


def test_gui_task_progress_repaints_are_rate_limited(monkeypatch) -> None:
    # This test runs with PySide6 in the Windows release suite.
    pytest.importorskip("PySide6.QtWidgets")
    from app.ui import main_window

    clock = [1.0]
    monkeypatch.setattr(main_window.time, "monotonic", lambda: clock[0])
    state: dict = {"mode": "run", "progress_step_count": 1, "progress_units_per_step": 1000}
    renders: list[tuple[int, int]] = []

    def update_execution_progress(live_state, *, running):
        assert running
        renders.append((live_state["progress_value"], live_state["task_progress_value"]))

    class FakeWindow:
        _task_progress_changed = main_window.MainWindow._task_progress_changed
        _update_card_progress = main_window.MainWindow._update_card_progress
        _scenario_cards = {
            "scan": SimpleNamespace(
                last_run_label=SimpleNamespace(setText=lambda _text: None),
                update_execution_progress=update_execution_progress,
            ),
        }

        def _execution_state(self, _scenario_id):
            return state

        def _scenario_worker(self, _scenario_id):
            return object()

        def _eta_text(self, _state):
            return "ETA"

    fake = FakeWindow()
    for number in range(1000):
        fake._task_progress_changed("scan", 0, number, 1000, "Suche")
    assert state["eta_task_current"] == 999
    assert renders == [(0, 0)]

    clock[0] = 2.0
    fake._task_progress_changed("scan", 0, 1000, 1000, "Suche")
    assert renders == [(0, 0), (995, 995)]
