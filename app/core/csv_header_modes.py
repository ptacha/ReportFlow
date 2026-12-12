"""Canonical CSV header settings shared by execution and structure preview."""
from __future__ import annotations

from typing import Any


def normalize_csv_header_mode(value: Any, *, multiple_files: bool = True) -> str:
    """Keep only with-header and without-header semantics.

    Saved ``first_file`` settings now mean that every CSV has a header, just
    like the current "Vorhanden" choice. File order never changes this choice.
    Single-file tasks retain their established ``first_row`` storage value.
    """
    mode = str(value or "each_file").strip().lower()
    if mode in {"each_file", "first_row", "first_file"}:
        return "each_file" if multiple_files else "first_row"
    if mode in {"no_header", "none", "no"}:
        return "no_header"
    raise ValueError(
        'Gespeicherte CSV-Kopfzeileneinstellung ist ungültig. '
        'Kopfzeile "Vorhanden" oder "Nicht vorhanden" erneut auswählen'
    )
