"""Prepare PDF raster batches in Windows-spawned renderers."""
from __future__ import annotations

from contextlib import closing, suppress
from dataclasses import dataclass, replace
from multiprocessing import get_context
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Event
from typing import Callable, Iterator

from .core.execution import ScenarioCancelled
from .ocr_backends import LocalOcr, OcrPage, OcrRasterConfig, OcrUnavailable
from .ocr_options import ocr_page_limits_mm
from .ocr_text_search import (
    DocumentPage, PreparedOcrBatch, _PreparedPage, _ocr_page_geometry, _page_selection, prepare_document,
)


_SCAN_IMAGE_MIN_SIDE = 512


@dataclass(frozen=True)
class DeferredPdfBatch:
    path: Path
    fingerprint: tuple[int, int]
    raster_prefix: str
    numbers: tuple[int, ...]
    page_count: int
    selected: int
    warning: str
    last: bool


class PdfRendererUnavailable(RuntimeError):
    pass


def _fingerprint(path: Path) -> tuple[int, int]:
    status = path.stat()
    return status.st_size, status.st_mtime_ns


def _fixed_local_drive(path: Path) -> bool:
    if os.name != "nt" or not path.is_absolute() or path.drive.startswith("\\\\"):
        return False
    import ctypes

    try:
        return ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 3
    except (OSError, AttributeError):
        return False


def defer_pdf_batches(path: Path, settings: dict, engine: LocalOcr, batch_size: int, raster_prefix: str, *,
                      work_dir: Path, check: Callable[[], None], render_enabled: Callable[[], bool],
                      read_regular: Callable[..., Iterator[PreparedOcrBatch | DocumentPage]] = prepare_document,
                      ) -> Iterator[DeferredPdfBatch | PreparedOcrBatch | DocumentPage] | None:
    if not _fixed_local_drive(path):
        return None
    return _plan_pdf_batches(path, settings, engine, work_dir, check, batch_size, raster_prefix,
                             render_enabled, read_regular)


def _plan_pdf_batches(path, settings, engine, work_dir, check, batch_size, raster_prefix, render_enabled,
                      read_regular):
    import pymupdf

    try:
        fingerprint = _fingerprint(path)
        document = pymupdf.open(path)
    except (OSError, RuntimeError, ValueError):
        yield from read_regular(path, ".pdf", settings, engine, work_dir, check,
                                batch_size=batch_size, raster_prefix=raster_prefix)
        return
    with document:
        if document.needs_pass:
            yield DocumentPage(None, None, OcrPage(status="Fehler", message="PDF ist passwortgeschützt"))
            return
        total = document.page_count
        numbers, warning = _page_selection(total, settings)
        if not numbers:
            yield DocumentPage(None, total, OcrPage(status="Nicht geprüft", message=warning))
            return
        limits = ocr_page_limits_mm(settings)
        windows_available = None
        requires_scan_hint = settings.get("ocr_text_mode") == "auto"
        for offset in range(0, len(numbers), batch_size):
            check()
            selected = tuple(numbers[offset:offset + batch_size])
            batch = DeferredPdfBatch(path, fingerprint, raster_prefix, selected, total, len(numbers),
                                    warning, offset + batch_size >= len(numbers))
            if (render_enabled() and _has_raster_pages(document, selected, limits)
                    and (not requires_scan_hint or _has_large_image_resource(document, selected))):
                if windows_available is None:
                    windows_available = _windows_raster_config(engine) is not None
                if windows_available and render_enabled():
                    yield batch
                    continue
            yield prepare_pdf_batch(batch, settings, engine, work_dir, check, open_document=document)


def _windows_raster_config(engine: LocalOcr) -> OcrRasterConfig | None:
    try:
        config = getattr(engine, "raster_config", None)
    except OcrUnavailable:
        return None
    return config if config is not None and config.prefers_bitmap_files else None


def _has_raster_pages(document, numbers: tuple[int, ...], limits: tuple[float, float] | None) -> bool:
    if limits is None:
        return True
    try:
        for number in numbers:
            rect = document[number - 1].rect
            if not _ocr_page_geometry(rect.width, rect.height, limits)[2]:
                return True
    except (OSError, RuntimeError, ValueError):
        # The regular page reader records the original error and continues the document.
        pass
    return False


def _has_large_image_resource(document, numbers: tuple[int, ...]) -> bool:
    """Choose a renderer without decoding the images or classifying text quality."""
    try:
        return any(min(width, height) >= _SCAN_IMAGE_MIN_SIDE for number in numbers
                   for _xref, _mask, width, height, *_ in document[number - 1].get_images())
    except (OSError, RuntimeError, ValueError):
        return False


def failed_pdf_batch(batch: DeferredPdfBatch, settings: dict, result: OcrPage) -> PreparedOcrBatch:
    return PreparedOcrBatch([_PreparedPage(number, result=result) for number in batch.numbers],
                            batch.page_count, batch.selected, batch.warning,
                            bool(settings.get("ocr_check_text_orientation")), batch.last)


