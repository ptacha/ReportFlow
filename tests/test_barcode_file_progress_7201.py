"""Per-document transparency during long barcode scans and startup ETA guard."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import zipfile

import pytest
from pypdf import PdfWriter

from app.barcode_pdf import BarcodePageResult, BarcodeScanResult
from app.barcode_progress import barcode_eta_sample_size, barcode_source_label
from app.paths import AppPaths
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository
from app.zip_pdf_source import pdf_source


@pytest.fixture
def barcode_runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    events: list[str] = []
    counters: list[tuple[int, int, str]] = []
    scenario = {"id": "barcode_logging_7201", "name": "Barcode-Status", "steps": [], "options": {}}
    runner = ScenarioRunner(
        ScenarioRepository(paths), paths, scenario,
        progress=events.append,
        task_progress=lambda _step, current, total, label: counters.append((current, total, label)),
        run_id="barcode_logging_7201",
    )
    try:
        yield runner, events, counters
    finally:
        runner.close()


def _step(directory: str):
    return {
        "type": "pdf_barcode_scan", "name": "Erkennung von Barcodes", "output": "barcodes",
        "inputs": {},
        "settings": {**STEP_TEMPLATES["pdf_barcode_scan"], "source_directory": directory},
    }


def test_every_file_is_announced_before_decoding_and_completed_afterwards(barcode_runner, tmp_path):
    runner, events, counters = barcode_runner
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        (tmp_path / name).write_bytes(b"test")
    observed: list[str] = []

    def fake_scan(filename, _settings):
        name = Path(filename).name
        observed.append(name)
        number = {"a.pdf": 1, "b.pdf": 2, "c.pdf": 3}[name]
        start = f"PDF-Barcodeanalyse: Datei {number}/3 wird geprüft | {tmp_path / name}"
        assert any(start in event for event in events)
        assert not any(f"Datei {number}/3 abgeschlossen" in event for event in events)
        if name == "b.pdf":
            raise ValueError("Simulierter Lesefehler")
        return BarcodeScanResult(1, [BarcodePageResult(1, [])])

    with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
        result = runner._pdf_barcode_scan(_step(str(tmp_path)))
    assert sorted(observed) == ["a.pdf", "b.pdf", "c.pdf"]
    assert result.row_count == 3
    for number in range(1, 4):
        start = f"PDF-Barcodeanalyse: Datei {number}/3 wird geprüft | {tmp_path / ['a.pdf', 'b.pdf', 'c.pdf'][number - 1]}"
        done = f"PDF-Barcodeanalyse: Datei {number}/3 abgeschlossen"
        assert sum(start in entry for entry in events) == 1
        assert sum(done in entry for entry in events) == 1
        assert next(i for i, line in enumerate(events) if start in line) < next(
            i for i, line in enumerate(events) if done in line
        )
    assert any("Datei 2/3 abgeschlossen | Fehler | b.pdf" in entry for entry in events)
    assert counters[0] == (0, 3, "PDF-Barcodes: 0/3")
    assert counters[1] == (0, 3, "PDF 1/3: a.pdf")
    assert counters[-1] == (3, 3, "PDF-Barcodes geprüft: 3/3")
    assert [total for current, total, _ in counters] == [3] * len(counters)
    progress = [current for current, _, _ in counters]
    assert progress == sorted(progress)
    assert progress[0] == 0 and progress[-1] == 3


def test_zip_member_log_has_full_archive_and_internal_member(barcode_runner, tmp_path):
    runner, events, _counters = barcode_runner
    archive = tmp_path / "Paket.zip"
    doc = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(doc)
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Unterordner/Beleg.pdf", doc.getvalue())
    source = pdf_source("", archive=str(archive), member="Unterordner/Beleg.pdf")
    assert barcode_source_label(source) == f"{archive} -> Unterordner/Beleg.pdf"
    runner._pdf_sources = lambda _step: [source]

    def fake_scan(path, _settings):
        assert Path(path).read_bytes() == doc.getvalue()
        assert any(
            f"PDF-Barcodeanalyse: Datei 1/1 wird geprüft | {archive} -> Unterordner/Beleg.pdf" in line
            for line in events
        )
        return BarcodeScanResult(1, [BarcodePageResult(1, [])])

    with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
        result = runner._pdf_barcode_scan(_step(str(tmp_path)))
    assert result.row_count == 1
    assert any("Datei 1/1 abgeschlossen | Erfolgreich | Beleg.pdf" in line for line in events)


def test_barcode_eta_waits_for_multiple_finished_documents_not_first_outlier():
    assert barcode_eta_sample_size(0) == 0
    assert barcode_eta_sample_size(1) == 1
    assert barcode_eta_sample_size(4) == 4
    assert barcode_eta_sample_size(5) == 5
    assert barcode_eta_sample_size(993) == 10
    assert barcode_eta_sample_size(10000) == 20
    source = Path(__file__).resolve().parents[1] / "app/ui/main_window.py"
    code = source.read_text(encoding="utf-8")
    assert 'current < barcode_eta_sample_size(total)' in code
    assert 'step_type == "pdf_barcode_scan"' in code


def test_progress_logging_does_not_change_preview_file_count(barcode_runner, tmp_path):
    runner, events, _ = barcode_runner
    for number in range(5):
        (tmp_path / f"{number}.pdf").write_bytes(b"test")
    runner.preview_mode = True
    runner.preview_file_limit = 2

    def fake_scan(_file, _settings):
        return BarcodeScanResult(1, [BarcodePageResult(1, [])])

    with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
        result = runner._pdf_barcode_scan(_step(str(tmp_path)))
    assert result.row_count == 2
    assert sum("PDF-Barcodeanalyse: Datei " in line and " abgeschlossen " not in line for line in events) == 2


def test_parallel_barcode_queue_is_named_as_scheduled_not_claimed_active(barcode_runner, tmp_path):
    runner, events, counters = barcode_runner
    runner.parallel_workers = 2
    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(b"test")
    dispatched = []

    def fake_mapper(worker, payloads, *, completed_first=False):
        for index, payload in enumerate(payloads, start=1):
            dispatched.append(payload[0])
            result = worker(payload)
            yield (index, result) if completed_first else result

    def fake_scan(filename, _settings):
        assert any(
            f"{Path(filename).name}" in line and "eingeplant" in line
            for line in events
        )
        return BarcodeScanResult(1, [BarcodePageResult(1, [])])

    with (
        patch("app.tasks.pdf_runtime._pdf_processes_worthwhile", return_value=True),
        patch.object(runner, "_parallel_process_map", side_effect=fake_mapper),
        patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan),
    ):
        result = runner._pdf_barcode_scan(_step(str(tmp_path)))
    assert result.row_count == 2
    assert len(dispatched) == 2
    assert sum("eingeplant" in line for line in events) == 2
    assert sum("abgeschlossen" in line for line in events) == 2
    assert counters[0] == (0, 2, "PDF-Barcodes: 0/2")
    assert counters[-1] == (2, 2, "PDF-Barcodes geprüft: 2/2")
