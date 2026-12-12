"""PDF and image text extraction, matching, and stable report columns."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from contextlib import nullcontext, suppress
from dataclasses import dataclass, replace
from heapq import merge
from itertools import accumulate
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Callable, Iterator, TYPE_CHECKING
import unicodedata

from . import ocr_hardware
from .core.execution import ScenarioCancelled
from .ocr_backends import LocalOcr, OCR_BATCH_SIZE, OcrImage, OcrPage, OcrRasterConfig, OcrUnavailable, TextLine
from .ocr_options import OCR_PDF_STANDARD_DPI, ocr_document_profile, ocr_page_limits_mm, ocr_page_text_mode, ocr_pdf_dpi
from .ocr_text_margin import MarginGeometry, margin_image_dpi, margin_limit_mm
from .ocr_text_orientation import OrientationFinding, orientation_from_native, orientation_from_ocr
from .pdf_analysis_levels import PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT
from .pdf_page_dimensions import pdf_page_format, pdf_page_size_cm
from .system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD, service_column_name,
)

if TYPE_CHECKING:
    import pymupdf

OCR_EXTENSIONS = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"})
OCR_SEARCH_MODES = {"word": "Ganzes Wort", "substring": "Teilzeichenfolge", "phrase": "Wortgruppe", "regex": "Regulärer Ausdruck"}
OCR_PHRASE_LABEL = "Wortgruppe (feste Wortfolge)"
OCR_REGEX_LABEL = "Regulärer Ausdruck (nach Python-Regeln)"
OCR_CONTEXT_DEFAULT = 50
OCR_CONTEXT_MAX = 500
SUCHBEGRIFF, SUCHART, KATEGORIE = (service_column_name(name) for name in ("Suchbegriff", "Suchart", "Kategorie"))
ANZAHL_TREFFER, TEXTAUSSCHNITT, TEXTQUELLE, OCR_SPRACHE, SEITENTEXT = (
    service_column_name(name) for name in ("Anzahl Treffer", "Textausschnitt", "Textquelle", "OCR-Sprache", "Seitentext")
)
TREFFER_NR = service_column_name("Treffer-Nr.")
_SOURCE_COLUMNS = (DATEINAME, VOLLSTAENDIGER_PFAD, SEITENANZAHL, SEITE)
_STATUS_COLUMNS = (TEXTQUELLE, OCR_SPRACHE, LESESTATUS, FEHLERMELDUNG)
_SEARCH_COLUMNS = (*_SOURCE_COLUMNS, SUCHBEGRIFF, SUCHART, KATEGORIE, ANZAHL_TREFFER)
OCR_SEARCH_COLUMNS = (*_SEARCH_COLUMNS, TEXTAUSSCHNITT, *_STATUS_COLUMNS)
OCR_OCCURRENCE_COLUMNS = (*_SEARCH_COLUMNS, TREFFER_NR, TEXTAUSSCHNITT, *_STATUS_COLUMNS)
OCR_PAGE_TEXT_COLUMNS = (*_SOURCE_COLUMNS, SEITENTEXT, *_STATUS_COLUMNS)
OCR_INTEGER_TYPES = {SEITENANZAHL: "integer", SEITE: "integer", ANZAHL_TREFFER: "integer", TREFFER_NR: "integer"}
_MAX_RASTER_SIDE = 6000
_MAX_RASTER_PIXELS = 18_000_000
_MIN_PDF_BITMAP_PIXELS = 9_000_000
_MAX_IMAGE_INPUT_PIXELS = 60_000_000
_PDF_DPI = OCR_PDF_STANDARD_DPI
_SOFT_WRAP_HYPHEN = re.compile(r"(?<=[^\W\d_])[-\u00ad][ \t]*\r?\n[ \t]*(?=[^\W\d_])")
_SNIPPET_INLINE_SPACES = str.maketrans({character: " " for character in "\t\n\v\f\r\x85\u2028\u2029"})
_NATIVE_SOURCE = "PDF-Textschicht"
_EMBEDDED_LAYOUT_SOURCE = "PDF-Textschicht (mit unsichtbarem Text)"
_SIZE_SKIP_MESSAGE = "OCR wegen der Seitengröße übersprungen"
_UNRESOLVED_TEXT_MESSAGE = "Beschädigte Stellen der PDF-Textschicht konnten nicht eindeutig erkannt werden."
_REPLACEMENT_WITHIN_WORD = re.compile(r"\w\ufffd\w")


def ocr_size_columns(settings: dict) -> tuple[str, ...]:
    return (PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT) if settings.get("ocr_page_size") in ("a4", "a3", "custom") else ()


def ocr_result_columns(settings: dict) -> tuple[str, ...]:
    columns = OCR_OCCURRENCE_COLUMNS if settings.get("ocr_result_mode") == "occurrence" else OCR_SEARCH_COLUMNS
    return (*columns, *ocr_size_columns(settings))


def ocr_page_text_output(step: dict) -> str:
    if step.get("type") != "ocr_text_search":
        return ""
    settings = step.get("settings") or {}
    if settings.get("ocr_page_text_mode", "table" if settings.get("ocr_include_page_text") else "off") != "table":
        return ""
    name = str(step.get("output") or "").strip()
    return f"{name}__Seitentext" if name else ""


@dataclass(frozen=True)
class SearchRule:
    term: str
    mode: str
    category: str
    pattern: re.Pattern[str]


def _mode_token(value: str) -> str:
    token = str(value).strip().casefold()
    if token == OCR_PHRASE_LABEL.casefold():
        return "phrase"
    if token == OCR_REGEX_LABEL.casefold():
        return "regex"
    for key, label in OCR_SEARCH_MODES.items():
        if token in (key, label.casefold()):
            return key
    raise ValueError(f"Unbekannte Suchart: {value}")


def make_rule(term: str, mode: str, category: str = "", *, case_sensitive: bool = False) -> SearchRule:
    term = str(term).strip()
    if not term:
        raise ValueError("Ein Suchbegriff ist leer")
    mode = _mode_token(mode)
    if mode == "regex":
        pattern = term
    elif mode == "phrase":
        pattern = r"(?<!\w)" + r"\s+".join(re.escape(word) for word in unicodedata.normalize("NFC", term).split()) + r"(?!\w)"
    else:
        literal = re.escape(unicodedata.normalize("NFC", term))
        pattern = r"(?<!\w)" + literal + r"(?!\w)" if mode == "word" else literal
    try:
        compiled = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Ungültiger regulärer Ausdruck {term!r}: {exc}") from exc
    return SearchRule(term, mode, category, compiled)


def inline_rules(settings: dict) -> list[SearchRule]:
    return [
        make_rule(line, settings.get("ocr_search_mode", "word"),
                  case_sensitive=bool(settings.get("ocr_case_sensitive", False)))
        for line in str(settings.get("ocr_search_terms", "") or "").splitlines() if line.strip()
    ]


def ocr_context_length(value: object) -> int:
    message = f"Der Kontext für Suchtreffer muss eine ganze Zahl zwischen 0 und {OCR_CONTEXT_MAX} sein"
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(message)
    try:
        length = int(value)
    except ValueError as exc:
        raise ValueError(message) from exc
    if not 0 <= length <= OCR_CONTEXT_MAX:
        raise ValueError(message)
    return length


def ocr_context_lengths(settings: dict) -> tuple[int, int]:
    return (
        ocr_context_length(settings.get("ocr_context_before", OCR_CONTEXT_DEFAULT)),
        ocr_context_length(settings.get("ocr_context_after", OCR_CONTEXT_DEFAULT)),
    )


def validate_ocr_settings(settings: dict, *, rules_selected: bool = False) -> None:
    _mode_token(settings.get("ocr_search_mode", "word"))
    if settings.get("ocr_result_mode", "page") not in ("page", "occurrence"):
        raise ValueError("Ungültiger Ausgabemodus für Suchtreffer")
    ocr_context_lengths(settings)
    ocr_page_limits_mm(settings)
    ocr_pdf_dpi(settings)
    text_output = ocr_page_text_mode(settings)
    text_mode = settings.get("ocr_text_mode", "auto")
    if text_mode not in {"native", "auto", "always"}:
        raise ValueError("Ungültiger Modus für die Texterkennung")
    ocr_document_profile(settings)
    if text_mode != "native" and not ocr_hardware.raster_ocr_available():
        raise ValueError(ocr_hardware.RASTER_OCR_REQUIREMENTS)
    scope = settings.get("scan_scope", "all")
    if scope not in {"all", "first", "range"}:
        raise ValueError("Ungültiger Seitenbereich")
    if scope == "range":
        try:
            start, end = int(settings.get("page_start", 1)), int(settings.get("page_end", 1))
        except (TypeError, ValueError) as exc:
            raise ValueError("Ungültiger Seitenbereich") from exc
        if not 1 <= start <= end:
            raise ValueError("Die letzte Seite muss größer oder gleich der ersten Seite sein")
    if settings.get("ocr_check_text_margins"):
        margin_limit_mm(settings)
        margin_image_dpi(settings)
    if not (inline_rules(settings) or rules_selected or text_output != "off"
            or settings.get("ocr_check_text_margins") or settings.get("ocr_check_text_orientation")):
        raise ValueError("Suchbegriffe eingeben, eine Suchworttabelle auswählen, den Seitentext ausgeben, "
                         "die Randprüfung oder die Prüfung der Textausrichtung einschalten")


class SearchableText:
    def __init__(self, text: str, *, context_before: int = OCR_CONTEXT_DEFAULT,
                 context_after: int = OCR_CONTEXT_DEFAULT) -> None:
        self.text = unicodedata.normalize("NFC", text)
        self.context_before = context_before
        self.context_after = context_after
        self.unwrapped = self.text
        self.positions: list[int] = []
        wraps = list(_SOFT_WRAP_HYPHEN.finditer(self.text))
        if wraps:
            offset = 0
            for wrap in wraps:
                self.positions.extend(range(offset, wrap.start()))
                offset = wrap.end()
            self.positions.extend(range(offset, len(self.text)))
            self.unwrapped = "".join(self.text[index] for index in self.positions)

    def _match_spans(self, rule: SearchRule, check: Callable[[], None]) -> Iterator[tuple[int, int]]:
        def find_spans(text: str) -> Iterator[tuple[int, int]]:
            for index, match in enumerate(rule.pattern.finditer(text)):
                if index % 256 == 0:
                    check()
                if match.end() > match.start():
                    yield match.span()

        spans = find_spans(self.text)
        if self.positions and rule.mode in {"word", "phrase"}:
            unwrapped = ((self.positions[start], self.positions[end - 1] + 1)
                         for start, end in find_spans(self.unwrapped))
            spans = merge(spans, unwrapped)
        previous = None
        for span in spans:
            if span != previous:
                yield span
                previous = span

    def _snippet(self, start: int, end: int) -> str:
        excerpt = self.text[max(0, start - self.context_before):end + self.context_after]
        return excerpt.translate(_SNIPPET_INLINE_SPACES)

    def match(self, rule: SearchRule, check: Callable[[], None]) -> tuple[int, str]:
        spans = self._match_spans(rule, check)
        first = next(spans, None)
        if first is None:
            return 0, ""
        return 1 + sum(1 for _ in spans), self._snippet(*first)

    def matching_snippets(self, rule: SearchRule, check: Callable[[], None]) -> Iterator[str]:
        for start, end in self._match_spans(rule, check):
            yield self._snippet(start, end)


@dataclass(frozen=True)
class DocumentOrientation:
    finding: OrientationFinding
    source: str
    language: str = ""


@dataclass(frozen=True)
class DocumentPage:
    number: int | None
    page_count: int | None
    result: OcrPage
    margin_geometry: MarginGeometry | None = None
    margin_lines: tuple[TextLine, ...] | None = None
    margin_message: str = ""
    orientation: DocumentOrientation | None = None
    page_size: str = ""
    page_format: str = ""
    size_skipped: bool = False
    used_raster: bool = False
    margin_source: str = ""


@dataclass(frozen=True)
class _PreparedPage:
    number: int
    native: tuple[TextLine, ...] = ()
    image: OcrImage | None = None
    result: OcrPage | None = None
    margin_geometry: MarginGeometry | None = None
    margin_lines: tuple[TextLine, ...] | None = None
    margin_message: str = ""
    orientation: DocumentOrientation | None = None
    page_size: str = ""
    page_format: str = ""
    size_skipped: bool = False
    margin_source: str = ""
    damaged_lines: frozenset[int] = frozenset()


@dataclass(frozen=True)
class PreparedOcrBatch:
    pages: list[_PreparedPage]
    page_count: int
    selected: int
    warning: str
    check_orientation: bool
    last: bool

    @property
    def label(self) -> str:
        return _page_batch_label([page.number for page in self.pages])


def page_text(result: OcrPage) -> str:
    return "\n".join(line.text for line in result.lines)


def _visible_pdf_rotation(page: pymupdf.Page) -> pymupdf.Matrix:
    rotation = page.rotation_matrix
    visible = page.rect
    # The trace is already in physical points even when /UserUnit is set.
    if rotation.a < 0 or rotation.c < 0:
        rotation.e = visible.width
    if rotation.b < 0 or rotation.d < 0:
        rotation.f = visible.height
    return rotation


def _native_pdf_lines(page: pymupdf.Page, *, normalize_rotation: bool = False,
                      expose_unmapped_characters: bool = False) -> tuple[TextLine, ...]:
    import pymupdf

    flags = pymupdf.TEXTFLAGS_TEXT
    if expose_unmapped_characters:
        # A fallback glyph ID can otherwise look like a valid but unrelated letter.
        flags &= ~getattr(pymupdf, "TEXT_USE_CID_FOR_UNKNOWN_UNICODE", 0)
    data = page.get_text("dict", flags=flags, sort=True)
    rotation = _visible_pdf_rotation(page) if normalize_rotation else page.rotation_matrix
    lines = []
    for block in data["blocks"]:
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line["spans"]).strip()
            if text:
                lines.append(TextLine(text, tuple(pymupdf.Rect(line["bbox"]) * rotation)))
    return tuple(lines)


def _useful(lines: tuple[TextLine, ...]) -> bool:
    text = " ".join(line.text for line in lines)
    return any(character.isalnum() for character in text) and text.count("\ufffd") <= len(text) / 8


def _damaged_pdf_lines(lines: tuple[TextLine, ...], profile: str) -> frozenset[int]:
    indices = set()
    for index, line in enumerate(lines):
        replacements = line.text.count("\ufffd")
        if not replacements:
            continue
        if (profile == "archive" or "\ufffd\ufffd" in line.text or replacements >= 3
                or profile == "mixed" and _REPLACEMENT_WITHIN_WORD.search(line.text)):
            indices.add(index)
    return frozenset(indices)


def _is_visible_pdf_span(span: dict) -> bool:
    return span["type"] in (0, 1) and span["opacity"] > 0


def _visible_text_spans(page: pymupdf.Page) -> Iterator[dict]:
    for span in page.get_texttrace():
        if _is_visible_pdf_span(span):
            yield span


def _pdf_scan_layout_spans(
    page: pymupdf.Page, image_info: list[dict], check: Callable[[], None],
) -> tuple[tuple[dict, ...], tuple[dict, ...]]:
    import pymupdf

    visible_area = page.rect * ~_visible_pdf_rotation(page)
    image_boxes = [pymupdf.Rect(image["bbox"]) & visible_area for image in image_info]
    visible_spans = []
    embedded_spans = []
    for index, span in enumerate(page.get_texttrace()):
        if index % 256 == 0:
            check()
        if _is_visible_pdf_span(span):
            visible_spans.append(span)
        elif span["type"] == 3 or (span["type"] in (0, 1) and span["opacity"] == 0):
            # Match the invisible text to an image in the unrotated page coordinates.
            bounds = pymupdf.Rect(span["bbox"]) & visible_area
            area = bounds.get_area()
            if area > 0 and any((bounds & image).get_area() >= area / 2 for image in image_boxes):
                embedded_spans.append(span)
    return tuple(visible_spans), tuple(embedded_spans)


def _pdf_orientation_votes(
    page: pymupdf.Page, check: Callable[[], None], *, spans: tuple[dict, ...] | None = None,
) -> list[tuple[float, str]]:
    import pymupdf

    visible = page.rect
    if visible.is_empty or visible.is_infinite:
        return []
    left, top, right, bottom = visible
    rotation = _visible_pdf_rotation(page)
    rotated = tuple(rotation) != (1, 0, 0, 1, 0, 0)
    infinite = tuple(pymupdf.INFINITE_RECT())
    directions = set()
    votes = []
    for index, span in enumerate(_visible_text_spans(page) if spans is None else spans):
        if index % 256 == 0:
            check()
        # Text drawn with both fill and stroke has two otherwise identical spans.
        key = (span["dir"], span["chars"])
        if key in directions:
            continue
        directions.add(key)
        glyphs = []
        for glyph_index, (codepoint, _glyph, _origin, bbox) in enumerate(span["chars"]):
            if glyph_index and glyph_index % 256 == 0:
                check()
            if not 0 <= codepoint <= 0x10ffff or 0xd800 <= codepoint <= 0xdfff:
                continue
            if rotated:
                bbox = tuple(pymupdf.Rect(bbox).transform(rotation))
            x0, y0, x1, y1 = bbox
            if (bbox != infinite and x0 < x1 and y0 < y1
                    and x0 < right and left < x1 and y0 < bottom and top < y1):
                glyphs.append(chr(codepoint))
        if glyphs:
            x, y = span["dir"]
            angle = math.degrees(math.atan2(x * rotation.b + y * rotation.d, x * rotation.a + y * rotation.c))
            votes.append((angle, "".join(glyphs)))
    return votes


def _native_pdf_margin_words(
    page: pymupdf.Page, check: Callable[[], None], *, spans: tuple[dict, ...] | None = None,
) -> tuple[TextLine, ...]:
    from itertools import groupby

    import pymupdf

    left, top, right, bottom = page.rect
    rotation = _visible_pdf_rotation(page)
    rotated = tuple(rotation) != (1, 0, 0, 1, 0, 0)

    def characters(span):
        for glyph_index, (codepoint, _glyph, _origin, bbox) in enumerate(span["chars"]):
            if glyph_index and glyph_index % 256 == 0:
                check()
            character = chr(codepoint) if 0 <= codepoint <= 0x10ffff and not 0xd800 <= codepoint <= 0xdfff else "\ufffd"
            yield character, bbox

    words = {}
    for index, span in enumerate(_visible_text_spans(page) if spans is None else spans):
        if index % 256 == 0:
            check()

        for space, group in groupby(characters(span), key=lambda glyph: glyph[0].isspace()):
            if space:
                continue
            text = []
            box = None
            for character, bbox in group:
                # The trace coordinates are already in points. Keep MuPDF's transform for
                # rotated pages and clip and combine the resulting glyph boxes directly.
                if rotated:
                    bbox = pymupdf.Rect(bbox).transform(rotation)
                x0, y0, x1, y1 = bbox
                x0, y0, x1, y1 = max(left, x0), max(top, y0), min(right, x1), min(bottom, y1)
                if not (x0 < x1 and y0 < y1):
                    continue
                text.append(character)
                if box is None:
                    box = (x0, y0, x1, y1)
                else:
                    box = (min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1))
            if box is not None:
                # Fill-and-stroke text produces two trace spans at the same position.
                word = TextLine("".join(text), box)
                words[(word.text, word.box)] = word
    return tuple(words.values())


def _has_uncovered_scan(page: pymupdf.Page, native: tuple[TextLine, ...],
                        margin_points: float = 0.0, *, image_info: list[dict] | None = None,
                        embedded_spans: tuple[dict, ...] = ()) -> bool:
    import pymupdf

    visible = page.rect
    rotation = _visible_pdf_rotation(page) if margin_points else page.rotation_matrix
    visible_area = visible.get_area()
    for image in page.get_image_info() if image_info is None else image_info:
        area = (pymupdf.Rect(image["bbox"]) * rotation) & visible
        near_edge = margin_points > 0 and not area.is_empty and min(
            area.x0, area.y0, visible.width - area.x1, visible.height - area.y1
        ) <= margin_points
        small_image = area.get_area() < visible_area * 0.045 or min(area.width, area.height) < 28
        if small_image:
            if near_edge:
                return True
            continue
        if near_edge:
            # A full-page scan touches the edge by definition. Require evidence from
            # its embedded OCR layer before treating the image as covered at the edge.
            boxes = (pymupdf.Rect(span["bbox"]) * rotation for span in embedded_spans)
        else:
            boxes = (pymupdf.Rect(line.box) for line in native)
        covering = [box & area for box in boxes if box.intersects(area)]
        if not covering:
            return True
        # A header over a scanned body does not make that body searchable.
        # Existing OCR of the image is normally distributed over several lines.
        vertical_span = max(box.y1 for box in covering) - min(box.y0 for box in covering)
        if len(covering) < 3 or vertical_span < area.height * 0.20:
            return True
    return False


def _pdf_raster(page: pymupdf.Page, max_side: int, destination: Path, *,
                dpi: int | None = None, prefer_bitmap: bool = False) -> tuple[OcrImage, float]:
    import pymupdf

    width, height = page.rect.width, page.rect.height
    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
        raise ValueError("Ungültige PDF-Seitengröße für OCR")
    side = min(max_side, _MAX_RASTER_SIDE)
    dpi = math.floor(min(_PDF_DPI if dpi is None else dpi, (side - 2) * 72 / max(width, height),
                         72 * math.sqrt((_MAX_RASTER_PIXELS - side * 2) / (width * height))))
    if dpi < 1:
        raise ValueError("PDF-Seite überschreitet die OCR-Bildgrenze")
    raster = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    pixels = raster.width * raster.height
    if max(raster.width, raster.height) > side or pixels > _MAX_RASTER_PIXELS:
        raise ValueError("PDF-Seite überschreitet die OCR-Bildgrenze")
    if prefer_bitmap and pixels >= _MIN_PDF_BITMAP_PIXELS:
        from PySide6.QtGui import QImage

        # Keep the Pixmap alive until Qt finishes writing its grayscale buffer.
        bitmap = QImage(raster.samples_mv, raster.width, raster.height, raster.stride,
                        QImage.Format.Format_Grayscale8)
        bitmap.setDotsPerMeterX(round(raster.xres / 0.0254))
        bitmap.setDotsPerMeterY(round(raster.yres / 0.0254))
        bitmap_path = destination.with_suffix(".bmp")
        if bitmap.save(str(bitmap_path), "BMP"):
            return OcrImage(bitmap_path, dpi, pdf_raster=True), dpi / 72
        with suppress(OSError):
            bitmap_path.unlink(missing_ok=True)
    raster.save(destination)
    return OcrImage(destination, dpi, pdf_raster=True), dpi / 72


def _pdf_raster_for_engine(page: pymupdf.Page, engine: LocalOcr | OcrRasterConfig, destination: Path, *,
                           dpi: int | None) -> tuple[OcrImage, float]:
    config = engine.raster_config if isinstance(engine, LocalOcr) else engine
    return _pdf_raster(page, config.max_side, destination, dpi=dpi,
                       prefer_bitmap=getattr(config, "prefers_bitmap_files", False))


def _merge_layers(native: tuple[TextLine, ...], ocr: OcrPage) -> OcrPage:
    if not native:
        return ocr
    if ocr.status:
        return OcrPage(native, _NATIVE_SOURCE, ocr.language, "Teilweise geprüft", ocr.message)
    import pymupdf

    native_rects = sorted((pymupdf.Rect(line.box) for line in native), key=lambda rect: rect.y0)
    starts = [rect.y0 for rect in native_rects]
    bottom_limits = list(accumulate((rect.y1 for rect in native_rects), max))
    additional = []
    for line in ocr.lines:
        box = pymupdf.Rect(line.box)
        area = box.get_area()
        if area:
            # Keep MuPDF's exact overlap calculation for boxes that can intersect.
            first = bisect_right(bottom_limits, box.y0)
            stop = bisect_left(starts, box.y1)
            if any(rect.x0 < box.x1 and box.x0 < rect.x1 and rect.y1 > box.y0
                   and (rect & box).get_area() >= area * 0.60
                   for rect in native_rects[first:stop]):
                continue
        additional.append(line)
    combined = sorted((*native, *additional), key=lambda line: (line.box[1], line.box[0]))
    return OcrPage(tuple(combined), f"{_NATIVE_SOURCE} + {ocr.source}", ocr.language)


def _repair_damaged_pdf_lines(
    native: tuple[TextLine, ...], ocr: OcrPage, damaged: frozenset[int],
) -> tuple[tuple[TextLine, ...], tuple[TextLine, ...]]:
    if not damaged or ocr.status:
        return native, ()
    import pymupdf

    boxes = tuple(pymupdf.Rect(line.box) for line in native)
    trusted_boxes = tuple(box for index, box in enumerate(boxes) if index not in damaged)
    alternatives = []
    for line in ocr.lines:
        if "\ufffd" in line.text or not any(character.isalnum() for character in line.text):
            continue
        box = pymupdf.Rect(line.box)
        area = box.get_area()
        if area:
            alternatives.append((box, area))
    repaired = set()
    for index in damaged:
        damaged_box = boxes[index]
        damaged_area = damaged_box.get_area()
        if not damaged_area:
            continue
        for box, area in alternatives:
            overlap = (box & damaged_box).get_area()
            if (overlap >= 0.55 * area and overlap >= 0.45 * damaged_area
                    and all((box & trusted).get_area() < 0.60 * area for trusted in trusted_boxes)):
                repaired.add(index)
                break
    kept = tuple(line for index, line in enumerate(native) if index not in repaired)
    replaced = tuple(line for index, line in enumerate(native) if index in repaired)
    return kept, replaced


def _page_selection(total: int, settings: dict, page_limit: int | None = None) -> tuple[list[int], str]:
    from .barcode_pdf import selected_pdf_pages

    return selected_pdf_pages(total, {"scan_scope": "all", **settings}, page_limit=page_limit)


def _with_range_warning(result: OcrPage, warning: str) -> OcrPage:
    if not warning:
        return result
    return replace(result, message="; ".join(part for part in (result.message, warning) if part))


def _pdf_margin_words_with_ocr(entry: _PreparedPage, ocr: OcrPage,
                               replaced_lines: tuple[TextLine, ...] = ()) -> tuple[TextLine, ...] | None:
    if entry.margin_lines is None or ocr.status:
        return entry.margin_lines
    point_scale = 72 / entry.image.dpi
    words = tuple(
        TextLine(part.text, tuple(value * point_scale for value in part.box))
        for line in ocr.lines
        for part in line.parts or (line,)
    )
    native_words = entry.margin_lines
    if replaced_lines:
        import pymupdf

        replaced_boxes = tuple(
            pymupdf.Rect(tuple(value * point_scale for value in line.box)) for line in replaced_lines
        )
        kept_words = []
        for word in native_words:
            box = pymupdf.Rect(word.box)
            area = box.get_area()
            if not area or all((box & replaced_box).get_area() < 0.60 * area for replaced_box in replaced_boxes):
                kept_words.append(word)
        native_words = tuple(kept_words)
    return _merge_layers(native_words, replace(ocr, lines=words)).lines


_ORIENTATION_ANGLES = (0, 90, 180, 270)
_WINDOWS_ORIENTATION_GROUP = 3


def _orientation_images(image: OcrImage, destination: Path, check: Callable[[], None],
                        *, include_upright: bool) -> dict[int, OcrImage]:
    from PySide6.QtGui import QImage, QTransform

    original = QImage(str(image.path))
    if original.isNull():
        raise OSError("OCR-Zwischenbild konnte für die Textausrichtung nicht gelesen werden")
    images = {0: image} if include_upright else {}
    for angle in _ORIENTATION_ANGLES[1:]:
        check()
        path = destination / f"page-{angle}.png"
        rotated = original.transformed(QTransform().rotate(angle))
        # Use fast, lossless PNG compression for the temporary OCR copies.
        if not rotated.save(str(path), "PNG", 70):
            raise OSError("Gedrehtes OCR-Zwischenbild konnte nicht gespeichert werden")
        images[angle] = OcrImage(path, image.dpi)
    return images


def _orientation_result(candidates: dict[int, OcrPage]) -> DocumentOrientation:
    finding = orientation_from_ocr(candidates)
    source = next((result for result in candidates.values() if result.source), OcrPage())
    return DocumentOrientation(finding, source.source, source.language)


def _orientation_error(exc: Exception) -> DocumentOrientation:
    return DocumentOrientation(OrientationFinding(None, f"Textausrichtung konnte nicht geprüft werden: {exc}"), "")


def _raster_orientation(image: OcrImage, engine: LocalOcr, check: Callable[[], None]) -> DocumentOrientation:
    try:
        with TemporaryDirectory(prefix="orientation-", dir=image.path.parent) as directory:
            images = _orientation_images(image, Path(directory), check, include_upright=True)
            return _orientation_result(dict(zip(images, engine.recognize_orientation(list(images.values())), strict=True)))
    except ScenarioCancelled:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        return _orientation_error(exc)


def _windows_raster_orientations(
    entries: list[tuple[int, OcrImage, OcrPage]],
    recognize: Callable[[list[OcrImage]], list[OcrPage]],
    engine: LocalOcr,
    check: Callable[[], None],
    *, bitmap_reader: Callable[..., list[OcrPage]] | None = None,
) -> dict[int, DocumentOrientation]:
    orientations = {}
    try:
        with TemporaryDirectory(prefix="orientation-", dir=entries[0][1].path.parent) as directory:
            images: list[OcrImage] = []
            pending: list[tuple[int, OcrImage, OcrPage | None, tuple[int, ...]]] = []
            for number, image, primary in entries:
                check()
                upright = primary if primary.has_orientation_metadata and not primary.status else None
                if bitmap_reader is not None:
                    angles = _ORIENTATION_ANGLES if upright is None else _ORIENTATION_ANGLES[1:]
                    rotations = dict.fromkeys(angles, image)
                else:
                    destination = Path(directory) / str(number)
                    try:
                        destination.mkdir()
                        rotations = _orientation_images(image, destination, check, include_upright=upright is None)
                    except ScenarioCancelled:
                        raise
                    except (OSError, RuntimeError, ValueError) as exc:
                        orientations[number] = _orientation_error(exc)
                        continue
                pending.append((number, image, upright, tuple(rotations)))
                images.extend(rotations.values())
            if not images:
                return orientations
            if bitmap_reader is None:
                rotated = recognize(images)
            else:
                angles = tuple(angle for _, _, _, entry_angles in pending for angle in entry_angles)
                rotated = bitmap_reader(images, rotations=angles)
                if any(page.status for page in rotated):
                    raise OSError("Windows konnte OCR-Bilder nicht beim Dekodieren drehen")
            if len(rotated) != len(images):
                raise ValueError("Unvollständige Antwort zur Textausrichtung")
            readings = iter(rotated)
            for number, image, upright, angles in pending:
                check()
                candidates = {angle: next(readings) for angle in angles}
                if upright is not None:
                    if any((page.source, page.language) != (upright.source, upright.language)
                           for page in candidates.values()):
                        orientations[number] = _raster_orientation(image, engine, check)
                        continue
                    candidates = {0: upright, **candidates}
                orientations[number] = _orientation_result(candidates)
    except ScenarioCancelled:
        raise
    except (OSError, RuntimeError, ValueError):
        if bitmap_reader is not None:
            return _windows_raster_orientations(entries, recognize, engine, check)
        # A failed helper request must not make otherwise readable pages fail.
        for number, image, _primary in entries:
            if number not in orientations:
                orientations[number] = _raster_orientation(image, engine, check)
    return orientations


def _pdf_native_orientation(
    page: pymupdf.Page, mode: str, engine: LocalOcr, destination: Path, check: Callable[[], None], *,
    image_info: list[dict], dpi: int, over_limit: bool, spans: tuple[dict, ...] | None = None,
    includes_hidden_text: bool = False,
) -> tuple[DocumentOrientation | None, OcrImage | None, bool]:
    try:
        votes = _pdf_orientation_votes(page, check, spans=spans)
        if not votes and mode == "native":
            finding = OrientationFinding(None, "Keine verwendbaren Textpositionen für die Richtungsprüfung in der PDF-Textschicht.")
            return DocumentOrientation(finding, _NATIVE_SOURCE), None, False
        if not votes and image_info:
            if over_limit:
                return None, None, True
            image, _scale = _pdf_raster_for_engine(page, engine, destination, dpi=dpi)
            return None, image, False
        source = _EMBEDDED_LAYOUT_SOURCE if includes_hidden_text else _NATIVE_SOURCE
        return DocumentOrientation(orientation_from_native(votes, includes_hidden_text=includes_hidden_text),
                                   source), None, False
    except ScenarioCancelled:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        return DocumentOrientation(OrientationFinding(None, f"Textausrichtung konnte nicht geprüft werden: {exc}"), ""), None, False


DocumentReadProgress = Callable[[int, str], None]


def _page_batch_label(numbers: list[int]) -> str:
    return f"Seite {numbers[0]}" if len(numbers) == 1 else f"Seiten {numbers[0]} bis {numbers[-1]}"


def _ocr_page_geometry(
    width_points: float, height_points: float, limits: tuple[float, float] | None,
) -> tuple[str, str, bool]:
    if limits is None:
        return "", "", False
    size = pdf_page_size_cm(width_points, height_points)
    paper_format = pdf_page_format(width_points, height_points).partition(" (")[0]
    short, long = sorted((width_points * 25.4 / 72, height_points * 25.4 / 72))
    over_limit = size != "Nicht verfügbar" and (short > limits[0] + 0.0001 or long > limits[1] + 0.0001)
    return size, paper_format, over_limit


def _prepare_pdf(path: Path, mode: str, settings: dict, engine: LocalOcr | OcrRasterConfig, work_dir: Path,
                 check: Callable[[], None], progress: DocumentReadProgress | None, *,
                 batch_size: int, raster_prefix: str, page_limit: int | None,
                 open_document: pymupdf.Document | None = None) -> Iterator[PreparedOcrBatch | DocumentPage]:
    import pymupdf

    points_per_mm = 72 / 25.4
    margin_points = margin_limit_mm(settings) * points_per_mm if settings.get("ocr_check_text_margins") else 0.0
    check_orientation = bool(settings.get("ocr_check_text_orientation"))
    limits = ocr_page_limits_mm(settings)
    raster_dpi = ocr_pdf_dpi(settings) if "ocr_pdf_dpi" in settings else _PDF_DPI
    profile = ocr_document_profile(settings) if mode == "auto" and "ocr_document_profile" in settings else None
    with (pymupdf.open(path) if open_document is None else nullcontext(open_document)) as document:
        if document.needs_pass:
            yield DocumentPage(None, None, OcrPage(status="Fehler", message="PDF ist passwortgeschützt"))
            return
        total = document.page_count
        numbers, warning = _page_selection(total, settings, page_limit)
        if not numbers:
            yield DocumentPage(None, total, OcrPage(status="Nicht geprüft", message=warning))
        for offset in range(0, len(numbers), batch_size):
            batch = numbers[offset:offset + batch_size]
            if progress is not None:
                progress(len(numbers), f"{_page_batch_label(batch)}: Vorbereitung")
            prepared: list[_PreparedPage] = []
            for number in batch:
                check()
                destination = work_dir / f"{raster_prefix}-{number}.png"
                native = ()
                margin_geometry = None
                margin_words = None
                margin_source = margin_message = ""
                page_size = page_format = ""
                skipped = False
                try:
                    page = document[number - 1]
                    rect = page.rect
                    page_size, page_format, over_limit = _ocr_page_geometry(rect.width, rect.height, limits)
                    if mode != "always":
                        native = _native_pdf_lines(
                            page, normalize_rotation=bool(margin_points), expose_unmapped_characters=bool(profile),
                        )
                    useful = _useful(native)
                    damaged = _damaged_pdf_lines(native, profile) if profile else frozenset()
                    blank = bool(profile and not native and not page.get_contents()
                                 and page.first_annot is None and page.first_widget is None)
                    image_info = page.get_image_info() if useful else []
                    spans = None
                    embedded_spans = ()
                    use_embedded_layout = (mode == "native" or profile) and (
                        margin_points or check_orientation or profile == "archive"
                    )
                    if image_info and use_embedded_layout:
                        visible_spans, embedded_spans = _pdf_scan_layout_spans(page, image_info, check)
                        spans = visible_spans + embedded_spans
                    elif margin_points and check_orientation and mode != "always":
                        spans = tuple(_visible_text_spans(page))
                    if margin_points:
                        margin_words = () if mode == "always" else _native_pdf_margin_words(page, check, spans=spans)
                        if mode == "native" and useful and not margin_words:
                            margin_message = "Keine für die Randprüfung verwendbaren Textpositionen in der PDF-Textschicht."
                        else:
                            margin_geometry = MarginGeometry(rect.width, rect.height, points_per_mm, points_per_mm)
                            if embedded_spans and margin_words:
                                margin_source = _EMBEDDED_LAYOUT_SOURCE
                    mixed = useful and _has_uncovered_scan(page, native, margin_points, image_info=image_info,
                                                           embedded_spans=embedded_spans)
                    sparse_archive = profile == "archive" and 0 < len(embedded_spans) < 4
                    if blank or (useful and (mode == "native" or not (mixed or damaged or sparse_archive))):
                        # The scan and its hidden layer can have different directions.
                        # Verify such scans through the existing Windows orientation path.
                        check_scan_orientation = bool(profile and embedded_spans)
                        orientation, image, skipped = _pdf_native_orientation(
                            page, mode, engine, destination, check, image_info=image_info,
                            dpi=raster_dpi, over_limit=over_limit, spans=() if check_scan_orientation else spans,
                            includes_hidden_text=bool(embedded_spans) and not check_scan_orientation,
                        ) if check_orientation else (None, None, False)
                        status = "Teilweise geprüft" if mixed else ""
                        message = "Bildbereiche ohne brauchbare Textschicht" if mixed else (_SIZE_SKIP_MESSAGE if skipped else "")
                        entry = _PreparedPage(number, image=image,
                                              result=OcrPage(native, _NATIVE_SOURCE, status=status, message=message),
                                              orientation=orientation)
                    elif mode == "native":
                        entry = _PreparedPage(number, result=OcrPage(status="Nicht geprüft",
                            message="Keine brauchbare PDF-Textschicht vorhanden"))
                    elif over_limit:
                        skipped = True
                        status = "Teilweise geprüft" if useful else "Nicht geprüft"
                        entry = _PreparedPage(number, result=OcrPage(native if useful else (),
                            _NATIVE_SOURCE if useful else "", status=status, message=_SIZE_SKIP_MESSAGE))
                    else:
                        if not useful and not damaged:
                            native = ()
                        if profile:
                            margin_source = ""
                        image, scale = _pdf_raster_for_engine(page, engine, destination, dpi=raster_dpi)
                        entry = _PreparedPage(number, tuple(
                            TextLine(line.text, tuple(value * scale for value in line.box)) for line in native
                        ), image=image, damaged_lines=damaged)
                except ScenarioCancelled:
                    raise
                except OcrUnavailable as exc:
                    state = "Teilweise geprüft" if native else "OCR nicht verfügbar"
                    entry = _PreparedPage(number, result=OcrPage(native, _NATIVE_SOURCE if native else "",
                                                                status=state, message=str(exc)))
                except (OSError, ValueError, RuntimeError) as exc:
                    state = "Teilweise geprüft" if native else "Fehler"
                    entry = _PreparedPage(number, result=OcrPage(native, _NATIVE_SOURCE if native else "",
                                                                status=state, message=str(exc)))
                if margin_points:
                    entry = replace(entry, margin_geometry=margin_geometry, margin_lines=margin_words,
                                    margin_source=margin_source, margin_message=margin_message)
                prepared.append(replace(entry, page_size=page_size, page_format=page_format, size_skipped=skipped))
            yield PreparedOcrBatch(prepared, total, len(numbers), warning, check_orientation,
                                   last=offset + len(batch) == len(numbers))


def _image_raster(reader, max_side: int, destination: Path,
                  physical_dpi: tuple[float, float] | None) -> tuple[OcrImage, MarginGeometry | None]:
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QImage, QImageIOHandler, QPainter

    size = reader.size()
    if size.isEmpty() or size.width() * size.height() > _MAX_IMAGE_INPUT_PIXELS:
        raise ValueError("Bildabmessungen überschreiten die OCR-Bildgrenze oder sind ungültig")
    side = min(max_side, _MAX_RASTER_SIDE)
    scale = min(1.0, side / max(size.width(), size.height()),
                math.sqrt(_MAX_RASTER_PIXELS / (size.width() * size.height())))
    if scale < 1.0:
        reader.setScaledSize(QSize(max(1, math.floor(size.width() * scale)), max(1, math.floor(size.height() * scale))))
    else:
        reader.setScaledSize(QSize())
    swap_axes = physical_dpi is not None and bool(
        reader.transformation().value & QImageIOHandler.Transformation.TransformationRotate90.value
    )
    image = reader.read()
    if image.isNull():
        raise ValueError(f"Bild konnte nicht gelesen werden: {reader.errorString()}")
    if max(image.width(), image.height()) > side or image.width() * image.height() > _MAX_RASTER_PIXELS:
        raise ValueError("Bildabmessungen überschreiten die OCR-Bildgrenze")
    dpi = round(image.dotsPerMeterY() * 0.0254)
    geometry = None
    if physical_dpi is not None:
        source_width, source_height = size.width(), size.height()
        x_dpi, y_dpi = physical_dpi
        if swap_axes:
            source_width, source_height = source_height, source_width
            x_dpi, y_dpi = y_dpi, x_dpi
        # The recognizer returns boxes in the resampled and oriented raster.
        geometry = MarginGeometry(image.width(), image.height(),
                                  x_dpi * image.width() / (25.4 * source_width),
                                  y_dpi * image.height() / (25.4 * source_height))
    if image.hasAlphaChannel():
        white = QImage(image.size(), QImage.Format.Format_RGB32)
        white.fill(Qt.GlobalColor.white)
        painter = QPainter(white)
        painter.drawImage(0, 0, image)
        painter.end()
        image = white
    if not image.convertToFormat(QImage.Format.Format_Grayscale8).save(str(destination), "PNG"):
        raise OSError("OCR-Zwischenbild konnte nicht gespeichert werden")
    return OcrImage(destination, max(1, dpi or _PDF_DPI)), geometry


def _prepare_image(path: Path, mode: str, settings: dict, engine: LocalOcr, work_dir: Path,
                   check: Callable[[], None], progress: DocumentReadProgress | None, *,
                   batch_size: int, raster_prefix: str, page_limit: int | None) -> Iterator[PreparedOcrBatch | DocumentPage]:
    from PySide6.QtGui import QImageIOHandler, QImageReader

    from .image_resolution import image_resolutions

    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    if not reader.canRead():
        yield DocumentPage(None, None, OcrPage(status="Fehler", message=f"Bild konnte nicht gelesen werden: {reader.errorString()}"))
        return
    total = max(1, reader.imageCount())
    numbers, warning = _page_selection(total, settings, page_limit)
    if not numbers:
        yield DocumentPage(None, total, OcrPage(status="Nicht geprüft", message=warning))
        return
    check_margins = bool(settings.get("ocr_check_text_margins"))
    check_orientation = bool(settings.get("ocr_check_text_orientation"))
    limits = ocr_page_limits_mm(settings)
    override = margin_image_dpi(settings) if check_margins else 0
    forced_dpi = (override, override) if override else None
    read_density = limits is not None or (check_margins and mode != "native")
    resolutions = image_resolutions(path, numbers[-1]) if read_density and not override else ()
    for offset in range(0, len(numbers), batch_size):
        batch = numbers[offset:offset + batch_size]
        if progress is not None:
            progress(len(numbers), f"{_page_batch_label(batch)}: Vorbereitung")
        prepared: list[_PreparedPage] = []
        for number in batch:
            check()
            if mode == "native" and limits is None:
                prepared.append(_PreparedPage(number, result=OcrPage(status="Nicht geprüft", message="Ein Bild hat keine PDF-Textschicht")))
                continue
            page_size = page_format = ""
            try:
                if total > 1 and not reader.jumpToImage(number - 1):
                    raise ValueError(f"Bildseite {number} konnte nicht geöffnet werden: {reader.errorString()}")
                physical_dpi = resolutions[number - 1] if number <= len(resolutions) else forced_dpi
                over_limit = False
                if limits is not None:
                    width = height = 0.0
                    if physical_dpi is not None:
                        dimensions = reader.size()
                        width = dimensions.width() * 72 / physical_dpi[0]
                        height = dimensions.height() * 72 / physical_dpi[1]
                        if reader.transformation().value & QImageIOHandler.Transformation.TransformationRotate90.value:
                            width, height = height, width
                    page_size, page_format, over_limit = _ocr_page_geometry(width, height, limits)
                if mode == "native":
                    entry = _PreparedPage(number, result=OcrPage(status="Nicht geprüft", message="Ein Bild hat keine PDF-Textschicht"))
                elif over_limit:
                    entry = _PreparedPage(number, result=OcrPage(status="Nicht geprüft", message=_SIZE_SKIP_MESSAGE), size_skipped=True)
                else:
                    destination = work_dir / f"{raster_prefix}-{number}.png"
                    image, geometry = _image_raster(reader, engine.max_side, destination, physical_dpi if check_margins else None)
                    message = "Keine physische Bildauflösung in den Metadaten. Bildauflösung für Randprüfung angeben." if check_margins and geometry is None else ""
                    entry = _PreparedPage(number, image=image, margin_geometry=geometry, margin_message=message)
            except ScenarioCancelled:
                raise
            except OcrUnavailable as exc:
                entry = _PreparedPage(number, result=OcrPage(status="OCR nicht verfügbar", message=str(exc)))
            except (OSError, ValueError, RuntimeError) as exc:
                entry = _PreparedPage(number, result=OcrPage(status="Fehler", message=str(exc)))
            prepared.append(replace(entry, page_size=page_size, page_format=page_format))
        yield PreparedOcrBatch(prepared, total, len(numbers), warning, check_orientation,
                               last=offset + len(batch) == len(numbers))


def prepare_document(
    path: Path, extension: str, settings: dict, engine: LocalOcr | OcrRasterConfig, work_dir: Path,
    check: Callable[[], None], *, batch_size: int, raster_prefix: str,
    progress: DocumentReadProgress | None = None, page_limit: int | None = None,
    open_document: pymupdf.Document | None = None,
) -> Iterator[PreparedOcrBatch | DocumentPage]:
    """Extract the text layer and prepare rasters on the document reader's thread."""
    mode = settings.get("ocr_text_mode", "auto")
    prepare = _prepare_pdf if extension == ".pdf" else _prepare_image
    reader = {"open_document": open_document} if extension == ".pdf" and open_document is not None else {}
    try:
        yield from prepare(path, mode, settings, engine, work_dir, check, progress,
                           batch_size=batch_size, raster_prefix=raster_prefix, page_limit=page_limit, **reader)
    except ScenarioCancelled:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        yield DocumentPage(None, None, OcrPage(status="Fehler", message=str(exc)))


