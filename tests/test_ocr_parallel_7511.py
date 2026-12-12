"""Worker limits and ordered results for parallel OCR scenarios."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import Barrier, Event, Lock
from zipfile import ZipFile

import pymupdf
import pytest

from app.core import run_context
from app.core.execution import ScenarioCancelled
from app.models import new_step
from app.ocr_backends import OcrImage, OcrPage, TextLine
from app.ocr_text_search import ANZAHL_TREFFER, SEITENTEXT
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, LESESTATUS, SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD
from app.tasks import ocr_runtime


def _pdf(path: Path, markers: range | tuple[int, ...]) -> None:
    with pymupdf.open() as document:
        for marker in markers:
            # At 300 DPI, 72 points gives 300 pixels and 12 points gives 50.
            # Distinct page widths let the fake identify each actual raster.
            document.new_page(width=72 + 12 * marker, height=72)
        document.save(path)


def _raster_marker(image: OcrImage) -> int:
    with image.path.open("rb") as raster:
        header = raster.read(24)
    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    width = int.from_bytes(header[16:20], "big")
    return round((width * 72 / image.dpi - 72) / 12)


def _ocr_page(marker: int) -> OcrPage:
    return OcrPage((TextLine(f"Rechnung {marker:02}", (20, 20, 75, 40)),), "Windows OCR", "de-DE")


@pytest.fixture(autouse=True)
def unconstrained_ocr_workers(monkeypatch):
    monkeypatch.setattr(run_context, "available_physical_ram_bytes", lambda: None)
    monkeypatch.setattr(run_context.CpuLoadMonitor, "sample", lambda _self: None)
    # The barriers below measure per-request concurrency on small fixtures.
    monkeypatch.setattr(ocr_runtime, "_PARALLEL_OCR_BATCH_SIZE", 1)


@pytest.fixture
def parallel_ocr(monkeypatch):
    def install(workers: int, first_marker: int, *, release_after_progress: bool = False) -> tuple[list[int], Event]:
        gate = Barrier(workers, timeout=10)
        release_first_page = Event()
        completion_order: list[int] = []
        in_flight: set[Path] = set()
        lock = Lock()

        class Engine:
            max_side = 6000

            def __init__(self, **_settings):
                pass

            def recognize(self, images):
                if not images:
                    return []
                (image,) = images
                marker = _raster_marker(image)
                with lock:
                    assert image.path not in in_flight
                    in_flight.add(image.path)
                    assert len(in_flight) <= workers
                if first_marker <= marker < first_marker + workers:
                    gate.wait()
                if marker == first_marker:
                    assert release_first_page.wait(10)
                assert _raster_marker(image) == marker
                with lock:
                    in_flight.remove(image.path)
                    completion_order.append(marker)
                    if marker != first_marker and not release_after_progress:
                        release_first_page.set()
                return [_ocr_page(marker)]

        monkeypatch.setattr(ocr_runtime, "LocalOcr", Engine)
        return completion_order, release_first_page

    return install


@contextmanager
def _ocr_run(tmp_path: Path, source_directory: Path, workers: int, *, cancel_check=None, on_progress=None, **settings):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    progress = []

    def record_progress(_index, current, total, label):
        progress.append((current, total, label))
        if on_progress is not None:
            on_progress(current, total)

    runner = ScenarioRunner(
        ScenarioRepository(paths), paths, {"id": "ocr_parallel", "steps": [], "options": {"parallel_workers": workers}},
        task_progress=record_progress, cancel_check=cancel_check,
    )
    step = new_step("ocr_text_search", {
        "source_directory": str(source_directory), "ocr_text_mode": "always",
        "ocr_search_terms": "Rechnung", "ocr_include_page_text": True, **settings,
    })
    step["output"] = "parallel_ocr"
    try:
        outcome = runner._execute_step(step)
        yield outcome.value.iloc[:], outcome.extras["parallel_ocr__Seitentext"].iloc[:], progress
    finally:
        runner.close()


@pytest.mark.parametrize("workers", [3, 6, 9])
def test_single_pdf_uses_selected_worker_limit_and_preserves_page_order(tmp_path, parallel_ocr, workers):
    sources = tmp_path / "sources"
    sources.mkdir()
    _pdf(sources / "document.pdf", range(12))
    completed, release_first_page = parallel_ocr(workers, first_marker=1, release_after_progress=True)

    def release_on_progress(current, total):
        if current > 0 and total == 10:
            release_first_page.set()

    with _ocr_run(tmp_path, sources, workers, scan_scope="range", page_start=2, page_end=11,
                  on_progress=release_on_progress) as (rows, texts, progress):
        assert sorted(completed) == list(range(1, 11))
        assert completed[0] != 1
        assert rows[SEITE].tolist() == list(range(2, 12))
        assert rows[SEITENANZAHL].tolist() == [12] * 10
        assert rows[ANZAHL_TREFFER].tolist() == [1] * 10
        assert texts[SEITENTEXT].tolist() == [f"Rechnung {marker:02}" for marker in range(1, 11)]

        page_counts = [current for current, total, _ in progress if total == 10]
        assert page_counts[0] == 0
        assert page_counts[-1] == 10
        assert page_counts == sorted(page_counts)
        assert progress[-1] == (1, 1, "Textsuche abgeschlossen")


@pytest.mark.parametrize("zip_input", [False, True], ids=["known_total", "unknown_zip_total"])
def test_parallel_ocr_progress_counts_whole_finished_documents_in_completion_order(tmp_path, monkeypatch, zip_input):
    sources = tmp_path / "sources"
    sources.mkdir()
    _pdf(sources / "01-waits.pdf", (1,))
    _pdf(sources / "02-two-pages.pdf", (2, 3))
    third = (tmp_path if zip_input else sources) / "03-first-complete.pdf"
    _pdf(third, (4,))
    if zip_input:
        with ZipFile(sources / "03-bundle.zip", "w") as archive:
            archive.write(third, third.name)

    gate = Barrier(3, timeout=10)
    release_first = Event()
    release_second = Event()
    lock = Lock()
    completed = set()

    class Engine:
        max_side = 6000

        def __init__(self, **_settings):
            pass

        def recognize(self, images):
            if not images:
                return []
            (image,) = images
            marker = _raster_marker(image)
            if marker <= 3:
                gate.wait()
            if marker == 1:
                assert release_first.wait(10)
            if marker == 3:
                assert release_second.wait(10)
            with lock:
                completed.add(marker)
            return [_ocr_page(marker)]

    monkeypatch.setattr(ocr_runtime, "LocalOcr", Engine)
    expected_total = 0 if zip_input else 3
    progress_at_completion = []

    def on_progress(current, total):
        if total != expected_total:
            return
        if current == 1 and not release_first.is_set():
            with lock:
                progress_at_completion.append(completed.copy())
            release_first.set()
        elif current == 2 and not release_second.is_set():
            with lock:
                progress_at_completion.append(completed.copy())
            release_second.set()

    with _ocr_run(tmp_path, sources, 3, on_progress=on_progress) as (rows, texts, progress):
        # The middle document's first page frees a worker for the last document.
        # Only whole documents report progress, which can then unblock the first file.
        assert progress_at_completion == [{2, 4}, {1, 2, 4}]
        counted = [current for current, total, _ in progress[:-2] if total == expected_total]
        assert counted == sorted(counted)
        assert set(counted) == {0, 1, 2, 3}
        assert progress[-1] == (3, 3, "Textsuche abgeschlossen")
        assert rows[DATEINAME].tolist() == ["01-waits.pdf", "02-two-pages.pdf", "02-two-pages.pdf",
                                           "03-first-complete.pdf"]
        assert texts[SEITENTEXT].tolist() == [f"Rechnung {marker:02}" for marker in range(1, 5)]


def test_ocr_overlaps_a_direct_pdf_and_zip_members_but_keeps_document_order(tmp_path, parallel_ocr):
    sources = tmp_path / "sources"
    sources.mkdir()
    _pdf(sources / "01-direkt.pdf", (1,))
    archive = sources / "02-archiv.zip"
    with ZipFile(archive, "w") as container:
        for member, marker in (("z-beleg.pdf", 2), ("a-beleg.pdf", 3)):
            file = tmp_path / member
            _pdf(file, (marker,))
            container.write(file, f"innen/{member}")
    (sources / "03-defekt.pdf").write_bytes(b"invalid PDF")
    completed, _ = parallel_ocr(3, first_marker=1)
    with _ocr_run(tmp_path, sources, 3) as (rows, texts, progress):
        assert sorted(completed) == [1, 2, 3]
        assert completed[0] != 1
        assert rows[DATEINAME].tolist() == ["01-direkt.pdf", "z-beleg.pdf", "a-beleg.pdf", "03-defekt.pdf"]
        assert all(str(archive) in value for value in rows[VOLLSTAENDIGER_PFAD].iloc[1:3])
        assert rows[SEITE].iloc[:3].tolist() == [1, 1, 1]
        assert rows[LESESTATUS].tolist() == ["Treffer", "Treffer", "Treffer", "Fehler"]
        assert texts[SEITENTEXT].tolist() == ["Rechnung 01", "Rechnung 02", "Rechnung 03", ""]
        assert all(total == 0 for _, total, _ in progress[:-1])
        assert progress[-1] == (4, 4, "Textsuche abgeschlossen")


def test_cancelling_parallel_ocr_joins_workers_before_removing_their_rasters(tmp_path, monkeypatch):
    sources = tmp_path / "sources"
    sources.mkdir()
    _pdf(sources / "document.pdf", range(3))
    cancelled = Event()
    gate = Barrier(3, action=cancelled.set, timeout=10)
    stopped: set[Path] = set()
    lock = Lock()

    class Engine:
        max_side = 6000

        def __init__(self, *, check, **_settings):
            self.check = check

        def recognize(self, images):
            if not images:
                return []
            (image,) = images
            gate.wait()
            try:
                self.check()
            finally:
                assert image.path.is_file()
                with lock:
                    stopped.add(image.path)

    monkeypatch.setattr(ocr_runtime, "LocalOcr", Engine)
    with pytest.raises(ScenarioCancelled):
        with _ocr_run(tmp_path, sources, 3, cancel_check=cancelled.is_set):
            pytest.fail("The OCR step completed despite cancellation")

    assert len(stopped) == 3
    assert all(not path.exists() for path in stopped)
