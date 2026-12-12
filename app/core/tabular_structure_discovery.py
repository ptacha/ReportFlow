"""Qt-free Excel/MDB schema readers for the supervised structure process.

Only these worker functions probe source paths. Excel's legacy 50/100 row
budgets count sampled data rows, not header rows; the separate counters make
the additional protected-name header pass explicit.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from time import monotonic
from typing import Any, Callable

import pandas as pd

from app.columns import normalize_column_names, protect_source_column_names
from app.excel_snapshot import excel_engine_for_name
from app.source_text import source_frame_as_text

Progress = Callable[[dict[str, Any]], None]
_EXCEL_SAMPLE_FILES = 1
_EXCEL_SAMPLE_SHEETS = 25
_EXCEL_SAMPLE_ROWS = 100
_EXCEL_SINGLE_ROWS = 50
_READ_CHUNK_BYTES = 1024 * 1024


class _Reporter:
    def __init__(self, callback: Progress | None) -> None:
        self.callback = callback
        self.state: dict[str, Any] = {
            "phase": "start", "path": "", "files": 0, "folders": 0,
            "records": 0, "sheets": 0, "tables": 0, "column_count": 0,
            "header_rows": 0, "metadata_records": 0, "bytes_read": 0,
            "work_units": 0,
        }

    def emit(self, phase: str, path: Any, **counts: Any) -> None:
        self.state.update(counts)
        self.state.update(phase=phase, path=str(path))
        if self.callback is not None:
            self.callback(dict(self.state))


def _source_path(snapshot: dict[str, Any], settings: dict[str, Any]) -> Path:
    # Joining is lexical: network stat/resolve must happen in this worker only.
    path = Path(str(settings.get("file", ""))).expanduser()
    return path if path.is_absolute() else Path(str(snapshot.get("base_directory", "."))) / path


def _preview(frame: pd.DataFrame) -> dict[str, Any]:
    text = source_frame_as_text(frame)
    return {
        "columns": [str(column) for column in text.columns],
        "rows": [[None if pd.isna(value) else str(value) for value in row]
                 for row in text.itertuples(index=False, name=None)],
    }


def _finish(result: dict[str, Any], reporter: _Reporter, error: Exception | None = None) -> dict[str, Any]:
    for key in ("files", "folders", "records", "sheets", "tables", "column_count",
                "header_rows", "metadata_records", "bytes_read", "work_units"):
        result[key] = reporter.state[key]
    result["source_records_read"] = result["records"] + result["header_rows"] + result["metadata_records"]
    if error is not None:
        result.update(status="error", message=str(error), errors=[str(error)])
        # Never return cached/stale columns as a successful result after failure.
        result["columns"] = []
        result["raw_columns"] = []
        result["preview"] = {"columns": [], "rows": []}
    else:
        result.update(status="ok", errors=[])
    return result


class _ProgressBytesIO(BytesIO):
    """Expose real parser reads as work, without clock-only heartbeat events."""
    def __init__(self, data: bytes, reporter: _Reporter, path: Path) -> None:
        super().__init__(data)
        self._reporter = reporter
        self._path = path
        self._work = 0
        self._reported_work = 0
        self._reported_at = monotonic()

    def read(self, size: int = -1) -> bytes:
        value = super().read(size)
        self._work += len(value)
        now = monotonic()
        if self._work - self._reported_work >= 65536 or (value and now - self._reported_at >= .25):
            self._reporter.emit("read_bytes", self._path, work_units=self._work)
            self._reported_work, self._reported_at = self._work, now
        return value


def _excel_bytes(path: Path, reporter: _Reporter) -> bytes:
    reporter.emit("file_open", path, files=1)
    parts: list[bytes] = []
    try:
        with path.open("rb") as handle:
            while True:
                reporter.emit("read_bytes", path)
                block = handle.read(_READ_CHUNK_BYTES)
                if not block:
                    break
                parts.append(block)
                reporter.emit("read_bytes", path, bytes_read=reporter.state["bytes_read"] + len(block))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Excel-Quelldatei ist nicht mehr verfügbar: {path}") from exc
    return b"".join(parts)


def _sheet_limits(names: list[str]) -> list[tuple[str, int]]:
    count = min(len(names), _EXCEL_SAMPLE_SHEETS, _EXCEL_SAMPLE_ROWS)
    if not count:
        return []
    if len(names) <= count:
        selected = names
    elif count == 1:
        selected = names[:1]
    else:
        selected = [names[index] for index in sorted({
            round(position * (len(names) - 1) / (count - 1)) for position in range(count)
        })]
    per_sheet, remainder = divmod(_EXCEL_SAMPLE_ROWS, len(selected))
    return [(name, per_sheet + (index < remainder)) for index, name in enumerate(selected)]


def _select_sheet(requested: Any, names: list[str], *, known_sheet_names=()) -> str:
    # Share exact-name/default/legacy-index handling with the actual import.
    # An unavailable explicit name must not silently preview another sheet.
    from app.tasks.excel_input_runtime import _require_excel_sheet_name
    return _require_excel_sheet_name(names, requested, known_sheet_names=known_sheet_names)


def _read_sheet(snapshot: Any, name: str, *, no_header: bool, names: list[str],
                limit: int, reporter: _Reporter, path: Path, metadata_only: bool = False) -> pd.DataFrame:
    """Match read_excel_source_frame while counting actual consumed source rows."""
    reporter.emit("sheet_read", path, sheet=name)
    if snapshot.engine == "openpyxl":
        rows = iter(snapshot.book[name].iter_rows(values_only=True))
    elif snapshot.engine == "xlrd":
        from app.tasks.excel_input_runtime import _read_xls_row_values
        sheet = snapshot.book.sheet_by_name(name)
        rows = (_read_xls_row_values(sheet, index, snapshot.book) for index in range(sheet.nrows))
    else:
        raise ValueError(f"Nicht unterstützter Excel-Leser: {snapshot.engine}")
    try:
        columns = list(names) if no_header else []
        if not no_header:
            header = next(rows, None)
            if header is not None:
                columns = list(header)
                reporter.emit("sheet_read", path, header_rows=reporter.state["header_rows"] + 1)
        values: list[list[Any]] = []
        counter = "metadata_records" if metadata_only else "records"
        for _index in range(max(0, int(limit))):
            row = next(rows, None)
            if row is None:
                break
            values.append(list(row))
            reporter.emit("sheet_read", path, **{counter: reporter.state[counter] + 1})
        # Formatting may create trailing blank source rows. Keep internal blanks.
        while values and all(value is None or value == "" for value in values[-1]):
            values.pop()
        width = max([len(columns), *(len(row) for row in values)], default=0)
        if no_header and not names:
            columns = list(range(width))
        else:
            columns.extend([None] * (width - len(columns)))
        for row in values:
            row.extend([None] * (width - len(row)))
        return pd.DataFrame(values, columns=columns, dtype=object)
    finally:
        close = getattr(rows, "close", None)
        if callable(close):
            close()


def discover_excel_structure(snapshot: dict[str, Any], report_progress: Progress | None = None) -> dict[str, Any]:
    settings = dict(snapshot.get("settings") or {})
    reporter = _Reporter(report_progress)
    all_sheets = bool(settings.get("all_sheets", False))
    result: dict[str, Any] = {
        "columns": [], "raw_columns": [], "sheet_names": [], "selected_sheet": "",
        "all_sheets": all_sheets, "automatic_columns": [], "sampled_sheets": [],
        "additional_header_pass_sheets": [], "preview": {"columns": [], "rows": []},
        "max_files": _EXCEL_SAMPLE_FILES,
        "max_sheets": _EXCEL_SAMPLE_SHEETS if all_sheets else 1,
        "max_records": _EXCEL_SAMPLE_ROWS if all_sheets else _EXCEL_SINGLE_ROWS,
        "record_count_semantics": "sampled data rows; headers and additional metadata rows excluded",
    }
    try:
        if not str(settings.get("file", "")).strip():
            raise ValueError("Excel-Quelldatei auswählen")
        path = _source_path(snapshot, settings)
        engine = excel_engine_for_name(path)
        data = _excel_bytes(path, reporter)
        reporter.emit("file_open", path)
        with _ProgressBytesIO(data, reporter, path) as buffer, pd.ExcelFile(buffer, engine=engine) as book:
            sheet_names = [str(name) for name in book.sheet_names]
            result["sheet_names"] = sheet_names
            requested = settings.get("sheet", "")
            if all_sheets and requested not in sheet_names:
                requested = ""
            known_sheet_names = snapshot.get("excel_known_sheet_names", settings.get("discovered_sheets")) or ()
            selected = _select_sheet(requested, sheet_names, known_sheet_names=known_sheet_names)
            result["selected_sheet"] = selected
            no_header = str(settings.get("header_mode", "first_row")) == "no_header"
            custom = [str(value) for value in (settings.get("custom_columns") or [])] if no_header else []
            limits = _sheet_limits(sheet_names) if all_sheets else [(selected, _EXCEL_SINGLE_ROWS)]
            union: list[str] = []
            expected: list[str] | None = None
            first_frame: pd.DataFrame | None = None
            mode = str(settings.get("all_sheets_structure_mode", "strict"))
            for index, (name, limit) in enumerate(limits):
                reporter.emit("sheet_read", path, sheet_index=index + 1, sheet=name)
                frame = _read_sheet(book, name, no_header=no_header, names=custom,
                                    limit=limit, reporter=reporter, path=path)
                raw = normalize_column_names([""] * len(frame.columns) if no_header and not custom else frame.columns)
                frame.columns = raw
                result["sampled_sheets"].append(name)
                reporter.emit("sheet_read", path, sheets=reporter.state["sheets"] + 1,
                              column_count=len(raw))
                if expected is None:
                    expected, first_frame = raw, frame
                elif all_sheets and mode == "strict" and raw != expected:
                    raise ValueError(f"Tabellenblatt '{name}' besitzt eine abweichende Spaltenstruktur")
                union.extend(column for column in raw if column not in union)
            if all_sheets and any(protect_source_column_names([name])[0] != name for name in union):
                sampled = set(result["sampled_sheets"])
                for name in sheet_names:
                    if name in sampled:
                        continue
                    reporter.emit("sheet_read", path, sheet=name, sheet_index=reporter.state["sheets"] + 1)
                    header = _read_sheet(book, name, no_header=no_header, names=custom,
                                         limit=1, reporter=reporter, path=path, metadata_only=True)
                    raw = normalize_column_names([""] * len(header.columns) if no_header and not custom else header.columns)
                    union.extend(column for column in raw if column not in union)
                    result["additional_header_pass_sheets"].append(name)
                    reporter.emit("sheet_read", path, sheets=reporter.state["sheets"] + 1)
            raw_columns = union if all_sheets and mode != "strict" else list(expected or [])
            columns = protect_source_column_names(raw_columns, source_columns=union)
            if not columns:
                raise ValueError("Spalten wurden nicht gefunden")
            frame = first_frame if first_frame is not None else pd.DataFrame(columns=raw_columns)
            frame.columns = protect_source_column_names(frame.columns, source_columns=union)
            reporter.emit("complete", path, column_count=len(columns))
            result.update(columns=columns, raw_columns=raw_columns, preview=_preview(frame))
            if no_header and not custom:
                result["automatic_columns"] = list(columns)
    except Exception as exc:
        return _finish(result, reporter, exc)
    return _finish(result, reporter)


def _mdb_structure(path: Path, reporter: _Reporter) -> dict[str, list[str]]:
    """Keep inspect_mdb's reader order/diagnostics, adding schema-only progress."""
    from app import mdb_reader as readers

    reporter.emit("file_open", path, files=1)
    path = readers._normalize_path(path)
    errors: list[str] = []
    if readers.reader1_runtime_safe():
        try:
            reporter.emit("mdb_reader_1", path)
            parser = readers._access_parser_class()(str(path))
            structure: dict[str, list[str]] = {}
            for index, name in enumerate(readers._catalog_names(parser)):
                reporter.emit("table_read", path, table=name, table_index=index + 1)
                structure[name] = readers._table_column_names(parser, name)
                reporter.emit("table_read", path, tables=len(structure),
                              column_count=sum(len(columns) for columns in structure.values()))
            if structure and all(structure.values()):
                return structure
            errors.append("Reader 1 (access-parser): keine vollständige Benutzertabellen-Struktur")
        except Exception as exc:
            errors.append(f"Reader 1 (access-parser): {exc}")
    else:
        errors.append("Reader 1 (access-parser): unter Python 3.14+ aus Stabilitätsgründen übersprungen")
    try:
        reporter.emit("mdb_reader_2", path, tables=0, column_count=0)
        structure = readers._inspect_mdb_ado(path)
        if structure:
            return structure
        errors.append("Reader 2 (ADO/Jet/ACE): keine Benutzertabellen")
    except Exception as exc:
        errors.append(f"Reader 2 (ADO/Jet/ACE): {exc}")
    try:
        reporter.emit("mdb_reader_3", path, tables=0, column_count=0)
        structure = _mdb_odbc_structure(path, reporter)
        if structure:
            return structure
        errors.append("Reader 3 (ODBC/ACE): keine Benutzertabellen")
    except Exception as exc:
        errors.append(f"Reader 3 (ODBC/ACE): {exc}")
    raise readers.MDBContentError("MDB-Struktur konnte mit keinem Reader gelesen werden. " + " | ".join(errors))