def recognize_batch(batch: PreparedOcrBatch, engine: LocalOcr, check: Callable[[], None],
                    progress: DocumentReadProgress | None = None) -> Iterator[_PreparedPage]:
    """Recognize prepared images without accessing the input document."""
    try:
        images = [entry.image for entry in batch.pages if entry.result is None and entry.image is not None]
        if progress is not None and images:
            progress(batch.selected, f"{batch.label}: OCR wird ausgeführt")
        check()
        windows_metadata = (batch.check_orientation and isinstance(engine, LocalOcr)
                            and any(entry.image is not None for entry in batch.pages))
        reads = iter(())
        if images:
            reads = iter(engine.recognize_with_orientation_metadata(images) if windows_metadata else engine.recognize(images))
        results = [entry.result if entry.result is not None else next(reads) for entry in batch.pages]
        windows_reader = engine.windows_orientation_reader() if windows_metadata else None
        orientations = {}
        if windows_reader is not None:
            entries = [(entry.number, entry.image, result) for entry, result in zip(batch.pages, results, strict=True)
                       if entry.image is not None]
            bitmap_reader = (engine.windows_orientation_reader(bitmap_rotation=True)
                             if all(image.pdf_raster for _, image, _ in entries) else None)
            for offset in range(0, len(entries), _WINDOWS_ORIENTATION_GROUP):
                group = entries[offset:offset + _WINDOWS_ORIENTATION_GROUP]
                if progress is not None:
                    progress(batch.selected, f"{_page_batch_label([entry[0] for entry in group])}: Textausrichtung wird geprüft")
                check()
                orientations.update(_windows_raster_orientations(group, windows_reader, engine, check,
                                                                bitmap_reader=bitmap_reader))

        for entry, result in zip(batch.pages, results, strict=True):
            check()
            orientation = entry.orientation
            if batch.check_orientation and entry.image is not None:
                if windows_reader is not None:
                    orientation = orientations[entry.number]
                else:
                    if progress is not None:
                        progress(batch.selected, f"Seite {entry.number}: Textausrichtung wird geprüft")
                        check()
                    orientation = _raster_orientation(entry.image, engine, check)
            # Native and OCR text layers are combined by the document reader.
            yield replace(entry, result=result, orientation=orientation)
    finally:
        for entry in batch.pages:
            if entry.image is not None:
                entry.image.path.unlink(missing_ok=True)


