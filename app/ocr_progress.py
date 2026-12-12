"""Run-history presentation for completed OCR work."""

from collections.abc import Mapping
from typing import NotRequired, TypedDict

from .core.formatting import format_duration_hms

OCR_SAVING_LABEL = "Textsuche: Ergebnisse werden gespeichert"


class OcrProgress(TypedDict):
    documents_completed: int
    documents_total: int | None
    last_document: str
    current_document: NotRequired[str]
    pages_completed: NotRequired[int]
    pages_total: NotRequired[int]


def ocr_progress_summary(progress: Mapping[str, object] | None) -> str:
    if not isinstance(progress, Mapping):
        return ""
    documents = progress.get("documents_completed")
    if not isinstance(documents, int):
        return ""
    total = progress.get("documents_total")
    count = f"{documents}/{total}" if isinstance(total, int) else str(documents)
    parts = [f"Dokumente bearbeitet: {count}"]
    pages_total = progress.get("pages_total")
    pages_completed = progress.get("pages_completed")
    if isinstance(pages_total, int) and isinstance(pages_completed, int):
        parts.append(f"Seiten bearbeitet: {pages_completed}/{pages_total}")
    if last_document := progress.get("last_document"):
        parts.append(f"Zuletzt bearbeitet: {last_document}")
    elif current_document := progress.get("current_document"):
        parts.append(f"Dokument: {current_document}")
    return " | ".join(parts)


def ocr_file_summary(receipt: Mapping[str, object], index: int, total: int | None) -> str:
    count = f"{index}/{total}" if total else str(index)
    parts = [
        f"{count} · {receipt.get('name', '')}",
        f"{receipt.get('pages', 0)} Seiten",
        f"PDF-Text {receipt.get('pdf_pages', 0)}",
        f"OCR {receipt.get('ocr_pages', 0)}",
        f"Treffer {receipt.get('hits', 0)}",
    ]
    for field, label in (("size_skipped", "Größenlimit"), ("txt_pages", "TXT"), ("truncated_pages", "Gekürzt")):
        if value := receipt.get(field):
            parts.append(f"{label} {value}")
    seconds = receipt.get("seconds")
    if isinstance(seconds, (int, float)):
        parts.append((f"{seconds:.1f}".replace(".", ",") + " s") if seconds < 60 else format_duration_hms(seconds))
    if warning := receipt.get("warning"):
        parts.append(str(warning))
    return " | ".join(parts)
