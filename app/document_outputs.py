from __future__ import annotations

from typing import Any

from .ocr_text_margin import OCR_TEXT_MARGIN_COLUMNS, ocr_text_margin_output
from .ocr_text_orientation import OCR_TEXT_ORIENTATION_COLUMNS, ocr_orientation_output
from .ocr_text_search import OCR_PAGE_TEXT_COLUMNS, ocr_page_text_output, ocr_size_columns
from .pdf_analysis_levels import (
    PDF_ATTACHMENT_COLUMNS, PDF_FRAME_DETAIL_COLUMNS, pdf_attachment_output, pdf_frame_detail_output,
)
from .pdf_page_inventory import pdf_page_inventory_columns, pdf_page_inventory_output


def document_outputs(step: dict[str, Any]) -> list[tuple[str, list[str], str]]:
    """Enumerate the additional tables produced by document tasks."""
    settings = step.get("settings", {}) or {}
    outputs: list[tuple[str, list[str], str]] = []
    attachments = pdf_attachment_output(step)
    if attachments:
        outputs.append((attachments, list(PDF_ATTACHMENT_COLUMNS), "PDF-Anlagen"))
    pages = pdf_page_inventory_output(step)
    if pages:
        outputs.append((pages, pdf_page_inventory_columns(settings), "Seitenübersicht"))
    frame_details = pdf_frame_detail_output(step)
    if frame_details:
        outputs.append((frame_details, list(PDF_FRAME_DETAIL_COLUMNS), "Rahmendetails"))
    page_text = ocr_page_text_output(step)
    if page_text:
        outputs.append((page_text, [*OCR_PAGE_TEXT_COLUMNS, *ocr_size_columns(settings)], "Seitentext"))
    text_margin = ocr_text_margin_output(step)
    if text_margin:
        outputs.append((text_margin, [*OCR_TEXT_MARGIN_COLUMNS, *ocr_size_columns(settings)], "Textrand"))
    orientation = ocr_orientation_output(step)
    if orientation:
        outputs.append((orientation, [*OCR_TEXT_ORIENTATION_COLUMNS, *ocr_size_columns(settings)], "Textausrichtung"))
    return outputs
