"""Publish an exclusively owned physical table without copying its rows."""
from __future__ import annotations

import sqlite3
from typing import Any, Callable, Iterable

from .core.types import VALID_LOGICAL_TYPES, normalize_logical_type
from .core.diagnostics import log_ignored_exception
from .disk_table import (
    ColumnNames, DiskTableRef, _COLUMN_NAMES_TABLE, _DISPLAY_FORMATS_TABLE,
    _LOGICAL_TYPES_TABLE, _SQLITE_ROW_IDENTIFIERS, quote_identifier,
)


def adopt_table(
    store: Any, source: DiskTableRef, label: str, *,
    logical_columns: Iterable[str], logical_types: dict[str, str],
    check_cancelled: Callable[[], None] | None = None,
) -> DiskTableRef:
    """Transfer a private table to its final name and logical schema atomically.

    All physical columns, their order, values and rowids are retained. The
    caller must own the source exclusively: other references to its previous
    table name cease to be usable after this transfer. No SELECT of row values,
    INSERT of row values, table rebuild or VIEW is used.
    """
    if str(store.database_path) != source.database_path:
        raise ValueError("Die Tabelle gehört zu einem anderen Zwischenspeicher")
    logical = [str(value) for value in logical_columns]
    physical = list(source.physical_columns)
    if not physical or len(logical) != len(physical) or len(set(logical)) != len(logical):
        raise ValueError("Die vollständige Spaltenzuordnung der Tabelle ist ungültig")
    if any(name.casefold() in _SQLITE_ROW_IDENTIFIERS for name in physical):
        raise ValueError("Die Tabelle muss eine unverdeckte SQLite-Zeilenkennung besitzen")
    types = {str(name): normalize_logical_type(kind) for name, kind in logical_types.items()}
    if set(types) != set(logical) or any(kind not in VALID_LOGICAL_TYPES for kind in types.values()):
        raise ValueError("Die Datentypen der Tabelle sind unvollständig oder ungültig")
    table_name = store.new_name(label)
    interrupted: list[BaseException] = []

    def check() -> None:
        if check_cancelled is not None:
            check_cancelled()

    def progress() -> int:
        try:
            check()
            return 0
        except BaseException as exc:
            interrupted.append(exc)
            return 1

    old_logical = [source.logical_column(name) for name in physical]
    formats = {new: source.display_formats[old]
               for old, new in zip(old_logical, logical) if old in source.display_formats}
    renamed = False
    try:
        with store.connect() as connection:
            check()
            connection.execute("BEGIN")
            if check_cancelled is not None:
                connection.set_progress_handler(progress, 10000)
            try:
                actual = [str(row[1]) for row in connection.execute(
                    f"PRAGMA table_info({quote_identifier(source.table_name)})"
                ).fetchall()]
                if actual != physical:
                    raise ValueError("Die Quelltabelle wurde vor der Übernahme geändert")
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table_name,)).fetchone():
                    raise ValueError("Die Zieltabelle für die Übernahme ist bereits vorhanden")
                check()
                connection.execute(
                    f"ALTER TABLE {quote_identifier(source.table_name)} RENAME TO {quote_identifier(table_name)}"
                )
                renamed = True
                check()
                for metadata in (_COLUMN_NAMES_TABLE, _LOGICAL_TYPES_TABLE, _DISPLAY_FORMATS_TABLE):
                    connection.execute(f"DELETE FROM {quote_identifier(metadata)} WHERE table_name IN (?, ?)",
                                       (source.table_name, table_name))
                store._set_column_aliases(connection, table_name, physical, logical)
                store._set_logical_types(connection, table_name, types)
                store._set_display_formats(connection, table_name, formats)
                candidate = DiskTableRef(str(store.database_path), table_name, ColumnNames(physical), source.row_count,
                                         types, dict(zip(physical, logical)), formats)
                check()
            except BaseException:
                # Also roll back cancellation derived directly from BaseException.
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
                if interrupted:
                    raise interrupted[0]
                raise
            finally:
                try:
                    connection.set_progress_handler(None, 0)
                except sqlite3.ProgrammingError as exc:
                    if "closed" not in str(exc).lower():
                        raise
    except BaseException:
        # A connection close can fail after its commit. The caller has not
        # received a reference yet, so remove our uniquely owned target too.
        if renamed:
            try:
                store.drop(table_name)
            except Exception as cleanup_error:
                log_ignored_exception("Bereinigung der übernommenen Tabelle fehlgeschlagen", cleanup_error)
        raise
    return candidate