def finish_batch(batch: PreparedOcrBatch, recognized: Iterator[_PreparedPage]) -> Iterator[DocumentPage]:
    for original, entry in zip(batch.pages, recognized, strict=True):
        result = entry.result
        margin_words = entry.margin_lines
        if original.result is None:
            kept, repaired = _repair_damaged_pdf_lines(entry.native, result, entry.damaged_lines)
            result = _merge_layers(kept, result)
            if not entry.result.status and len(repaired) < len(entry.damaged_lines):
                result = replace(result, status="Teilweise geprüft", message=_UNRESOLVED_TEXT_MESSAGE)
            margin_words = _pdf_margin_words_with_ocr(entry, entry.result, repaired)
        yield DocumentPage(entry.number, batch.page_count, _with_range_warning(result, batch.warning),
                           margin_geometry=entry.margin_geometry, margin_lines=margin_words,
                           margin_message=entry.margin_message, margin_source=entry.margin_source,
                           orientation=entry.orientation,
                           page_size=entry.page_size, page_format=entry.page_format,
                           size_skipped=entry.size_skipped, used_raster=entry.image is not None)


def read_document(path: Path, extension: str, settings: dict, engine: LocalOcr, work_dir: Path,
                  check: Callable[[], None], *, progress: DocumentReadProgress | None = None,
                  page_limit: int | None = None) -> Iterator[DocumentPage]:
    """Read the selected pages and optionally report their count and current activity."""
    try:
        for batch in prepare_document(path, extension, settings, engine, work_dir, check, progress=progress,
                                      batch_size=OCR_BATCH_SIZE, raster_prefix="ocr-page", page_limit=page_limit):
            if isinstance(batch, DocumentPage):
                yield batch
            else:
                yield from finish_batch(batch, recognize_batch(batch, engine, check, progress))
    except ScenarioCancelled:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        yield DocumentPage(None, None, OcrPage(status="Fehler", message=str(exc)))
