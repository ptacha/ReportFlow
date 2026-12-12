"""Small display-only helpers for long PDF barcode scans.

These helpers do not alter scanner settings, input order or saved results.
"""
from __future__ import annotations

from .zip_pdf_source import PdfSource


def barcode_source_label(source: PdfSource) -> str:
    """Show an unambiguous input reference, including the ZIP member."""
    if source.archive:
        return f"{source.archive} -> {source.member}"
    return source.path


def barcode_eta_sample_size(total_files: int) -> int:
    """Avoid extrapolating a many-hour ETA from the first unusual PDF.

    Wait for at least five completed PDFs when available, roughly one percent
    of large runs, and at most twenty PDFs. Tiny runs still reach their total.
    """
    total = max(0, int(total_files))
    if total == 0:
        return 0
    return min(total, max(5, min(20, (total + 99) // 100)))
