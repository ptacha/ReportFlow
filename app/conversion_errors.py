from __future__ import annotations

from typing import Any, Iterable

from .provenance import provenance_public_columns, visible_columns
from .system_columns import service_column_name

CONVERSION_ERROR_MODE_SEPARATE = "separate"
CONVERSION_ERROR_OUTPUT_KEY = "conversion_error_output"

CONVERSION_ERROR_DIAGNOSTIC_BASES = tuple(service_column_name(name) for name in (
    "ReportFlow_Eingabezeile",
    "ReportFlow_Spalte",
    "ReportFlow_Wert",
    "ReportFlow_Zieltyp",
    "ReportFlow_Fehler",
))


def conversion_error_output(settings: dict[str, Any] | None) -> str:
    values = settings or {}
    if str(values.get("conversion_error_mode", "error") or "error") != CONVERSION_ERROR_MODE_SEPARATE:
        return ""
    return str(values.get(CONVERSION_ERROR_OUTPUT_KEY, "") or "").strip()


def conversion_error_diagnostic_columns(source_columns: Iterable[str]) -> dict[str, str]:
    """Return stable, collision-free diagnostic column names for an error table."""
    used = {str(column).casefold() for column in source_columns}
    result: dict[str, str] = {}
    keys = ("row", "column", "value", "target_type", "message")
    for key, base in zip(keys, CONVERSION_ERROR_DIAGNOSTIC_BASES):
        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate.casefold())
        result[key] = candidate
    return result


def conversion_error_schema(source_columns: Iterable[str]) -> list[str]:
    raw = [str(column) for column in source_columns]
    source = visible_columns(raw)
    origins = provenance_public_columns(raw)
    diagnostics = conversion_error_diagnostic_columns([*source, *origins])
    return [*source, *origins, *(diagnostics[key] for key in ("row", "column", "value", "target_type", "message"))]
