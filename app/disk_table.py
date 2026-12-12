from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from numbers import Integral, Real
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from uuid import uuid4

import pandas as pd
import numpy as np

from .provenance import BALANCE_COLUMNS_ACTIVE, BALANCE_INTERNAL_PREFIX
from .sqlite_column_widening import widen_text_columns
from .consolidation_value_types import DistinctNonEmptyTypedCount, JoinUniqueTypedOrdered

from .core.types import (
    VALID_LOGICAL_TYPES,
    infer_frame_logical_types,
    integer_loses_float_precision,
    is_missing_scalar,
    merge_logical_types,
    normalize_logical_type,
    restore_series_type,
    sqlite_type_for,
)


_IDENTIFIER_RE = re.compile(r"[^A-Za-z0-9_]+")
_LOGICAL_TYPES_TABLE = "__reportflow_column_types"
_COLUMN_NAMES_TABLE = "__reportflow_column_names"
_DISPLAY_FORMATS_TABLE = "__reportflow_display_formats"
_SQLITE_ROW_IDENTIFIERS = frozenset({"rowid", "_rowid_", "oid"})


def _native_object_frame(frame: pd.DataFrame) -> pd.DataFrame:
    normalized = frame.copy()
    for column in normalized.columns:
        if pd.api.types.is_datetime64_any_dtype(normalized[column].dtype):
            if normalized[column].dt.nanosecond.fillna(0).ne(0).any():
                raise ValueError("Datumswerte mit Nanosekunden können nicht verlustfrei gespeichert werden")
            continue
        if normalized[column].dtype != object:
            continue
        values = []
        for value in normalized[column]:
            if isinstance(value, np.datetime64):
                if np.isnat(value):
                    value = pd.NaT
                else:
                    stamp = pd.Timestamp(value)
                    if stamp.nanosecond:
                        raise ValueError("NumPy-Datumswerte mit Nanosekunden können nicht verlustfrei gespeichert werden")
                    value = stamp.to_pydatetime()
            elif isinstance(value, pd.Timestamp):
                if value.nanosecond:
                    raise ValueError("Datumswerte mit Nanosekunden können nicht verlustfrei gespeichert werden")
                value = value.to_pydatetime()
            elif isinstance(value, np.timedelta64):
                raise ValueError("NumPy-Zeitintervalle können nicht als Ganzzahlen gespeichert werden")
            elif isinstance(value, np.generic):
                value = value.item()
                if isinstance(value, np.generic):
                    raise ValueError("Dieser NumPy-Zelltyp kann nicht verlustfrei gespeichert werden")
            values.append(value)
        # Series.map can itself round an integer/null pair through float.
        normalized[column] = pd.Series(values, index=normalized.index, dtype=object)
    return normalized


def _supported_text_value(value: Any) -> bool:
    return is_missing_scalar(value) or isinstance(value, (str, bool, Integral, Real, date, datetime))


def _has_inexact_integer(connection: sqlite3.Connection, table: str, column: str) -> bool:
    function = "__rf_inexact_" + uuid4().hex
    connection.create_function(function, 1, integer_loses_float_precision)
    try:
        cursor = connection.execute(
            f"SELECT 1 FROM {quote_identifier(table)} "
            f"WHERE typeof({quote_identifier(column)})='integer' "
            f"AND {quote_identifier(function)}({quote_identifier(column)}) LIMIT 1"
        )
        try:
            return cursor.fetchone() is not None
        finally:
            cursor.close()
    finally:
        connection.create_function(function, 1, None)


def _is_missing_scalar(value: Any) -> bool:
    return is_missing_scalar(value)


def _special_logical_types(frame: pd.DataFrame) -> dict[str, str]:
    return {column: kind for column, kind in infer_frame_logical_types(frame).items() if kind in VALID_LOGICAL_TYPES}


def _restore_frame_types(frame: pd.DataFrame, logical_types: dict[str, str] | None) -> pd.DataFrame:
    if not logical_types:
        return frame
    result = frame.copy()
    for column, logical_type in logical_types.items():
        if column in result.columns:
            result[column] = restore_series_type(result[column], logical_type)
    return result


