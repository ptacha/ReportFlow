"""Physical distances from recognized text to the visible document edges."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable, TYPE_CHECKING

from .system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD, service_column_name,
)

if TYPE_CHECKING:
    from .ocr_backends import TextLine

OCR_TEXT_MARGIN_DEFAULT_MM = 1.0
OCR_TEXT_MARGIN_MIN_MM = 0.1
OCR_TEXT_MARGIN_MAX_MM = 5.0
OCR_MARGIN_IMAGE_MAX_DPI = 2400

TEXT_AM_RAND = service_column_name("Text am Rand")
BETROFFENE_RAENDER = service_column_name("Betroffene Ränder")
RANDABSTAND_MM = service_column_name("Kleinster Randabstand (mm)")
OCR_TEXT_MARGIN_COLUMNS = (
    DATEINAME, VOLLSTAENDIGER_PFAD, SEITENANZAHL, SEITE, TEXT_AM_RAND, BETROFFENE_RAENDER, RANDABSTAND_MM,
    *(service_column_name(name) for name in ("Textausschnitt", "Textquelle", "OCR-Sprache")),
    LESESTATUS, FEHLERMELDUNG,
)
OCR_TEXT_MARGIN_TYPES = {SEITENANZAHL: "integer", SEITE: "integer", TEXT_AM_RAND: "boolean", RANDABSTAND_MM: "float"}
_EDGES = ("Links", "Rechts", "Oben", "Unten")


def ocr_text_margin_output(step: dict) -> str:
    if step.get("type") != "ocr_text_search" or not (step.get("settings") or {}).get("ocr_check_text_margins"):
        return ""
    name = str(step.get("output") or "").strip()
    return f"{name}__Textrand" if name else ""


def margin_limit_mm(settings: dict) -> float:
    message = "Die Randbreite muss zwischen 0,1 und 5 mm liegen"
    try:
        limit = float(settings.get("ocr_text_margin_mm", OCR_TEXT_MARGIN_DEFAULT_MM))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(message) from exc
    if not OCR_TEXT_MARGIN_MIN_MM <= limit <= OCR_TEXT_MARGIN_MAX_MM:
        raise ValueError(message)
    return limit


def margin_image_dpi(settings: dict) -> int:
    message = f"Die Bildauflösung für die Randprüfung muss 0 (Metadaten) oder eine ganze Zahl bis {OCR_MARGIN_IMAGE_MAX_DPI} DPI sein"
    try:
        dpi = float(settings.get("ocr_margin_image_dpi", 0))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(message) from exc
    if not 0 <= dpi <= OCR_MARGIN_IMAGE_MAX_DPI or not dpi.is_integer():
        raise ValueError(message)
    return int(dpi)


@dataclass(frozen=True)
class MarginGeometry:
    width: float
    height: float
    units_per_mm_x: float
    units_per_mm_y: float


@dataclass(frozen=True)
class MarginFinding:
    edges: tuple[str, ...]
    distance_mm: float | None
    excerpt: str


def text_margin_finding(geometry: MarginGeometry, lines: tuple[TextLine, ...], limit: float,
                        check: Callable[[], None]) -> MarginFinding:
    width, height = geometry.width, geometry.height
    distances = [math.inf] * len(_EDGES)
    examples = [""] * len(_EDGES)
    for index, line in enumerate(lines):
        if index % 256 == 0:
            check()
        for part in line.parts or (line,):
            x0, y0, x1, y1 = part.box
            if not (0 < x1 and x0 < min(x1, width) and 0 < y1 and y0 < min(y1, height)):
                continue
            candidates = (
                max(0.0, x0) / geometry.units_per_mm_x,
                max(0.0, width - x1) / geometry.units_per_mm_x,
                max(0.0, y0) / geometry.units_per_mm_y,
                max(0.0, height - y1) / geometry.units_per_mm_y,
            )
            for edge, distance in enumerate(candidates):
                if distance < distances[edge]:
                    distances[edge] = distance
                    examples[edge] = part.text

    rounded_distances = [round(distance, 3) for distance in distances]
    matched = [index for index, distance in enumerate(rounded_distances) if distance <= limit]
    minimum = min(rounded_distances)
    excerpt = " | ".join(dict.fromkeys(examples[index][:120] for index in matched))
    return MarginFinding(tuple(_EDGES[index] for index in matched), minimum if math.isfinite(minimum) else None, excerpt)
