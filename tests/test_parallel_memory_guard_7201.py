"""Adaptive RAM guard for global 3/6/9 worker modes on Windows."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core import run_context
from app.core.memory_guard import (
    GIB, MIB, allow_next_submission, available_physical_ram_bytes,
    safe_worker_limit,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


def _runner(tmp_path, workers=9):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "guard", "name": "RAM", "steps": [], "options": {"parallel_workers": workers}}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario)


@pytest.mark.parametrize("free,requested,expected", [
    (None, 9, 9), (7 * GIB, 9, 9), (6 * GIB, 9, 8),
    (4 * GIB, 9, 4), (4 * GIB, 3, 3),
    (2 * GIB, 9, 1), (1 * GIB, 9, 1),
    (2 * GIB + 512 * MIB, 9, 1),
])
def test_maximum_concurrency_respects_free_memory_budget(free, requested, expected):
    assert safe_worker_limit(requested, free) == expected


def test_queue_refill_pauses_under_memory_pressure_but_does_not_deadlock():
    assert allow_next_submission(None, 8)
    assert allow_next_submission(2 * GIB, 0)
    assert not allow_next_submission(2 * GIB, 1)
    assert not allow_next_submission(2 * GIB + 100 * MIB, 5)
    assert allow_next_submission(3 * GIB, 5)


def test_non_windows_memory_query_does_not_invent_a_value(monkeypatch):
    from app.core import memory_guard

    monkeypatch.setattr(memory_guard.sys, "platform", "linux")
    assert available_physical_ram_bytes() is None


@pytest.mark.parametrize("processes", [False, True])
def test_both_executor_kinds_apply_limit_and_log_actual_pool(tmp_path, monkeypatch, processes):
    actual_workers: list[int] = []

    class TrackingExecutor(ThreadPoolExecutor):
        def __init__(self, max_workers, **kwargs):
            actual_workers.append(max_workers)
            super().__init__(max_workers=max_workers)

    monkeypatch.setattr(run_context, "available_physical_ram_bytes", lambda: 4 * GIB)
    monkeypatch.setattr(
        run_context, "ProcessPoolExecutor" if processes else "ThreadPoolExecutor", TrackingExecutor,
    )
    runner = _runner(tmp_path)
    try:
        mapper = runner._parallel_process_map if processes else runner._parallel_map
        assert list(mapper(lambda x: x + 1, range(10))) == list(range(1, 11))
        assert actual_workers == [3, 3]
        assert any("Dynamische Worker: 3/9" in log for log in runner.log_messages)
        assert any("Dynamische Worker: 6/9" in log for log in runner.log_messages)
    finally:
        runner.close()


def test_ram_pressure_reduces_queue_refill_without_stalling(tmp_path, monkeypatch):
    events = []
    checks = [7 * GIB] * 3 + [2 * GIB] * 8 + [7 * GIB] * 100

    def available():
        return checks.pop(0) if checks else 7 * GIB

    from concurrent.futures import Future as BaseFuture

    class Future(BaseFuture):
        def __init__(self, action, item):
            super().__init__()
            self.item = item
            self.set_result(action(item))

        def result(self, timeout=None):
            events.append(("completed", self.item))
            return super().result(timeout=timeout)

    class TrackingExecutor:
        def __init__(self, max_workers, **kwargs):
            assert max_workers == 3
            events.append(("pool", max_workers))

        def shutdown(self, **kwargs):
            events.append(("shutdown", None))

        def submit(self, action, item):
            events.append(("scheduled", item))
            return Future(action, item)

    monkeypatch.setattr(run_context, "available_physical_ram_bytes", available)
    monkeypatch.setattr(run_context, "ThreadPoolExecutor", TrackingExecutor)
    runner = _runner(tmp_path)
    try:
        assert list(runner._parallel_map(lambda x: x + 1, range(12))) == list(range(1, 13))
        scheduled = [item for kind, item in events if kind == "scheduled"]
        assert scheduled == list(range(12))
        assert ("scheduled", 0) in events
        assert ("completed", 0) in events
        assert any("Dynamische Worker:" in entry for entry in runner.log_messages)
    finally:
        runner.close()