def prepare_pdf_batch(batch: DeferredPdfBatch, settings: dict, engine: LocalOcr | OcrRasterConfig,
                      work_dir: Path, check: Callable[[], None], *, suffix: str = "",
                      open_document=None) -> PreparedOcrBatch:
    try:
        if _fingerprint(batch.path) != batch.fingerprint:
            raise OSError("PDF-Datei wurde während des Laufs verändert")
    except OSError as exc:
        return failed_pdf_batch(batch, settings, OcrPage(status="Fehler", message=str(exc)))
    selection = {**settings, "scan_scope": "range", "page_start": batch.numbers[0], "page_end": batch.numbers[-1]}
    with closing(prepare_document(
        batch.path, ".pdf", selection, engine, work_dir, check, batch_size=len(batch.numbers),
        raster_prefix=batch.raster_prefix + suffix, open_document=open_document,
    )) as prepared:
        piece = next(prepared)
    if isinstance(piece, DocumentPage):
        return failed_pdf_batch(batch, settings, piece.result)
    if piece.page_count != batch.page_count or tuple(page.number for page in piece.pages) != batch.numbers:
        return failed_pdf_batch(batch, settings, OcrPage(status="Fehler", message="PDF-Seitenbereich wurde verändert"))
    return replace(piece, selected=batch.selected, warning=batch.warning, last=batch.last)


def _render_worker(connection, settings: dict, work_dir: Path) -> None:
    import pymupdf

    cached_key = None
    document = None
    with connection:
        try:
            while (request := connection.recv()) is not None:
                batch, backend = request
                key = (batch.path, batch.fingerprint)
                if key != cached_key:
                    if document is not None:
                        document.close()
                    try:
                        document = pymupdf.open(batch.path)
                    except (OSError, RuntimeError, ValueError):
                        document = None
                    cached_key = key if document is not None else None
                prepared = prepare_pdf_batch(batch, settings, backend, work_dir, lambda: None,
                                             suffix="-process", open_document=document)
                connection.send(prepared)
        except (EOFError, OSError):
            pass
        finally:
            if document is not None:
                document.close()


class _RenderClient:
    def __init__(self, settings: dict, work_dir: Path) -> None:
        context = get_context("spawn")
        self.connection, child = context.Pipe()
        self.process = context.Process(target=_render_worker, args=(child, settings, work_dir), daemon=True)
        try:
            self.process.start()
        except BaseException:
            self.connection.close()
            self.process.close()
            raise
        finally:
            child.close()

    def render(self, batch: DeferredPdfBatch, backend: OcrRasterConfig,
               check: Callable[[], None]) -> PreparedOcrBatch:
        self._require_live_process()
        self.connection.send((batch, backend))
        while not self.connection.poll(0.1):
            check()
            self._require_live_process()
        check()
        reply = self.connection.recv()
        if not isinstance(reply, PreparedOcrBatch):
            raise PdfRendererUnavailable("PDF-Vorbereitung lieferte kein Seitenpaket")
        return reply

    def _require_live_process(self) -> None:
        exit_code = self.process.exitcode
        if exit_code is not None:
            raise PdfRendererUnavailable(f"PDF-Vorbereitung wurde beendet (Code {exit_code})")

    def close(self, *, interrupt: bool = False) -> None:
        if not interrupt and self.process.is_alive():
            with suppress(OSError):
                self.connection.send(None)
            self.process.join(0.3)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(0.5)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()
        self.connection.close()
        self.process.close()


class PdfRenderPool:
    """Isolated readers borrowed by jobs that already hold an OCR worker slot."""

    def __init__(self, settings: dict, work_dir: Path, check: Callable[[], None], *, leases: int = 2) -> None:
        self.settings = settings
        self.work_dir = work_dir
        self.check = check
        self._disabled = Event()
        self.clients: Queue[_RenderClient | None] = Queue(leases)
        for _ in range(leases):
            self.clients.put_nowait(None)

    def __enter__(self) -> PdfRenderPool:
        return self

    def __exit__(self, *_exc) -> None:
        while not self.clients.empty():
            client = self.clients.get_nowait()
            if client is not None:
                client.close()

    @property
    def enabled(self) -> bool:
        return not self._disabled.is_set()

    def _cleanup_partial(self, batch: DeferredPdfBatch) -> None:
        for page in batch.numbers:
            for extension in (".png", ".bmp"):
                with suppress(OSError):
                    (self.work_dir / f"{batch.raster_prefix}-process-{page}{extension}").unlink(missing_ok=True)

    def _require_windows_config(self, engine: LocalOcr) -> OcrRasterConfig:
        self.check()
        if not self.enabled:
            raise PdfRendererUnavailable("Parallele PDF-Vorbereitung ist nicht verfügbar")
        backend = _windows_raster_config(engine)
        if backend is None:
            raise PdfRendererUnavailable("PDF-Vorbereitung verwendet den bisherigen OCR-Dienst")
        return backend

    def render(self, batch: DeferredPdfBatch, engine: LocalOcr) -> PreparedOcrBatch:
        while True:
            self.check()
            if not self.enabled:
                raise PdfRendererUnavailable("Parallele PDF-Vorbereitung ist nicht verfügbar")
            try:
                client = self.clients.get(timeout=0.1)
                break
            except Empty:
                continue
        try:
            backend = self._require_windows_config(engine)
            if client is None:
                client = _RenderClient(self.settings, self.work_dir)
                backend = self._require_windows_config(engine)
            return client.render(batch, backend, self.check)
        except (ScenarioCancelled, EOFError, OSError, RuntimeError) as exc:
            if not isinstance(exc, ScenarioCancelled):
                self._disabled.set()
            if client is not None:
                client.close(interrupt=True)
                client = None
            self._cleanup_partial(batch)
            if isinstance(exc, ScenarioCancelled):
                raise
            raise PdfRendererUnavailable(str(exc)) from exc
        finally:
            self.clients.put_nowait(client)