def _read_sql_query(
    sql: str, connection: sqlite3.Connection, *, params: tuple[Any, ...] = (),
    chunksize: int | None = None,
) -> pd.DataFrame | Iterator[pd.DataFrame]:
    """Keep SQLite scalars exact until their declared logical types are restored."""
    cursor = connection.execute(sql, params)
    columns = [str(item[0]) for item in cursor.description or ()]

    def frame(rows: list[Any]) -> pd.DataFrame:
        # Normal inference rounds large integer/null pairs through float;
        # nullable inference also converts mixed SQLite values into strings.
        return pd.DataFrame(rows, columns=columns, dtype=object)

    if chunksize is None:
        try:
            return frame(cursor.fetchall())
        finally:
            cursor.close()

    def chunks() -> Iterator[pd.DataFrame]:
        try:
            rows = cursor.fetchmany(max(1, int(chunksize)))
            if not rows:
                yield frame([])
            while rows:
                yield frame(rows)
                rows = cursor.fetchmany(max(1, int(chunksize)))
        finally:
            cursor.close()

    return chunks()


def _non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


class _FirstNonEmpty:
    def __init__(self) -> None:
        self.value: Any = None
        self.order: tuple[int, int] | None = None

    def step(self, value: Any, source_order: Any, row_order: Any) -> None:
        if not _non_empty(value):
            return
        order = (int(source_order or 0), int(row_order or 0))
        if self.order is None or order < self.order:
            self.order = order
            self.value = value

    def finalize(self) -> Any:
        return self.value


class _LastNonEmpty:
    def __init__(self) -> None:
        self.value: Any = None
        self.order: tuple[int, int] | None = None

    def step(self, value: Any, source_order: Any, row_order: Any) -> None:
        if not _non_empty(value):
            return
        order = (int(source_order or 0), int(row_order or 0))
        if self.order is None or order > self.order:
            self.order = order
            self.value = value

    def finalize(self) -> Any:
        return self.value


class _JoinUniqueOrdered:
    def __init__(self) -> None:
        self.values: dict[str, tuple[tuple[int, int], str]] = {}
        self.separator = "\n"

    def step(self, value: Any, source_order: Any, row_order: Any, separator: Any) -> None:
        if not _non_empty(value):
            return
        if separator is not None:
            self.separator = str(separator)
        text = str(value)
        order = (int(source_order or 0), int(row_order or 0))
        previous = self.values.get(text)
        if previous is None or order < previous[0]:
            self.values[text] = (order, text)

    def finalize(self) -> Any:
        if not self.values:
            return None
        ordered = sorted(self.values.values(), key=lambda item: item[0])
        return self.separator.join(text for _order, text in ordered)


class _DistinctNonEmptyCount:
    def __init__(self) -> None:
        self.values: set[str] = set()

    def step(self, value: Any) -> None:
        if len(self.values) < 2 and _non_empty(value):
            self.values.add(str(value))

    def finalize(self) -> int:
        return len(self.values)


