"""Read-only inspection of dark frames, corners and strips along PDF page edges."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from math import floor, isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .core.execution import ScenarioCancelled

if TYPE_CHECKING:
    import numpy as np
    import pymupdf

    from .pdf_edge_strips import PdfEdgeStrip


_PIXELS_PER_MM = 12
_RENDER_SCALE = _PIXELS_PER_MM * 25.4 / 72
_BAND_LENGTH = 6 * _PIXELS_PER_MM
_BAND_THICKNESS = 2 * _PIXELS_PER_MM
_CORNER_SIZE = 8 * _PIXELS_PER_MM
_SHIFTS = tuple(round(mm * _PIXELS_PER_MM) for mm in (0, 0.25, 0.5, 0.75, 1, 1.5, 2))
_DARK_THRESHOLD = 80
_MIN_DARK_PIXELS = (95 * _BAND_LENGTH * _BAND_THICKNESS + 99) // 100


def _positive_page(value: Any) -> int:
    message = "Die Seitenzahlen für die Rahmenprüfung müssen positive ganze Zahlen sein"
    try:
        page = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(message) from exc
    if page < 1 or isinstance(value, bool) or (not isinstance(value, str) and page != value):
        raise ValueError(message)
    return page


def pdf_frame_page_range(settings: Mapping[str, Any] | None, page_count: int) -> range:
    """Return selected zero-based indices for an inclusive one-based selection."""
    options = settings or {}
    scope = str(options.get("pdf_frame_scan_scope", "range")).strip().lower()
    if scope == "first":
        return range(min(1, page_count))
    if scope == "all":
        return range(page_count)
    if scope != "range":
        raise ValueError("Ungültiger Seitenbereich für die Rahmenprüfung")

    start = _positive_page(options.get("pdf_frame_page_start", 1))
    end = _positive_page(options.get("pdf_frame_page_end", 5))
    if start > end:
        raise ValueError("Bei der Rahmenprüfung muss die letzte Seite größer oder gleich der ersten Seite sein")
    return range(start - 1, min(end, page_count))


def _corner_has_dark_bands(dark: np.ndarray) -> bool:
    height, width = dark.shape
    # A joint detection requires at least one full band of dark pixels anywhere in the crop.
    if dark.sum() < _MIN_DARK_PIXELS:
        return False
    for y in _SHIFTS:
        if y + _BAND_LENGTH > height:
            break
        for x in _SHIFTS:
            if x + _BAND_LENGTH > width:
                break
            horizontal = dark[y:y + _BAND_THICKNESS, x:x + _BAND_LENGTH]
            vertical = dark[y:y + _BAND_LENGTH, x:x + _BAND_THICKNESS]
            if horizontal.sum() >= _MIN_DARK_PIXELS and vertical.sum() >= _MIN_DARK_PIXELS:
                return True
    return False


def _corner_pixels(display: pymupdf.DisplayList, clip: pymupdf.Rect, width: int, height: int) -> np.ndarray:
    import numpy as np
    import pymupdf

    # Align to the corner's own pixel grid, including right and bottom corners on
    # pages whose width and height are not whole numbers of raster pixels.
    scale = _RENDER_SCALE
    matrix = pymupdf.Matrix(scale, 0, 0, scale, -clip.x0 * scale, -clip.y0 * scale)
    pixmap = display.get_pixmap(matrix=matrix, colorspace=pymupdf.csGRAY, alpha=False, clip=clip)
    x, y = -pixmap.x, -pixmap.y
    if x < 0 or y < 0 or x + width > pixmap.width or y + height > pixmap.height:
        raise ValueError("Die Seitenecke konnte nicht vollständig gerastert werden")
    pixels = np.frombuffer(pixmap.samples_mv, dtype=np.uint8).reshape(pixmap.height, pixmap.stride)
    return pixels[y:y + height, x:x + width] <= _DARK_THRESHOLD


def _page_has_black_frame(page: pymupdf.Page, check_cancelled: Callable[[], None]) -> bool:
    import pymupdf

    rect = page.rect
    if any(not isfinite(side) or side <= 0 for side in (rect.width, rect.height)):
        raise ValueError("Sichtbare Seitengröße ungültig")
    width = min(_CORNER_SIZE, floor(rect.width * _RENDER_SCALE + 1e-4))
    height = min(_CORNER_SIZE, floor(rect.height * _RENDER_SCALE + 1e-4))
    if min(width, height) < _BAND_LENGTH:
        return False

    clip_width, clip_height = width / _RENDER_SCALE, height / _RENDER_SCALE
    display = page.get_displaylist(annots=True)
    for right, bottom in ((False, False), (True, False), (False, True), (True, True)):
        check_cancelled()
        x = rect.x1 - clip_width if right else rect.x0
        y = rect.y1 - clip_height if bottom else rect.y0
        clip = pymupdf.Rect(x, y, x + clip_width, y + clip_height)
        dark = _corner_pixels(display, clip, width, height)
        # A corner always starts at the top left of the local test arrays.
        if right:
            dark = dark[:, ::-1]
        if bottom:
            dark = dark[::-1, :]
        if not _corner_has_dark_bands(dark):
            return False
    return True


def read_pdf_frame_check(
    local_pdf: Path, settings: Mapping[str, Any], check_cancelled: Callable[[], None],
    *, details: list[tuple[int, PdfEdgeStrip]] | None = None,
) -> tuple[int, int, int, list[str]]:
    """Return page counts and errors, with edge measurements when requested."""
    import pymupdf

    if details is not None:
        from .pdf_edge_strips import detect_page_edge_strips

    check_cancelled()
    with pymupdf.open(local_pdf) as document:
        if not document.is_pdf:
            raise ValueError("Keine PDF-Datei")
        if document.needs_pass and not document.authenticate(""):
            raise ValueError("PDF ist kennwortgeschützt")
        total = document.page_count
        pages = pdf_frame_page_range(settings, total)
        if not pages:
            return total, 0, 0, ["Der gewählte Seitenbereich enthält keine Seiten"]

        matches = checked = 0
        errors: list[str] = []
        for index in pages:
            check_cancelled()
            try:
                page = document.load_page(index)
                if details is None:
                    found = _page_has_black_frame(page, check_cancelled)
                else:
                    strips = detect_page_edge_strips(page, check_cancelled)
                    found = any(strip.kind in {"closed_frame", "interrupted_frame"} for strip in strips)
                    details.extend((index + 1, strip) for strip in strips)
            except ScenarioCancelled:
                raise
            except (OSError, RuntimeError, ValueError, MemoryError) as exc:
                detail = str(exc) or "Nicht genügend Arbeitsspeicher"
                errors.append(f"Seite {index + 1} konnte nicht auf schwarze Ränder geprüft werden ({detail})")
            else:
                checked += 1
                matches += int(found)
        check_cancelled()
        return total, matches, checked, errors
