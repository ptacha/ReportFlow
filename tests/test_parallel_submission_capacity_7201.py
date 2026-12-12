"""The prefetch window must never exceed the selected x3/x6/x9 capacity."""
from __future__ import annotations

from pathlib import Path
from concurrent.futures import Future

import pytest

from app.core import run_context
from app.paths import AppPaths
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository


@pytest.fixture(autouse=True)
def _unconstrained_test_memory(monkeypatch):
    from app.core import run_context
    monkeypatch.setattr(run_context, "available_physical_ram_bytes", lambda: None)
from app.zip_pdf_source import pdf_source


class _DeferredFuture(Future):
    def __init__(self, pool, function, item):
        super().__init__()
        self.pool = pool
        self.item = item
        self.collected = False
        try:
            self.set_result(function(item))
        except Exception as exc:
            self.set_exception(exc)

    def result(self, timeout=None):
        assert not self.collected, "The same result must not be collected twice"
        self.collected = True
        self.pool.queued -= 1
        self.pool.events.append(("collected", self.item))
        return super().result(timeout=timeout)


class _TrackingExecutor:
    """Simulate a deferred worker without Windows multiprocessing overhead."""

    def __init__(self, max_workers, **kwargs):
        self.max_workers = max_workers
        self.events = []
        self.queued = 0
        self.maximum_queued = 0

    def submit(self, function, item):
        self.queued += 1
        self.maximum_queued = max(self.maximum_queued, self.queued)
        self.events.append(("scheduled", item))
        return _DeferredFuture(self, function, item)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.shutdown()

    def shutdown(self, **_kwargs):
        assert self.queued == 0


def _runner(tmp_path, count):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "queue_capacity", "name": "Queue", "steps": [], "options": {"parallel_workers": count}}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario)


@pytest.mark.parametrize("processes", [False, True])
@pytest.mark.parametrize("workers", [3, 6, 9])
def test_only_one_job_per_selected_worker_is_scheduled(tmp_path, monkeypatch, workers, processes):
    pools = []

    def executor_factory(max_workers, **kwargs):
        pool = _TrackingExecutor(max_workers, **kwargs)
        pools.append(pool)
        return pool

    monkeypatch.setattr(
        run_context, "ProcessPoolExecutor" if processes else "ThreadPoolExecutor", executor_factory
    )
    runner = _runner(tmp_path, workers)
    try:
        mapper = runner._parallel_process_map if processes else runner._parallel_map
        assert list(mapper(lambda value: value + 1, range(12))) == list(range(1, 13))
    finally:
        runner.close()

    assert len(pools) == workers // 3
    assert all(pool.max_workers == 3 for pool in pools)
    assert sum(pool.maximum_queued for pool in pools) == workers
    assert all(pool.queued == 0 for pool in pools)
    assert sum(1 for pool in pools for event in pool.events if event[0] == "scheduled") == 12
    assert sum(1 for pool in pools for event in pool.events if event[0] == "collected") == 12


@pytest.mark.parametrize("workers", [3, 6, 9])
def test_pdf_barcode_log_never_has_more_queued_documents_than_workers(
    tmp_path, monkeypatch, workers
):
    from app.tasks import pdf_runtime
    events = []
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "barcode_queue", "name": "Barcode", "steps": [], "options": {"parallel_workers": workers}}
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, progress=events.append)
    sources = [pdf_source(str(tmp_path / f"{number:02}.pdf")) for number in range(1, 13)]
    runner._pdf_sources = lambda _step: sources
    pools = []

    def executor_factory(max_workers, **kwargs):
        pool = _TrackingExecutor(max_workers, **kwargs)
        pools.append(pool)
        return pool

    monkeypatch.setattr(run_context, "ProcessPoolExecutor", executor_factory)
    monkeypatch.setattr(pdf_runtime, "_pdf_processes_worthwhile", lambda *a, **kw: True)
    monkeypatch.setattr(pdf_runtime, "_pdf_barcode_worker", lambda payload: ([{
        "Dateiname": Path(payload[0]).name,
        "Vollständiger Pfad": payload[0],
        "Seitenanzahl": 1,
        "Seite": None,
        "Barcode vorhanden": False,
        "Anzahl Barcodes": 0,
        "Barcode-Nr.": None,
        "Lesestatus": "OK",
    }], True, False, ""))
    step = {
        "type": "pdf_barcode_scan", "output": "barcodes", "settings": {
            **STEP_TEMPLATES["pdf_barcode_scan"], "barcode_code39": True,
        },
    }
    try:
        result = runner._pdf_barcode_scan(step)
        assert result.row_count == 12
        scheduled = 0
        completed = 0
        maximum_outstanding = 0
        for line in events:
            if "PDF-Barcodeanalyse: Datei " in line and " eingeplant | " in line:
                scheduled += 1
            elif "PDF-Barcodeanalyse: Datei " in line and " abgeschlossen | " in line:
                completed += 1
            maximum_outstanding = max(maximum_outstanding, scheduled - completed)
            assert scheduled - completed <= workers
        assert scheduled == completed == 12
        assert maximum_outstanding == workers
    finally:
        runner.close()
