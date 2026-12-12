"""Page geometry, text-layer metadata and optional visible-content checks."""
from __future__ import annotations

from collections.abc import Callable
from math import isclose, isfinite, sqrt
from pathlib import Path
from typing import Any

from .core.execution import ScenarioCancelled
from .pdf_analysis_levels import PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT
from .pdf_page_dimensions import pdf_page_format, pdf_page_size_cm
from .system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, SEITE, SEITENANZAHL,
    TEXTSCHICHT_VORHANDEN, VOLLSTAENDIGER_PFAD, service_column_name,
)
from .zip_pdf_source import PdfSource


PDF_PAGE_ORIENTATION = service_column_name("Seitenausrichtung")
PDF_PAGE_CONTENT = service_column_name("Seiteninhalt")
PDF_PAGE_INVENTORY_TYPES = {
    SEITENANZAHL: "integer", SEITE: "integer", TEXTSCHICHT_VORHANDEN: "boolean",
}
_BLANK_RENDER_DPI = 96
_BLANK_MIN_DPI = 60
_BLANK_MAX_SIDE = 2400
_BLANK_MAX_PIXELS = 2_400_000


def pdf_page_inventory_enabled(settings: dict | None) -> bool:
    options = settings or {}
    return bool(options.get("pdf_include_page_overview") or options.get("pdf_check_blank_pages"))


def pdf_page_inventory_output(step: dict) -> str:
    if step.get("type") != "pdf_page_count" or not pdf_page_inventory_enabled(step.get("settings")):
        return ""
    output = str(step.get("output") or "").strip()
    return f"{output}__Seiten" if output else ""


def pdf_page_inventory_columns(settings: dict | None) -> list[str]:
    columns = [
        DATEINAME, VOLLSTAENDIGER_PFAD, SEITENANZAHL, SEITE, PDF_PAGE_CM_SIZE,
        PDF_PAGE_FORMAT, PDF_PAGE_ORIENTATION, TEXTSCHICHT_VORHANDEN,
    ]
    if (settings or {}).get("pdf_check_blank_pages"):
        columns.append(PDF_PAGE_CONTENT)
    return [*columns, LESESTATUS, FEHLERMELDUNG]


def pdf_page_inventory_frame(rows: list[dict[str, Any]], columns: list[str]) -> Any:
    import pandas as pd

    frame = pd.DataFrame(rows, columns=columns)
    for column, kind in PDF_PAGE_INVENTORY_TYPES.items():
        frame[column] = frame[column].astype("Int64" if kind == "integer" else "boolean")
    return frame


def _visible_page_size(page: Any) -> tuple[float, float]:
    size = (page.rect.width, page.rect.height)
    if any(not isfinite(side) or side <= 0 for side in size):
        raise ValueError("Sichtbare Seitengröße ungültig")
    return size


def page_blank_status(page: Any) -> str:
    """Classify rendered content conservatively, including visible annotations."""
    import numpy as np
    import pymupdf

    width, height = _visible_page_size(page)
    scale = min(
        _BLANK_RENDER_DPI / 72,
        (_BLANK_MAX_SIDE - 2) / max(width, height),
        sqrt(0.99 * _BLANK_MAX_PIXELS / width / height),
    )
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False,
    )
    pixels = np.frombuffer(pixmap.samples_mv, dtype=np.uint8).reshape(pixmap.height, pixmap.stride)
    pixels = pixels[:, :pixmap.width]
    brightest = int(pixels.max())
    darkest = int(pixels.min())
    if scale * 72 >= _BLANK_MIN_DPI and brightest >= 239 and brightest - darkest <= 3:
        return "Leer"

    # Detect connected dark strokes away from typical scanner border artifacts.
    # A pale trace or small isolated dot still keeps the page out of "Leer".
    margin_x = min(pixmap.width // 50, 20)
    margin_y = min(pixmap.height // 50, 20)
    interior = pixels[margin_y:pixmap.height - margin_y, margin_x:pixmap.width - margin_x]
    background = int(np.percentile(pixels[::4, ::4], 95))
    strong = interior <= min(210, background - 32)
    if (
        np.any(strong[:, :-2] & strong[:, 1:-1] & strong[:, 2:])
        or np.any(strong[:-2, :] & strong[1:-1, :] & strong[2:, :])
    ):
        return "Inhalt vorhanden"
    return "Unklar"


def read_pdf_page_inventory(
    local_pdf: Path, source: PdfSource, settings: dict[str, Any], check: Callable[[], None],
) -> tuple[list[dict[str, Any]], int]:
    """Use the existing local snapshot and keep the virtual source path in every row."""
    import pymupdf

    check_blank = bool(settings.get("pdf_check_blank_pages"))
    tolerance = settings.get("pdf_page_format_tolerance_cm")
    rows = []
    failures = 0
    with pymupdf.open(local_pdf) as document:
        if document.needs_pass and not document.authenticate(""):
            raise ValueError("PDF ist kennwortgeschützt")
        page_count = document.page_count
        preview_limit = settings.get("_page_inventory_preview_limit")
        end = page_count if preview_limit is None else min(page_count, preview_limit)
        for number in range(end):
            check()
            row = {
                DATEINAME: source.name,
                VOLLSTAENDIGER_PFAD: source.path,
                SEITENANZAHL: page_count,
                SEITE: number + 1,
                PDF_PAGE_CM_SIZE: "",
                PDF_PAGE_FORMAT: "",
                PDF_PAGE_ORIENTATION: "",
                TEXTSCHICHT_VORHANDEN: None,
                LESESTATUS: "Erfolgreich",
                FEHLERMELDUNG: "",
            }
            errors = []
            if check_blank:
                row[PDF_PAGE_CONTENT] = "Fehler"
            try:
                page = document.load_page(number)
                width, height = _visible_page_size(page)
                row[PDF_PAGE_CM_SIZE] = pdf_page_size_cm(width, height)
                row[PDF_PAGE_FORMAT] = pdf_page_format(width, height, tolerance).partition(" (")[0]
                if isclose(width, height, rel_tol=0, abs_tol=0.25):
                    row[PDF_PAGE_ORIENTATION] = "Quadratisch"
                else:
                    row[PDF_PAGE_ORIENTATION] = "Hochformat" if height > width else "Querformat"
            except ScenarioCancelled:
                raise
            except (OSError, RuntimeError, ValueError, MemoryError) as exc:
                row[LESESTATUS] = "Fehler"
                errors.append(f"Seitengeometrie: {exc}")
            else:
                try:
                    row[TEXTSCHICHT_VORHANDEN] = bool(page.get_text("text").strip())
                except ScenarioCancelled:
                    raise
                except (OSError, RuntimeError, ValueError, MemoryError) as exc:
                    errors.append(f"Textschicht: {exc}")
                if check_blank:
                    check()
                    try:
                        row[PDF_PAGE_CONTENT] = page_blank_status(page)
                    except ScenarioCancelled:
                        raise
                    except (OSError, RuntimeError, ValueError, MemoryError) as exc:
                        errors.append(f"Leerseitenprüfung: {exc}")
            if errors:
                failures += 1
                if row[LESESTATUS] != "Fehler":
                    row[LESESTATUS] = "Teilweise"
                row[FEHLERMELDUNG] = "; ".join(errors)
            rows.append(row)
    return rows, failures