def quote_identifier(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def safe_table_name(value: str) -> str:
    base = _IDENTIFIER_RE.sub("_", str(value)).strip("_") or "table"
    if base[0].isdigit():
        base = "t_" + base
    return f"{base[:40]}_{uuid4().hex[:10]}"


@contextmanager
def _sqlite_connection(database_path: str | Path, *, timeout: float = 120) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(str(database_path), timeout=timeout)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


class ColumnNames(tuple[str, ...]):

    def tolist(self) -> list[str]:
        return list(self)


class _ILocAccessor:
    def __init__(self, ref: "DiskTableRef") -> None:
        self.ref = ref

    def __getitem__(self, key: Any) -> Any:
        with _sqlite_connection(self.ref.database_path) as connection:
            if isinstance(key, int):
                offset = key if key >= 0 else max(0, self.ref.row_count + key)
                frame = _read_sql_query(
                    f"SELECT * FROM {quote_identifier(self.ref.table_name)} LIMIT 1 OFFSET ?",
                    connection, params=(offset,),
                )
                if frame.empty:
                    raise IndexError("single positional indexer is out-of-bounds")
                frame.columns = [self.ref.logical_column(column) for column in frame.columns]
                if not BALANCE_COLUMNS_ACTIVE.get():
                    frame = frame.drop(columns=[c for c in frame if c.startswith(BALANCE_INTERNAL_PREFIX)])
                frame = _restore_frame_types(frame, self.ref.logical_types)
                return frame.astype(object).iloc[0]
            if isinstance(key, slice):
                start = 0 if key.start is None else int(key.start)
                stop = self.ref.row_count if key.stop is None else int(key.stop)
                limit = max(0, stop - start)
                frame = _read_sql_query(
                    f"SELECT * FROM {quote_identifier(self.ref.table_name)} LIMIT ? OFFSET ?",
                    connection, params=(limit, start),
                )
                frame.columns = [self.ref.logical_column(column) for column in frame.columns]
                if not BALANCE_COLUMNS_ACTIVE.get():
                    frame = frame.drop(columns=[c for c in frame if c.startswith(BALANCE_INTERNAL_PREFIX)])
                return _restore_frame_types(frame, self.ref.logical_types)
        raise TypeError("Unsupported iloc key")


@dataclass(frozen=True)
class DiskTableRef:
    database_path: str
    table_name: str
    physical_columns: ColumnNames
    row_count: int
    logical_types: dict[str, str] = field(default_factory=dict)
    column_aliases: dict[str, str] = field(default_factory=dict)
    display_formats: dict[str, str] = field(default_factory=dict)

    @property
    def columns(self) -> ColumnNames:
        return ColumnNames(tuple(
            self.column_aliases.get(column, column) for column in self.physical_columns
            if BALANCE_COLUMNS_ACTIVE.get() or not self.column_aliases.get(column, column).startswith(BALANCE_INTERNAL_PREFIX)
        ))

    def physical_column(self, logical_name: str) -> str:
        target = str(logical_name)
        for physical in self.physical_columns:
            if self.column_aliases.get(physical, physical) == target:
                return physical
        if target in self.physical_columns:
            return target
        raise KeyError(target)

    def logical_column(self, physical_name: str) -> str:
        return self.column_aliases.get(str(physical_name), str(physical_name))

    @property
    def path(self) -> Path:
        return Path(self.database_path)

    def __len__(self) -> int:
        return self.row_count

    @property
    def empty(self) -> bool:
        return self.row_count == 0

    @property
    def iloc(self) -> _ILocAccessor:
        return _ILocAccessor(self)

    def head(self, limit: int = 5) -> pd.DataFrame:
        with _sqlite_connection(self.database_path) as connection:
            frame = _read_sql_query(
                f"SELECT * FROM {quote_identifier(self.table_name)} LIMIT ?",
                connection, params=(max(0, int(limit)),),
            )
        frame.columns = [self.logical_column(column) for column in frame.columns]
        if not BALANCE_COLUMNS_ACTIVE.get():
            frame = frame.drop(columns=[c for c in frame if c.startswith(BALANCE_INTERNAL_PREFIX)])
        return _restore_frame_types(frame, self.logical_types)

    def __getitem__(self, key: Any) -> Any:
        with _sqlite_connection(self.database_path) as connection:
            if isinstance(key, str):
                physical = self.physical_column(key)
                frame = _read_sql_query(
                    f"SELECT {quote_identifier(physical)} FROM {quote_identifier(self.table_name)}", connection
                )
                frame.columns = [key]
                frame = _restore_frame_types(frame, self.logical_types)
                return frame[key]
            if isinstance(key, (list, tuple)):
                columns = [str(value) for value in key]
                physical = [self.physical_column(value) for value in columns]
                selected = ", ".join(quote_identifier(value) for value in physical)
                frame = _read_sql_query(
                    f"SELECT {selected} FROM {quote_identifier(self.table_name)}", connection
                )
                frame.columns = columns
                return _restore_frame_types(frame, self.logical_types)
        raise TypeError("Unsupported table key")

    def equals(self, other: Any) -> bool:
        with _sqlite_connection(self.database_path) as connection:
            frame = _read_sql_query(f"SELECT * FROM {quote_identifier(self.table_name)}", connection)
        frame.columns = [self.logical_column(column) for column in frame.columns]
        frame = _restore_frame_types(frame, self.logical_types)
        return frame.equals(other)


class RunTableStore:

    def __init__(self, database_path: str | Path, *, chunk_size: int = 5000) -> None:
        self.database_path = Path(database_path).resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.chunk_size = max(100, int(chunk_size))
        self._open_connections: list[sqlite3.Connection] = []
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA temp_store=FILE")
            connection.execute("PRAGMA cache_size=-8192")
            connection.execute(
                f"CREATE TABLE IF NOT EXISTS {quote_identifier(_LOGICAL_TYPES_TABLE)} ("
                "table_name TEXT NOT NULL, column_name TEXT NOT NULL, logical_type TEXT NOT NULL, "
                "PRIMARY KEY (table_name, column_name))"
            )
            connection.execute(
                f"CREATE TABLE IF NOT EXISTS {quote_identifier(_COLUMN_NAMES_TABLE)} ("
                "table_name TEXT NOT NULL, physical_name TEXT NOT NULL, logical_name TEXT NOT NULL, ordinal INTEGER NOT NULL, "
                "PRIMARY KEY (table_name, physical_name))"
            )
            connection.execute(
                f"CREATE TABLE IF NOT EXISTS {quote_identifier(_DISPLAY_FORMATS_TABLE)} ("
                "table_name TEXT NOT NULL, column_name TEXT NOT NULL, display_format TEXT NOT NULL, "
                "PRIMARY KEY (table_name, column_name))"
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(str(self.database_path), timeout=120)
        self._open_connections.append(connection)
        try:
            connection.execute("PRAGMA temp_store=FILE")
            connection.execute("PRAGMA cache_size=-8192")
            connection.create_function("JOIN_KEY_TEXT", 1, lambda value: None if value is None else str(value), deterministic=True)
            connection.create_function("VALUE_NON_EMPTY", 1, _non_empty, deterministic=True)
            connection.create_function("CASEFOLD", 1, lambda value: "" if value is None else str(value).casefold())
            connection.create_function("UPPER_UNICODE", 1, lambda value: "" if value is None else str(value).upper())
            connection.create_function(
                "STRIP_LEADING_ZEROS",
                1,
                lambda value: (
                    ""
                    if value is None or str(value) == ""
                    else (str(value).lstrip("0") or "0")
                ),
            )
            connection.create_function("DIGITS_ONLY", 1, lambda value: "".join(ch for ch in str("" if value is None else value) if ch.isdigit()))
            connection.create_aggregate("FIRST_NON_EMPTY", 3, _FirstNonEmpty)
            connection.create_aggregate("LAST_NON_EMPTY", 3, _LastNonEmpty)
            connection.create_aggregate("JOIN_UNIQUE_ORDERED", 4, _JoinUniqueOrdered)
            connection.create_aggregate("DISTINCT_NON_EMPTY_COUNT", 1, _DistinctNonEmptyCount)
            connection.create_aggregate("DISTINCT_NON_EMPTY_TYPED_COUNT", 2, DistinctNonEmptyTypedCount)
            connection.create_aggregate("JOIN_UNIQUE_TYPED_ORDERED", 5, JoinUniqueTypedOrdered)
            yield connection
            try:
                connection.commit()
            except sqlite3.ProgrammingError as exc:
                if "closed" not in str(exc).lower():
                    raise
        except Exception:
            try:
                connection.rollback()
            except sqlite3.ProgrammingError as rollback_exc:
                if "closed" not in str(rollback_exc).lower():
                    raise
            raise
        finally:
            try:
                connection.close()
            except sqlite3.ProgrammingError:
                pass
            finally:
                try:
                    self._open_connections.remove(connection)
                except ValueError:
                    pass

    def compact_if_worthwhile(
        self, *, minimum_free_bytes: int = 256 * 1024 * 1024, minimum_free_ratio: float = 0.30
    ) -> tuple[bool, int, int]:
        """Compact a large cache only when temporary tables left substantial free space."""
        try:
            before_size = self.database_path.stat().st_size if self.database_path.exists() else 0
        except OSError:
            before_size = 0
        with self.connect() as connection:
            page_count = int(connection.execute("PRAGMA page_count").fetchone()[0])
            free_pages = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
            page_size = int(connection.execute("PRAGMA page_size").fetchone()[0])
        free_bytes = free_pages * page_size
        ratio = (free_pages / page_count) if page_count else 0.0
        if free_bytes < max(0, int(minimum_free_bytes)) or ratio < max(0.0, float(minimum_free_ratio)):
            return False, before_size, before_size
        # VACUUM preserves all user-visible tables/checkpoints but removes pages that
        # belonged only to already dropped stage tables.
        with self.connect() as connection:
            connection.execute("VACUUM")
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        try:
            after_size = self.database_path.stat().st_size
        except OSError:
            after_size = before_size
        return True, before_size, after_size

    def close(self) -> None:
        for connection in list(self._open_connections):
            try:
                connection.close()
            except sqlite3.Error:
                pass
            finally:
                try:
                    self._open_connections.remove(connection)
                except ValueError:
                    pass

    @staticmethod
    def _sqlite_type_for(logical_type: str) -> str:
        return sqlite_type_for(logical_type)

    def _set_logical_types(self, connection: sqlite3.Connection, table_name: str, logical_types: dict[str, str]) -> None:
        rows = []
        for column, logical_type in (logical_types or {}).items():
            kind = normalize_logical_type(logical_type)
            if kind in VALID_LOGICAL_TYPES:
                rows.append((str(table_name), str(column), kind))
        if rows:
            connection.executemany(
                f"INSERT OR REPLACE INTO {quote_identifier(_LOGICAL_TYPES_TABLE)} "
                "(table_name, column_name, logical_type) VALUES (?, ?, ?)",
                rows,
            )

    def _set_display_formats(self, connection: sqlite3.Connection, table_name: str, display_formats: dict[str, str]) -> None:
        rows = [
            (str(table_name), str(column), str(display_format))
            for column, display_format in (display_formats or {}).items()
            if str(column) and str(display_format).strip()
        ]
        if rows:
            connection.executemany(
                f"INSERT OR REPLACE INTO {quote_identifier(_DISPLAY_FORMATS_TABLE)} "
                "(table_name, column_name, display_format) VALUES (?, ?, ?)",
                rows,
            )

    def display_formats(self, table_name: str) -> dict[str, str]:
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT column_name, display_format FROM {quote_identifier(_DISPLAY_FORMATS_TABLE)} WHERE table_name = ?",
                (str(table_name),),
            ).fetchall()
        return {str(column): str(display_format) for column, display_format in rows}

    def _column_aliases(self, table_name: str) -> dict[str, str]:
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT physical_name, logical_name FROM {quote_identifier(_COLUMN_NAMES_TABLE)} "
                "WHERE table_name = ? ORDER BY ordinal",
                (str(table_name),),
            ).fetchall()
        return {str(physical): str(logical) for physical, logical in rows}

    def _set_column_aliases(
        self, connection: sqlite3.Connection, table_name: str, physical_columns: Iterable[str], logical_columns: Iterable[str]
    ) -> None:
        connection.execute(
            f"DELETE FROM {quote_identifier(_COLUMN_NAMES_TABLE)} WHERE table_name = ?",
            (str(table_name),),
        )
        rows = [
            (str(table_name), str(physical), str(logical), int(ordinal))
            for ordinal, (physical, logical) in enumerate(zip(physical_columns, logical_columns))
        ]
        if rows:
            connection.executemany(
                f"INSERT INTO {quote_identifier(_COLUMN_NAMES_TABLE)} "
                "(table_name, physical_name, logical_name, ordinal) VALUES (?, ?, ?, ?)",
                rows,
            )

    @staticmethod
    def _next_physical_name(logical: str, used_casefold: set[str], ordinal: int) -> str:
        candidate = str(logical)
        if candidate.casefold() not in used_casefold and candidate.casefold() not in _SQLITE_ROW_IDENTIFIERS:
            return candidate
        counter = max(2, int(ordinal) + 1)
        while True:
            candidate = f"__rf_col_{counter}"
            if candidate.casefold() not in used_casefold:
                return candidate
            counter += 1

    def physical_column(self, ref: DiskTableRef, logical_name: str) -> str:
        return ref.physical_column(logical_name)

    def logical_types(self, table_name: str) -> dict[str, str]:
        result: dict[str, str] = {}
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT column_name, logical_type FROM {quote_identifier(_LOGICAL_TYPES_TABLE)} WHERE table_name = ?",
                (str(table_name),),
            ).fetchall()
            for column, logical_type in rows:
                result[str(column)] = str(logical_type)
            pragma_rows = connection.execute(f"PRAGMA table_info({quote_identifier(table_name)})").fetchall()
        aliases = self._column_aliases(table_name)
        for row in pragma_rows:
            physical = str(row[1])
            column = aliases.get(physical, physical)
            declared = str(row[2] or "").upper()
            if column in result:
                continue
            if "TIMESTAMP" in declared or "DATETIME" in declared:
                result[column] = "datetime"
            elif declared == "DATE":
                result[column] = "date"
            elif "BOOL" in declared:
                result[column] = "boolean"
        return result

    def new_name(self, label: str) -> str:
        return safe_table_name(label)

    def physical_columns(self, table_name: str) -> list[str]:
        with self.connect() as connection:
            rows = connection.execute(f"PRAGMA table_info({quote_identifier(table_name)})").fetchall()
        return [str(row[1]) for row in rows]

    def count(self, table_name: str) -> int:
        with self.connect() as connection:
            row = connection.execute(f"SELECT COUNT(*) FROM {quote_identifier(table_name)}").fetchone()
        return int(row[0] if row else 0)

    def ref(self, table_name: str) -> DiskTableRef:
        physical = self.physical_columns(table_name)
        aliases = self._column_aliases(table_name)
        return DiskTableRef(
            str(self.database_path),
            table_name,
            ColumnNames(physical),
            self.count(table_name),
            self.logical_types(table_name),
            aliases,
            self.display_formats(table_name),
        )

    def drop(self, table_name: str) -> None:
        with self.connect() as connection:
            connection.execute(f"DROP TABLE IF EXISTS {quote_identifier(table_name)}")
            connection.execute(
                f"DELETE FROM {quote_identifier(_LOGICAL_TYPES_TABLE)} WHERE table_name = ?",
                (str(table_name),),
            )
            connection.execute(
                f"DELETE FROM {quote_identifier(_COLUMN_NAMES_TABLE)} WHERE table_name = ?",
                (str(table_name),),
            )
            connection.execute(
                f"DELETE FROM {quote_identifier(_DISPLAY_FORMATS_TABLE)} WHERE table_name = ?",
                (str(table_name),),
            )

    def append_frame(
        self, table_name: str, frame: pd.DataFrame, *, create: bool = False, new_column_fill: Any = None,
        logical_types: dict[str, str] | None = None,
        display_formats: dict[str, str] | None = None,
    ) -> None:
        normalized = _native_object_frame(frame)
        logical_columns = [str(column) for column in normalized.columns]
        normalized.columns = logical_columns
        provided_types = {
            str(key): normalize_logical_type(value)
            for key, value in (logical_types or {}).items()
            if normalize_logical_type(value)
        }
        if logical_columns and all(column in provided_types for column in logical_columns):
            detected_types = dict(provided_types)
        else:
            detected_types = _special_logical_types(normalized)
            detected_types.update(provided_types)

        with self.connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
            ).fetchone() is not None
            if not connection.in_transaction:
                connection.execute("BEGIN")
            aliases_changed = bool(create or not exists)
            existing_types: dict[str, str] = {}
            if create or not exists:
                connection.execute(f"DROP TABLE IF EXISTS {quote_identifier(table_name)}")
                connection.execute(
                    f"DELETE FROM {quote_identifier(_LOGICAL_TYPES_TABLE)} WHERE table_name = ?",
                    (str(table_name),),
                )
                connection.execute(
                    f"DELETE FROM {quote_identifier(_COLUMN_NAMES_TABLE)} WHERE table_name = ?",
                    (str(table_name),),
                )
                connection.execute(
                    f"DELETE FROM {quote_identifier(_DISPLAY_FORMATS_TABLE)} WHERE table_name = ?",
                    (str(table_name),),
                )
                existing_aliases: dict[str, str] = {}
                physical_columns: list[str] = []
            else:
                physical_columns = [str(row[1]) for row in connection.execute(
                    f"PRAGMA table_info({quote_identifier(table_name)})"
                ).fetchall()]
                rows = connection.execute(
                    f"SELECT physical_name, logical_name FROM {quote_identifier(_COLUMN_NAMES_TABLE)} "
                    "WHERE table_name = ? ORDER BY ordinal",
                    (str(table_name),),
                ).fetchall()
                existing_aliases = {str(physical): str(logical) for physical, logical in rows}
                for physical in physical_columns:
                    if physical not in existing_aliases:
                        existing_aliases[physical] = physical
                        aliases_changed = True
                existing_type_rows = connection.execute(
                    f"SELECT column_name, logical_type FROM {quote_identifier(_LOGICAL_TYPES_TABLE)} WHERE table_name = ?",
                    (str(table_name),),
                ).fetchall()
                existing_types = {str(column): str(kind) for column, kind in existing_type_rows}
                physical_by_logical = {logical: physical for physical, logical in existing_aliases.items()}
                for column, kind in detected_types.items():
                    if column in existing_types or column not in physical_by_logical:
                        continue
                    physical = physical_by_logical[column]
                    has_binary = connection.execute(
                        f"SELECT 1 FROM {quote_identifier(table_name)} "
                        f"WHERE typeof({quote_identifier(physical)})='blob' LIMIT 1"
                    ).fetchone()
                    if has_binary:
                        raise ValueError("Eine binäre Spalte kann nicht sicher in einen anderen Datentyp erweitert werden")
                for column in set(existing_types) | set(detected_types):
                    merged = merge_logical_types([existing_types.get(column), detected_types.get(column)])
                    if merged == "float" and provided_types.get(column) != "float":
                        incoming_inexact = column in normalized.columns and any(
                            integer_loses_float_precision(value) for value in normalized[column]
                        )
                        existing_inexact = existing_types.get(column) == "integer" and _has_inexact_integer(
                            connection, table_name, physical_by_logical[column],
                        )
                        if incoming_inexact or existing_inexact:
                            merged = "text"
                    if merged:
                        detected_types[column] = merged

            logical_to_physical = {logical: physical for physical, logical in existing_aliases.items()}
            used_casefold = {physical.casefold() for physical in physical_columns}
            for ordinal, logical in enumerate(logical_columns, start=len(physical_columns)):
                if logical in logical_to_physical:
                    continue
                physical = self._next_physical_name(logical, used_casefold, ordinal)
                logical_to_physical[logical] = physical
                existing_aliases[physical] = logical
                physical_columns.append(physical)
                used_casefold.add(physical.casefold())
                aliases_changed = True

            for column in logical_columns:
                kind = normalize_logical_type(detected_types.get(column, ""))
                if kind and normalized[column].dtype == object and not all(
                    _supported_text_value(value) for value in normalized[column]
                ):
                    raise ValueError("Binäre oder nicht unterstützte Zelltypen können nicht sicher mit typisierten Werten gemischt werden")
                if kind == "text":
                    normalized[column] = normalized[column].astype("string")

            if exists and not create:
                widen_text_columns(connection, table_name, {
                    logical_to_physical.get(column, column): existing_types.get(column, "")
                    for column, kind in detected_types.items() if kind == "text"
                })

            physical_frame = normalized.rename(columns=logical_to_physical)
            physical_types = {logical_to_physical.get(column, column): kind for column, kind in detected_types.items()}
            sqlite_dtypes = {
                column: self._sqlite_type_for(kind)
                for column, kind in physical_types.items()
                if self._sqlite_type_for(kind)
            }

            if create or not exists:
                physical_frame.head(0).to_sql(
                    table_name, connection, if_exists="replace", index=False, dtype=sqlite_dtypes or None
                )
            else:
                actual_physical = [str(row[1]) for row in connection.execute(
                    f"PRAGMA table_info({quote_identifier(table_name)})"
                ).fetchall()]
                for physical in physical_columns:
                    if physical not in actual_physical:
                        logical = existing_aliases.get(physical, physical)
                        declared_type = self._sqlite_type_for(detected_types.get(logical, ""))
                        type_sql = f" {declared_type}" if declared_type else ""
                        connection.execute(
                            f"ALTER TABLE {quote_identifier(table_name)} ADD COLUMN {quote_identifier(physical)}{type_sql}"
                        )
                        if new_column_fill is not None:
                            connection.execute(
                                f"UPDATE {quote_identifier(table_name)} SET {quote_identifier(physical)} = ? "
                                f"WHERE {quote_identifier(physical)} IS NULL",
                                (new_column_fill,),
                            )
                        actual_physical.append(physical)

            actual_physical = [str(row[1]) for row in connection.execute(
                f"PRAGMA table_info({quote_identifier(table_name)})"
            ).fetchall()]
            for physical in actual_physical:
                if physical not in physical_frame.columns:
                    physical_frame[physical] = None
            physical_frame = physical_frame[actual_physical]
            ordered_logical = [existing_aliases.get(physical, physical) for physical in actual_physical]
            if aliases_changed:
                self._set_column_aliases(connection, table_name, actual_physical, ordered_logical)
            changed_types = {
                column: kind for column, kind in detected_types.items()
                if normalize_logical_type(existing_types.get(column, "")) != normalize_logical_type(kind)
            }
            if changed_types:
                self._set_logical_types(connection, table_name, changed_types)
            if display_formats:
                self._set_display_formats(connection, table_name, display_formats)
            if len(physical_frame):
                physical_frame.to_sql(table_name, connection, if_exists="append", index=False, chunksize=1000)

    def from_frame(self, frame: pd.DataFrame, label: str) -> DiskTableRef:
        table_name = self.new_name(label)
        self.append_frame(table_name, frame, create=True)
        return self.ref(table_name)


    def iter_chunks(
        self,
        ref: DiskTableRef,
        *,
        columns: Iterable[str] | None = None,
        chunk_size: int | None = None,
        where: str = "",
        params: tuple[Any, ...] = (),
        order_by: str = "",
    ) -> Iterator[pd.DataFrame]:
        selected_logical = [str(value) for value in (columns or ref.columns)]
        selected_physical = [ref.physical_column(column) for column in selected_logical]
        select_sql = ", ".join(quote_identifier(column) for column in selected_physical) or "*"
        sql = f"SELECT {select_sql} FROM {quote_identifier(ref.table_name)}"
        if where:
            sql += " WHERE " + where
        if order_by:
            sql += " ORDER BY " + order_by
        size = max(1, int(chunk_size or self.chunk_size))
        with self.connect() as connection:
            for chunk in _read_sql_query(sql, connection, params=params, chunksize=size):
                chunk.columns = selected_logical
                yield _restore_frame_types(chunk, ref.logical_types)

    def head(self, ref: DiskTableRef, limit: int = 100) -> pd.DataFrame:
        sql = f"SELECT * FROM {quote_identifier(ref.table_name)} LIMIT ?"
        with self.connect() as connection:
            frame = _read_sql_query(sql, connection, params=(max(1, int(limit)),))
        frame.columns = [ref.logical_column(column) for column in frame.columns]
        return _restore_frame_types(frame, ref.logical_types)

    def adopt_table(
        self, source: DiskTableRef, label: str, *, logical_columns: Iterable[str],
        logical_types: dict[str, str], check_cancelled: Callable[[], None] | None = None,
    ) -> DiskTableRef:
        from .table_adoption import adopt_table
        return adopt_table(self, source, label, logical_columns=logical_columns,
                           logical_types=logical_types, check_cancelled=check_cancelled)

    def create_as_select(
        self, label: str, select_sql: str, params: tuple[Any, ...] = (), *,
        logical_types: dict[str, str] | None = None, logical_columns: Iterable[str] | None = None,
        display_formats: dict[str, str] | None = None,
        check_cancelled: Callable[[], None] | None = None,
    ) -> DiskTableRef:
        table_name = self.new_name(label)
        interrupted: list[BaseException] = []

        def check() -> int:
            try:
                if check_cancelled is not None:
                    check_cancelled()
            except BaseException as exc:
                interrupted.append(exc)
                return 1
            return 0

        with self.connect() as connection:
            if check_cancelled is not None:
                check_cancelled()
                connection.set_progress_handler(check, 10000)
            try:
                # Include the new table and all its metadata in one transaction.
                # An interrupted finalization must not leave a partial output.
                connection.execute("BEGIN")
                connection.execute(
                    f"CREATE TABLE {quote_identifier(table_name)} AS {select_sql}", params
                )
                physical = [str(row[1]) for row in connection.execute(
                    f"PRAGMA table_info({quote_identifier(table_name)})"
                ).fetchall()]
                requested = [str(value) for value in (logical_columns or [])]
                logical = requested if requested and len(requested) == len(physical) else list(physical)
                used = {column.casefold() for column in physical}
                for ordinal, column in enumerate(physical):
                    if column.casefold() not in _SQLITE_ROW_IDENTIFIERS:
                        continue
                    replacement = self._next_physical_name(column, used, ordinal)
                    connection.execute(
                        f"ALTER TABLE {quote_identifier(table_name)} "
                        f"RENAME COLUMN {quote_identifier(column)} TO {quote_identifier(replacement)}"
                    )
                    physical[ordinal] = replacement
                    used.add(replacement.casefold())
                self._set_column_aliases(connection, table_name, physical, logical)
                self._set_logical_types(connection, table_name, logical_types or {})
                self._set_display_formats(connection, table_name, display_formats or {})
                if check_cancelled is not None:
                    check_cancelled()
            except sqlite3.Error:
                if interrupted:
                    raise interrupted[0]
                raise
            finally:
                connection.set_progress_handler(None, 0)
        return self.ref(table_name)

    def create_index(self, ref: DiskTableRef, columns: Iterable[str], label: str = "idx") -> None:
        logical_columns = [str(column) for column in columns]
        if not logical_columns:
            return
        physical_columns = [ref.physical_column(column) for column in logical_columns]
        index_name = safe_table_name(label)
        quoted = ", ".join(quote_identifier(column) for column in physical_columns)
        with self.connect() as connection:
            connection.execute(
                f"CREATE INDEX IF NOT EXISTS {quote_identifier(index_name)} "
                f"ON {quote_identifier(ref.table_name)} ({quoted})"
            )

    def copy(self, ref: DiskTableRef, label: str) -> DiskTableRef:
        return self.create_as_select(
            label, f"SELECT * FROM {quote_identifier(ref.table_name)}", logical_types=ref.logical_types,
            logical_columns=list(ref.columns), display_formats=ref.display_formats,
        )

