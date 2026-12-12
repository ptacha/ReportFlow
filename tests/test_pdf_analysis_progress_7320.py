"""PDF progress follows completed work without changing stored input order."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
import time
import zipfile

import pytest
from pypdf import PdfWriter

from app.core import run_context
from app.core.execution import ScenarioCancelled, StepOutcome
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, LESESTATUS, PDF_TITEL, SEITENANZAHL, service_column_name
from app.tasks import pdf_runtime
from app.zip_pdf_source import pdf_source


class _ThreadProcessPool(ThreadPoolExecutor):
    def __init__(self, max_workers, mp_context=None):
        super().__init__(max_workers=max_workers)


def _pdf(pages=1, title="Äкт 0005.0", attachment=None):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    writer.add_metadata({"/Title": title})
    if attachment is not None:
        writer.add_attachment(*attachment)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _runner(tmp_path, workers=1):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    logs, counters = [], []
    runner = ScenarioRunner(ScenarioRepository(paths), paths,
        {"id": "pdf_progress", "name": "PDF progress", "steps": [], "options": {}},
        progress=logs.append,
        task_progress=lambda _step, current, total, label: counters.append((current, total, label)))
    runner.parallel_workers = workers
    runner.chunk_size = 2
    return runner, logs, counters


def _step(depth=1):
    return {"type": "pdf_page_count", "output": "analysed", "settings": {
        "pdf_analysis_depth": depth, "qpdf_mode": "manual", "qpdf_path": "",
        "poppler_mode": "manual", "poppler_path": ""}}


@pytest.mark.parametrize("workers", [3, 6, 9])
def test_completed_pdf_progress_is_visible_behind_slow_first_and_keeps_attachments_order(tmp_path, monkeypatch, workers):
    monkeypatch.setattr(run_context, "ProcessPoolExecutor", _ThreadProcessPool)
    monkeypatch.setattr(run_context, "available_physical_ram_bytes", lambda: None)
    monkeypatch.setattr(run_context.CpuLoadMonitor, "sample", lambda _self: 0.0)
    monkeypatch.setattr(pdf_runtime, "_pdf_processes_worthwhile", lambda *args, **kwargs: True)
    sources = []
    for number in range(1, 8):
        path = tmp_path / f"{number:02}.pdf"
        path.write_bytes(_pdf(number % 3 + 1, f"Titel {number:02}",
                             (f"Anlage {number:02}.xml", f"<n>{number:02}</n>".encode())))
        sources.append(pdf_source(str(path)))
    runner, logs, counters = _runner(tmp_path, workers)
    runner._pdf_sources = lambda _step: sources
    first_started, release_first, seventh_done = Event(), Event(), Event()
    original = pdf_runtime._pdf_analysis_worker

    def delayed(payload):
        if Path(payload[0]).stem == "01":
            first_started.set()
            assert release_first.wait(12), "controlled first PDF was not released"
        result = original(payload)
        if Path(payload[0]).stem == "07":
            seventh_done.set()
        return result

    monkeypatch.setattr(pdf_runtime, "_pdf_analysis_worker", delayed)
    outcomes, failures = [], []

    def analyse():
        try:
            outcomes.append(runner._pdf_page_count(_step(5)))
        except BaseException as exc:
            failures.append(exc)

    thread = Thread(target=analyse, daemon=True)
    thread.start()
    try:
        assert first_started.wait(5)
        assert seventh_done.wait(6), "later PDFs must continue while first is waiting"
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not any("07.pdf" in message and "abgeschlossen" in message for message in logs):
            time.sleep(0.01)
        assert any("07.pdf" in message and "abgeschlossen" in message for message in logs), logs
        assert not any("01.pdf" in message and "abgeschlossen" in message for message in logs)
        assert any(current >= 1 and total == 7 for current, total, _label in counters)
        assert thread.is_alive()
    finally:
        release_first.set()
        thread.join(15)
    try:
        assert not thread.is_alive() and not failures, failures
        outcome = outcomes[0]
        assert isinstance(outcome, StepOutcome)
        frame = runner._store().head(outcome.value, 10)
        assert frame[DATEINAME].tolist() == [f"{number:02}.pdf" for number in range(1, 8)]
        assert frame[SEITENANZAHL].tolist() == [number % 3 + 1 for number in range(1, 8)]
        assert frame[PDF_TITEL].tolist() == [f"Titel {number:02}" for number in range(1, 8)]
        assert str(frame[SEITENANZAHL].dtype) == "Int64"
        assert outcome.value.logical_types[SEITENANZAHL] == "integer"
        attachments = runner._store().head(outcome.extras["analysed__Anlagen"], 10)
        assert attachments[service_column_name("Anlage")].tolist() == [f"Anlage {number:02}.xml" for number in range(1, 8)]
        assert attachments[service_column_name("Hauptdokument")].tolist() == [f"{number:02}.pdf" for number in range(1, 8)]
        counted = [current for current, total, _ in counters if total == 7]
        assert counted == sorted(counted) and counted[-1] == 7
        assert counters[-1][0:2] == (0, 0), "saving is a separate unquantified phase"
    finally:
        runner.close()


@pytest.mark.parametrize("preview", [False, True])
def test_filename_is_logged_before_real_sequential_read_and_preview_does_not_admit_unused_files(tmp_path, monkeypatch, preview):
    sources = []
    for number in range(3):
        path = tmp_path / f"Datei {number}.pdf"
        path.write_bytes(_pdf(number + 1))
        sources.append(pdf_source(str(path)))
    runner, logs, counters = _runner(tmp_path)
    runner.preview_mode = preview
    runner.preview_row_limit = 1
    runner._pdf_sources = lambda _step: sources
    original = pdf_runtime._pdf_analysis_read
    actual_reads = []

    def observed(payload):
        path = Path(payload[0])
        assert any(str(path) in message for message in logs), "filename must be visible before opening"
        actual_reads.append(path.name)
        return original(payload)

    monkeypatch.setattr(pdf_runtime, "_pdf_analysis_read", observed)
    try:
        result = runner._pdf_page_count(_step())
        expected = 1 if preview else 3
        assert result.row_count == expected and len(actual_reads) == expected
        assert actual_reads == [f"Datei {number}.pdf" for number in range(expected)]
        assert all(any(name in message and "abgeschlossen" in message for message in logs) for name in actual_reads)
        if preview:
            assert not any("Datei 1.pdf" in message or "Datei 2.pdf" in message for message in logs)
        assert any(current == expected for current, total, _label in counters if total == 3)
    finally:
        runner.close()


def test_zip_progress_uses_archive_and_full_member_with_one_extraction_each(tmp_path, monkeypatch):
    archive = tmp_path / "Архив Ä.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("first/same.pdf", _pdf(1))
        handle.writestr("second/same.pdf", _pdf(2))
    sources = [pdf_source("", archive=str(archive), member=name) for name in ("first/same.pdf", "second/same.pdf")]
    runner, logs, _ = _runner(tmp_path)
    runner._pdf_sources = lambda _step: sources
    opened = []
    original_open = zipfile.ZipFile.open

    def member_open(self, name, mode="r", *args, **kwargs):
        if Path(self.filename) == archive and mode == "r":
            opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return original_open(self, name, mode, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", member_open)
    try:
        result = runner._pdf_page_count(_step())
        assert runner._store().head(result, 3)[SEITENANZAHL].tolist() == [1, 2]
        assert opened == ["first/same.pdf", "second/same.pdf"]
        for source in sources:
            assert any(str(archive) in message and source.member in message for message in logs)
        assert not any("ReportFlow_PDF_" in message for message in logs)
    finally:
        runner.close()


def test_real_failed_and_partial_pdfs_are_identified_in_progress_without_losing_rows(tmp_path):
    good, partial, bad = [tmp_path / name for name in ("good.pdf", "partial.pdf", "bad.pdf")]
    good.write_bytes(_pdf())
    partial.write_bytes(_pdf(2, attachment=("broken.pdf", b"%PDF-broken")))
    bad.write_bytes(b"not a PDF")
    runner, logs, counters = _runner(tmp_path)
    runner._pdf_sources = lambda _step: [pdf_source(str(path)) for path in (good, partial, bad)]
    try:
        outcome = runner._pdf_page_count(_step(5))
        frame = runner._store().head(outcome.value, 4)
        assert frame[DATEINAME].tolist() == ["good.pdf", "partial.pdf", "bad.pdf"]
        assert frame[LESESTATUS].tolist() == ["Erfolgreich", "Teilweise", "Fehler"]
        for name, status in zip(frame[DATEINAME], frame[LESESTATUS]):
            assert any(name in message and status in message and "abgeschlossen" in message for message in logs), logs
        assert any(current == 3 and total == 3 for current, total, _label in counters)
    finally:
        runner.close()


def test_cancellation_after_completed_pdf_stops_notifications_and_removes_partial_tables(tmp_path):
    paths = [tmp_path / f"{number}.pdf" for number in range(4)]
    for path in paths:
        path.write_bytes(_pdf())
    runner, logs, counters = _runner(tmp_path)
    runner._pdf_sources = lambda _step: [pdf_source(str(path)) for path in paths]
    cancelled = False

    def progress(_step, current, total, label):
        nonlocal cancelled
        counters.append((current, total, label))
        if current == 1 and total == len(paths):
            cancelled = True

    runner.task_progress = progress
    runner.cancel_check = lambda: cancelled
    store = runner._store()
    try:
        with pytest.raises(ScenarioCancelled):
            runner._pdf_page_count(_step(5))
        before = list(logs), list(counters)
        time.sleep(0.03)
        assert before == (logs, counters)
        assert not any("1.pdf" in message and "abgeschlossen" in message for message in logs)
        with store.connect() as database:
            assert not database.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%analysed%'").fetchall()
    finally:
        runner.close()


def test_waiting_heartbeat_is_throttled_and_never_queries_original_files(tmp_path, monkeypatch):
    from app.pdf_analysis_progress import PdfAnalysisProgress
    source = pdf_source(str(tmp_path / "server Ä.pdf"))
    now = [100.0]
    logs, counters = [], []
    progress = PdfAnalysisProgress([source], log=logs.append,
        report=lambda current, total, label: counters.append((current, total, label)), clock=lambda: now[0])
    progress.start()
    progress("submitted", 1, (source.path, {}))
    admitted_logs = len(logs)

    def forbidden(*args, **kwargs):
        raise AssertionError("display-only progress must not access source filesystem")

    for name in ("stat", "resolve", "exists", "is_file", "open"):
        monkeypatch.setattr(Path, name, forbidden)
    now[0] = 109.99
    progress("waiting", 0, None)
    assert len(logs) == admitted_logs
    now[0] = 110.0
    progress("waiting", 0, None)
    assert len(logs) == admitted_logs + 1 and source.path in logs[-1]
    assert counters[-1][0:2] == (0, 1)
    now[0] = 119.99
    progress("waiting", 0, None)
    assert len(logs) == admitted_logs + 1
    progress("completed", 1, ({LESESTATUS: "Erfolgreich", SEITENANZAHL: 2}, True, ""))
    completed_count = len(logs)
    now[0] = 150.0
    progress("waiting", 0, None)
    assert len(logs) == completed_count, "completed files must not be reported as waiting"