def _mdb_odbc_structure(path: Path, reporter: _Reporter) -> dict[str, list[str]]:
    from app import mdb_reader as readers

    connection, _driver = readers._odbc_connection(path)
    cursor = None
    try:
        cursor = connection.cursor()
        tables: list[str] = []
        for item in cursor.tables(tableType="TABLE"):
            name = str(getattr(item, "table_name", "") or "").strip()
            if name and not name.casefold().startswith("msys") and name not in tables:
                tables.append(name)
                reporter.emit("table_read", path, tables=len(tables))
        result: dict[str, list[str]] = {}
        for index, table_name in enumerate(sorted(tables, key=str.casefold)):
            reporter.emit("table_read", path, table=table_name, table_index=index + 1)
            columns: list[str] = []
            for item in cursor.columns(table=table_name):
                name = str(getattr(item, "column_name", "") or "").strip()
                if name and name not in columns:
                    columns.append(name)
                    reporter.emit("table_read", path, column_count=sum(len(value) for value in result.values()) + len(columns))
            result[table_name] = columns
        return result
    finally:
        try:
            if cursor is not None:
                cursor.close()
        finally:
            connection.close()


def discover_mdb_structure(snapshot: dict[str, Any], report_progress: Progress | None = None) -> dict[str, Any]:
    settings = dict(snapshot.get("settings") or {})
    reporter = _Reporter(report_progress)
    result: dict[str, Any] = {
        "columns": [], "raw_columns": [], "discovered_tables": {}, "selected_table": "",
        "preview": {"columns": [], "rows": []}, "max_files": 1,
        "record_count_semantics": "schema only; no business rows read",
    }
    try:
        if not str(settings.get("file", "")).strip():
            raise ValueError("MDB-Datei auswählen")
        path = _source_path(snapshot, settings)
        structure = _mdb_structure(path, reporter)
        tables = {str(name): [str(column) for column in columns] for name, columns in structure.items()}
        result["discovered_tables"] = tables
        if not tables:
            raise ValueError("Die MDB-Datei enthält keine lesbaren Benutzertabellen")
        selected = str(settings.get("table", ""))
        if selected not in tables:
            selected = sorted(tables, key=str.casefold)[0]
        result["selected_table"] = selected
        raw = list(tables[selected])
        columns = protect_source_column_names(raw)
        if not columns:
            raise ValueError("Spalten wurden nicht gefunden")
        reporter.emit("complete", path, tables=len(tables), column_count=sum(len(value) for value in tables.values()))
        result.update(columns=columns, raw_columns=raw, preview={"columns": columns, "rows": []})
    except Exception as exc:
        return _finish(result, reporter, exc)
    return _finish(result, reporter)
