"""Free PDF workers must proceed without blocking on an earlier slow PDF."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

import pytest

from app.barcode_result_order import BarcodeResultOrder
from app.core import run_context
from app.paths import AppPaths
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository
from app.system_columns import service_column_name
from app.zip_pdf_source import pdf_source


@pytest.fixture(autouse=True)
def _without_memory_cap(monkeypatch):
    monkeypatch.setattr(run_context, "available_physical_ram_bytes", lambda: None)


def _runner(tmp_path, count=3):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "pdf_completed", "name": "Test", "steps": [],
                "options": {"parallel_workers": count}}
    progress = []
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario,
                            progress=progress.append)
    return runner, progress


def _barcode_row(path):
    return {
        service_column_name("Dateiname"): Path(path).name,
        service_column_name("Vollständiger Pfad"): path,
        service_column_name("Seitenanzahl"): 1,
        service_column_name("Seite"): 1,
        service_column_name("Barcode vorhanden"): True,
        service_column_name("Anzahl Barcodes"): 1,
        service_column_name("Barcode-Nr."): 1,
        service_column_name("Barcode-Typ"): "CODE_39",
        service_column_name("Barcode-Wert"): Path(path).stem,
        service_column_name("Lesestatus"): "Erfolgreich",
        service_column_name("Fehlermeldung"): "",
    }


class _TestProcessPool(ThreadPoolExecutor):
    def __init__(self, max_workers, mp_context=None):
        super().__init__(max_workers=max_workers)


def test_completed_map_refills_worker_before_slow_first_result(tmp_path, monkeypatch):
    monkeypatch.setattr(run_context, "ProcessPoolExecutor", _TestProcessPool)
    release_first = Event()
    fourth_started = Event()
    results = []
    failures = []

    def fake_worker(number):
        if number == 1:
            if not release_first.wait(10):
                raise RuntimeError("slow test job was not released")
        if number == 4:
            fourth_started.set()
        return number * 100

    runner, _ = _runner(tmp_path, 3)

    def collect():
        try:
            results.extend(runner._parallel_process_map(fake_worker, range(1, 8), completed_first=True))
        except Exception as exc:
            failures.append(exc)

    thread = Thread(target=collect, daemon=True)
    thread.start()
    try:
        assert fourth_started.wait(timeout=5), "No new work scheduled while first PDF was busy"
        assert thread.is_alive(), "first PDF should still be running"
        assert any(index in {2, 3} for index, _ in results)
    finally:
        release_first.set()
        thread.join(timeout=12)
        runner.close()
    assert not thread.is_alive()
    assert not failures
    assert sorted(results) == [(number, number * 100) for number in range(1, 8)]
    assert [index for index, _ in results].index(1) > 0


def test_barcode_results_are_logged_as_completed_but_saved_in_input_order(tmp_path, monkeypatch):
    from app.tasks import pdf_runtime

    monkeypatch.setattr(run_context, "ProcessPoolExecutor", _TestProcessPool)
    monkeypatch.setattr(pdf_runtime, "_pdf_processes_worthwhile", lambda *args, **kw: True)
    monkeypatch.setattr(pdf_runtime, "TemporaryDirectory", lambda **kw: TemporaryDirectory(dir=tmp_path, **kw))
    sources = [pdf_source(str(tmp_path / f"{index:02}.pdf")) for index in range(1, 8)]
    release_first = Event()
    seventh_started = Event()
    failures = []
    outcomes = []
    runner, progress = _runner(tmp_path, 3)
    runner._pdf_sources = lambda _step: sources
    counters = []
    runner.task_progress = lambda _step, current, total, label: counters.append((current, total))

    def scanner(payload):
        path = payload[0]
        index = int(Path(path).stem)
        if index == 1:
            if not release_first.wait(10):
                raise RuntimeError("slow scan held forever")
        if index == 7:
            seventh_started.set()
        return [_barcode_row(path)], True, True, ""

    monkeypatch.setattr(pdf_runtime, "_pdf_barcode_worker", scanner)
    step = {"type": "pdf_barcode_scan", "output": "result", "settings": {
        **STEP_TEMPLATES["pdf_barcode_scan"], "barcode_code39": True,
    }}

    def scan():
        try:
            outcomes.append(runner._pdf_barcode_scan(step))
        except Exception as exc:
            failures.append(exc)

    thread = Thread(target=scan, daemon=True)
    thread.start()
    try:
        assert seventh_started.wait(6), "last PDF was never started before first was released"
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and not any("Datei 6/7 abgeschlossen" in log for log in progress):
            time.sleep(0.01)
        assert any("Datei 6/7 abgeschlossen" in log for log in progress), progress
        assert not any("Datei 1/7 abgeschlossen" in log for log in progress)
        assert thread.is_alive()
    finally:
        release_first.set()
        thread.join(timeout=12)
        runner.close() if failures else None
    assert not thread.is_alive(), "barcode scan failed to finish after release"
    assert not failures, failures
    result = outcomes[0]
    assert result.row_count == 7
    frame = runner._store().head(result, 8)
    assert frame[service_column_name("Dateiname")].tolist() == [f"{index:02}.pdf" for index in range(1, 8)]
    assert frame[service_column_name("Barcode-Nr.")].tolist() == [1] * 7
    completed_numbers = [int(line.split("Datei ")[1].split("/")[0])
                         for line in progress if "PDF-Barcodeanalyse: Datei " in line and "abgeschlossen" in line]
    assert completed_numbers.index(1) > completed_numbers.index(6)
    assert sorted(completed_numbers) == list(range(1, 8))
    assert counters[-1] == (7, 7)
    assert [current for current, _total in counters] == sorted(current for current, _total in counters)
    assert not list(tmp_path.glob("ReportFlow_PDF_Results_*")), "deferred file spool was not removed"
    runner.close()


def test_barcode_row_spool_replays_original_order_without_losing_unicode(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        rows = BarcodeResultOrder(Path(directory))
        assert list(rows.accept(3, [{service_column_name("Barcode-Wert"): "Ö3", service_column_name("Barcode-Nr."): None}])) == []
        assert list(rows.accept(2, [{service_column_name("Barcode-Wert"): "Ä2", service_column_name("Barcode-Nr."): 1}])) == []
        assert len(list(Path(directory).glob("*.json"))) == 2
        assert list(rows.accept(1, [{service_column_name("Barcode-Wert"): "Ü1", service_column_name("Barcode-Nr."): 1}])) == [
            [{service_column_name("Barcode-Wert"): "Ü1", service_column_name("Barcode-Nr."): 1}],
            [{service_column_name("Barcode-Wert"): "Ä2", service_column_name("Barcode-Nr."): 1}],
            [{service_column_name("Barcode-Wert"): "Ö3", service_column_name("Barcode-Nr."): None}],
        ]
        rows.assert_complete(3)
        assert not list(Path(directory).glob("*.json"))
        with pytest.raises(ValueError, match="doppelt"):
            list(rows.accept(2, []))
