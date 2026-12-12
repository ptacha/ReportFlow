"""OCR limits shared by the editor, validation, and document readers."""
from __future__ import annotations

from collections.abc import Mapping

from .pdf_page_dimensions import ISO_A_SIZES_MM, PDF_PAGE_FORMAT_TOLERANCE_CM


OCR_PAGE_TEXT_CELL_LIMIT = 32_767
OCR_PAGE_SIDE_MAX_MM = 9_999
OCR_PAGE_DEFAULT_SHORT_MM, OCR_PAGE_DEFAULT_LONG_MM = ISO_A_SIZES_MM[4]
OCR_PAGE_SIZE_CHOICES = ("all", "a4", "a3", "custom")
OCR_PDF_STANDARD_DPI = 300
OCR_PDF_FAST_DPI = 200
OCR_PREVIEW_PAGE_LIMIT = 6
OCR_DOCUMENT_PROFILES = ("digital", "mixed", "archive")
OCR_DEFAULT_DOCUMENT_PROFILE = "mixed"


def ocr_document_profile(settings: Mapping) -> str:
    value = settings.get("ocr_document_profile", OCR_DEFAULT_DOCUMENT_PROFILE)
    if value not in OCR_DOCUMENT_PROFILES:
        raise ValueError("Ungültiges Dokumentprofil für OCR")
    return value


def ocr_page_text_mode(settings: Mapping) -> str:
    value = settings.get("ocr_page_text_mode", "table" if settings.get("ocr_include_page_text") else "off")
    if value not in ("off", "table", "txt"):
        raise ValueError("Ungültige Ausgabe für den OCR-Seitentext")
    return value


def ocr_page_size(settings: Mapping) -> str:
    value = settings.get("ocr_page_size", "all")
    if value not in OCR_PAGE_SIZE_CHOICES:
        raise ValueError("Ungültige Seitengröße für OCR")
    return value


def ocr_pdf_dpi(settings: Mapping) -> int:
    value = settings.get("ocr_pdf_dpi", OCR_PDF_STANDARD_DPI)
    if value not in (OCR_PDF_STANDARD_DPI, OCR_PDF_FAST_DPI):
        raise ValueError("Die PDF-OCR-Auflösung muss 200 oder 300 DPI betragen")
    return int(value)


def ocr_custom_page_limits_mm(settings: Mapping) -> tuple[int, int]:
    short = settings.get("ocr_page_short_mm", OCR_PAGE_DEFAULT_SHORT_MM)
    long = settings.get("ocr_page_long_mm", OCR_PAGE_DEFAULT_LONG_MM)
    if (
        type(short) is not int or type(long) is not int
        or not 1 <= short <= long <= OCR_PAGE_SIDE_MAX_MM
    ):
        raise ValueError("Die kurze und lange OCR-Seite müssen zwischen 1 und 9999 mm liegen. "
                         "Die kurze Seite darf nicht länger als die lange sein")
    return short, long


def ocr_page_limits_mm(settings: Mapping) -> tuple[float, float] | None:
    mode = ocr_page_size(settings)
    if mode == "all":
        return None
    if mode == "custom":
        return ocr_custom_page_limits_mm(settings)
    short, long = ISO_A_SIZES_MM[int(mode[1:])]
    tolerance = PDF_PAGE_FORMAT_TOLERANCE_CM * 10
    return short + tolerance, long + tolerance
