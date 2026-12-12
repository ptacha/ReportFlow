from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextvars import ContextVar
from typing import Any

import pandas as pd

from .system_columns import service_column_name

INTERNAL_PROVENANCE_PREFIX = "__ReportFlow_Herkunft_"
BALANCE_INTERNAL_PREFIX = f"{INTERNAL_PROVENANCE_PREFIX}Bilanz"
# Show additional audit coordinates ONLY to the running task engine.
# Outside a task, DiskTableRef.columns keeps the original public schema.
BALANCE_COLUMNS_ACTIVE: ContextVar[bool] = ContextVar("rf_balance_columns", default=False)
PROVENANCE_SOURCE_FILE = f"{INTERNAL_PROVENANCE_PREFIX}Datei"
PROVENANCE_SOURCE_PATH = f"{INTERNAL_PROVENANCE_PREFIX}Pfad"
PROVENANCE_SOURCE_ROW = f"{INTERNAL_PROVENANCE_PREFIX}Zeile"
PROVENANCE_SOURCE_SHEET = f"{INTERNAL_PROVENANCE_PREFIX}Blatt"
PROVENANCE_SOURCE_TABLE = f"{INTERNAL_PROVENANCE_PREFIX}Tabelle"
PROVENANCE_ARCHIVE_PATH = f"{INTERNAL_PROVENANCE_PREFIX}Archiv"
PROVENANCE_ARCHIVE_MEMBER = f"{INTERNAL_PROVENANCE_PREFIX}Archivpfad"

PROVENANCE_COLUMNS = (
    PROVENANCE_SOURCE_FILE,
    PROVENANCE_SOURCE_PATH,
    PROVENANCE_SOURCE_ROW,
    PROVENANCE_SOURCE_SHEET,
    PROVENANCE_SOURCE_TABLE,
    PROVENANCE_ARCHIVE_PATH,
    PROVENANCE_ARCHIVE_MEMBER,
)

PROVENANCE_PUBLIC_NAMES = {internal: service_column_name(public) for internal, public in {
    PROVENANCE_SOURCE_FILE: "ReportFlow_Quelldatei",
    PROVENANCE_SOURCE_PATH: "ReportFlow_Quellpfad",
    PROVENANCE_SOURCE_ROW: "ReportFlow_Quellzeile",
    PROVENANCE_SOURCE_SHEET: "ReportFlow_Quellblatt",
    PROVENANCE_SOURCE_TABLE: "ReportFlow_Quelltabelle",
    PROVENANCE_ARCHIVE_PATH: "ReportFlow_Archivpfad",
    PROVENANCE_ARCHIVE_MEMBER: "ReportFlow_Pfad_im_Archiv",
}.items()}


def is_internal_provenance_column(value: Any) -> bool:
    return str(value).startswith(INTERNAL_PROVENANCE_PREFIX)


def visible_columns(columns: Iterable[Any]) -> list[str]:
    return [str(column) for column in columns if not is_internal_provenance_column(column)]


def provenance_columns(columns: Iterable[Any]) -> list[str]:
    return [str(column) for column in columns if is_internal_provenance_column(column)]


def _public_name_for_internal(column: str) -> str:
    for internal, public in PROVENANCE_PUBLIC_NAMES.items():
        if column == internal:
            return public
        if column.startswith(internal):
            return public + column[len(internal):]
    suffix = column[len(INTERNAL_PROVENANCE_PREFIX):]
    return service_column_name(f"ReportFlow_{suffix}" if suffix else "ReportFlow_Herkunft")


def drop_internal_provenance(frame: pd.DataFrame) -> pd.DataFrame:
    hidden = provenance_columns(frame.columns)
    return frame.drop(columns=hidden) if hidden else frame


def attach_provenance(
    frame: pd.DataFrame,
    *,
    source_file: str = "",
    source_path: str = "",
    source_rows: Sequence[int] | pd.Series | None = None,
    source_sheet: str = "",
    source_table: str = "",
    archive_path: str = "",
    archive_member: str = "",
) -> pd.DataFrame:
    """Attach exact source coordinates without exposing them as ordinary task columns.

    Internal provenance columns deliberately travel through normal transformations. Preview and
    Excel export hide them, while diagnostic result tables may expose them under stable public
    names. This keeps ordinary reports clean and still makes rejected rows traceable.
    """
    result = frame.copy()
    row_count = len(result)
    result[PROVENANCE_SOURCE_FILE] = str(source_file or "")
    result[PROVENANCE_SOURCE_PATH] = str(source_path or "")
    if source_rows is None:
        result[PROVENANCE_SOURCE_ROW] = pd.Series([pd.NA] * row_count, dtype="Int64")
    else:
        values = list(source_rows)
        if len(values) != row_count:
            raise ValueError("Anzahl der Herkunftszeilen stimmt nicht mit der Datentabelle überein")
        result[PROVENANCE_SOURCE_ROW] = pd.Series(values, index=result.index, dtype="Int64")
    result[PROVENANCE_SOURCE_SHEET] = str(source_sheet or "")
    result[PROVENANCE_SOURCE_TABLE] = str(source_table or "")
    result[PROVENANCE_ARCHIVE_PATH] = str(archive_path or "")
    result[PROVENANCE_ARCHIVE_MEMBER] = str(archive_member or "")
    return result




def provenance_logical_type_overrides(columns: Iterable[Any]) -> dict[str, str]:
    """Return stable storage types for hidden source-coordinate columns."""
    result: dict[str, str] = {}
    for column in provenance_columns(columns):
        result[column] = "integer" if column.startswith(PROVENANCE_SOURCE_ROW) else "text"
    return result

def provenance_public_mapping(source_columns: Iterable[Any]) -> dict[str, str]:
    """Map hidden provenance columns to collision-free public diagnostic names."""
    raw = [str(column) for column in source_columns]
    used = {column.casefold() for column in visible_columns(raw)}
    result: dict[str, str] = {}
    for internal in provenance_columns(raw):
        if internal.startswith(BALANCE_INTERNAL_PREFIX):
            continue
        base = _public_name_for_internal(internal)
        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate.casefold())
        result[internal] = candidate
    return result


def provenance_public_columns(source_columns: Iterable[Any]) -> list[str]:
    return list(provenance_public_mapping(source_columns).values())


def expose_provenance_record(record: dict[str, Any], *, remove_internal: bool = True) -> dict[str, Any]:
    result = dict(record)
    mapping = provenance_public_mapping(result.keys())
    for internal, public in mapping.items():
        result[public] = result.get(internal)
        if remove_internal:
            result.pop(internal, None)
    return result
