from __future__ import annotations

import base64
import inspect
import json
import os
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .core.diagnostics import log_ignored_exception
from .core.execution import ScenarioCancelled
from .texts_de import MSG_MDB_TABLE_REQUIRED
from typing import Any, Callable, Iterator, Mapping
from uuid import UUID

import pandas as pd


MICROSOFT_ACCESS_RUNTIME_SUPPORT_URL = (
    "https://support.microsoft.com/de-de/access/download-and-install-microsoft-365-access-runtime"
)


def _access_runtime_install_hint() -> str:
    return (
        "Falls auf diesem Windows-System kein geeigneter Microsoft-Access-Treiber installiert ist, "
        "kann die kostenlose Microsoft 365 Access Runtime von der offiziellen Microsoft-Seite installiert werden: "
        f"{MICROSOFT_ACCESS_RUNTIME_SUPPORT_URL}. "
        "ReportFlow lädt oder installiert diese Komponente nicht selbst"
    )


class MDBDependencyError(RuntimeError):
    pass


class MDBContentError(RuntimeError):
    pass


def reader1_runtime_safe(version_info: tuple[int, int] | None = None) -> bool:
    if version_info is None:
        version_info = (sys.version_info.major, sys.version_info.minor)
    return tuple(version_info[:2]) < (3, 14)


def reader1_skip_reason() -> str:
    return (
        f"Reader 1 (access-parser) wird unter Python {sys.version_info.major}.{sys.version_info.minor} "
        "aus Sicherheitsgründen übersprungen, weil dieser Parser bei der MDB-Dekodierung "
        "den gesamten Prozess mit einer Windows access violation beenden kann"
    )

def _access_parser_class():
    try:
        from access_parser import AccessParser
    except ImportError as exc:
        raise MDBDependencyError(
            "Das Python-Modul 'access-parser' fehlt. Beim Start über Python die Abhängigkeiten aus requirements.txt installieren; in einer kompilierten Version eine vollständige Programmversion verwenden"
        ) from exc
    return AccessParser


def _normalize_path(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"MDB-Datei nicht gefunden: {path}. Dateipfad prüfen")
    if path.suffix.lower() != ".mdb":
        raise ValueError("Ungültige Dateiendung. MDB-Datei (.mdb) auswählen")
    return path


def _catalog_names(parser: Any) -> list[str]:
    catalog = getattr(parser, "catalog", {})
    if isinstance(catalog, Mapping):
        values = catalog.keys()
    elif isinstance(catalog, (list, tuple, set)):
        values = catalog
    else:
        values = []
    result = []
    for value in values:
        name = str(value).strip()
        if name and not name.casefold().startswith("msys"):
            result.append(name)
    return sorted(set(result), key=str.casefold)


def _table_column_names(parser: Any, table_name: str) -> list[str]:
    try:
        table = parser.get_table(table_name)
    except Exception:
        return []
    columns = getattr(table, "columns", {})
    raw_columns = columns.values() if isinstance(columns, Mapping) else columns
    result: list[str] = []
    for column in raw_columns or []:
        name = getattr(column, "col_name_str", None) or getattr(column, "name", None)
        if name is None and isinstance(column, str):
            name = column
        text = str(name or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def inspect_mdb(value: str | Path) -> dict[str, list[str]]:
    path = _normalize_path(value)
    errors: list[str] = []
    if reader1_runtime_safe():
        try:
            parser = _access_parser_class()(str(path))
            structure = {name: _table_column_names(parser, name) for name in _catalog_names(parser)}
            if structure and all(columns for columns in structure.values()):
                return structure
            errors.append("Reader 1 (access-parser): keine vollständige Benutzertabellen-Struktur")
        except Exception as exc:
            errors.append(f"Reader 1 (access-parser): {exc}")
    else:
        errors.append("Reader 1 (access-parser): unter Python 3.14+ aus Stabilitätsgründen übersprungen")

    try:
        structure = _inspect_mdb_ado(path)
        if structure:
            return structure
        errors.append("Reader 2 (ADO/Jet/ACE): keine Benutzertabellen")
    except Exception as exc:
        errors.append(f"Reader 2 (ADO/Jet/ACE): {exc}")

    try:
        structure = _inspect_mdb_odbc(path)
        if structure:
            return structure
        errors.append("Reader 3 (ODBC/ACE): keine Benutzertabellen")
    except Exception as exc:
        errors.append(f"Reader 3 (ODBC/ACE): {exc}")

    raise MDBContentError(
        "MDB-Struktur konnte mit keinem Reader gelesen werden. " + " | ".join(errors)
    )


def _cell_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool, datetime, date, Decimal)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, (dict, list, tuple, set)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _as_sequence(value: Any) -> list[Any]:
    if isinstance(value, pd.Series):
        return value.tolist()
    if isinstance(value, (list, tuple)):
        return list(value)
    if not isinstance(value, (str, bytes, bytearray, memoryview, Mapping)):
        try:
            return list(value)
        except (TypeError, ValueError):
            pass
    if value in (None, ""):
        return []
    return [value]


def _frame_from_parsed(parser: Any, selected: str, parsed: Any) -> pd.DataFrame:
    values_normalized = False
    if isinstance(parsed, pd.DataFrame):
        frame = parsed.copy()
    elif isinstance(parsed, Mapping):
        sequences = {str(key): _as_sequence(item) for key, item in parsed.items()}
        max_length = max((len(item) for item in sequences.values()), default=0)
        discovered = _table_column_names(parser, selected)
        column_names = [name for name in discovered if name in sequences]
        column_names.extend(name for name in sequences if name not in column_names)
        if discovered:
            normalized_keys = {str(key).strip().rstrip("\x00").casefold(): key for key in sequences}
            remapped: dict[str, list[Any]] = {}
            used_actual_keys: set[str] = set()
            for display_name in discovered:
                actual = normalized_keys.get(display_name.strip().rstrip("\x00").casefold())
                if actual is not None:
                    remapped[display_name] = sequences[actual]
                    used_actual_keys.add(str(actual))
            for key, vals in sequences.items():
                if str(key) not in used_actual_keys:
                    remapped[str(key)] = vals
            if remapped:
                sequences = remapped
                column_names = list(remapped)
        data: dict[str, list[Any]] = {}
        for name in column_names:
            values = list(sequences.get(name, []))
            if len(values) < max_length:
                values.extend([None] * (max_length - len(values)))
            data[name] = [_cell_value(item) for item in values]
        frame = pd.DataFrame(data, dtype=object)
        values_normalized = True
    else:
        frame = pd.DataFrame(parsed, dtype=object)

    frame.columns = [str(value) for value in frame.columns]
    if not values_normalized:
        for column in frame.columns:
            frame[column] = pd.Series([_cell_value(value) for value in frame[column]], index=frame.index, dtype=object)
    return frame.reset_index(drop=True)


def _is_substantive(value: Any) -> bool:
    if value is None:
        return False
    try:
        if value is pd.NA or pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        return bool(value.strip().replace("\x00", ""))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return len(value) > 0
    return True


def _non_empty_counts(frame: pd.DataFrame) -> dict[str, int]:
    return {
        str(column): int(sum(1 for value in frame[column].tolist() if _is_substantive(value)))
        for column in frame.columns
    }


def mdb_non_empty_counts(frame: pd.DataFrame) -> dict[str, int]:
    return _non_empty_counts(frame)


@contextmanager
def _legacy_null_bitmap_mode():
    try:
        import access_parser.access_parser as ap
    except ImportError:
        yield False
        return

    AccessTable = getattr(ap, "AccessTable", None)
    if AccessTable is None:
        yield False
        return

    original_fixed = getattr(AccessTable, "_parse_fixed_length_data", None)
    original_dynamic = getattr(AccessTable, "_parse_dynamic_length_data", None)
    if original_fixed is None or original_dynamic is None:
        yield False
        return

    def parse_fixed_type(table: Any, column: Any, record: bytes) -> Any:
        kwargs = {"version": table.version}
        props = getattr(column, "extra_props", None)
        try:
            parameters = inspect.signature(ap.parse_type).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "props" in parameters:
            kwargs["props"] = props or None
        try:
            return ap.parse_type(column.type, record, **kwargs)
        except TypeError:
            return ap.parse_type(column.type, record, version=table.version)

    def parse_variable_type(table: Any, column: Any, data: bytes) -> Any:
        try:
            return ap.parse_type(column.type, data, len(data), version=table.version)
        except TypeError:
            return ap.parse_type(column.type, data, version=table.version)

    def parse_memo_compat(table: Any, column: Any, data: bytes, *, return_raw: bool = False) -> Any:
        method = table._parse_memo
        try:
            parameters = inspect.signature(method).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "return_raw" in parameters:
            return method(data, return_raw=return_raw)
        if return_raw:
            return data
        if len(parameters) >= 2:
            return method(data, column)
        return method(data)

    def column_scale(column: Any) -> int:
        various = getattr(column, "various", None)
        if various is None and hasattr(column, "get"):
            try:
                various = column.get("various", {})
            except Exception:
                various = {}
        if hasattr(various, "get"):
            try:
                return int(various.get("scale", 6))
            except (TypeError, ValueError):
                pass
        return 6

    def legacy_fixed(self, original_record, column, null_table):
        column_name = column.col_name_str
        if column.type == ap.TYPE_BOOLEAN:
            if column.column_id >= len(null_table):
                return
            parsed_type = null_table[column.column_id]
        else:
            if column.fixed_offset >= len(original_record):
                return
            record = original_record[column.fixed_offset:]
            parsed_type = parse_fixed_type(self, column, record)
        self.parsed_table[column_name].append(parsed_type)

    def legacy_dynamic(
        self,
        original_record,
        relative_record_metadata,
        relative_records_column_map,
        null_table=None,
    ):
        relative_offsets = relative_record_metadata.variable_length_field_offsets
        jump_table_addition = 0
        for i, column_index in enumerate(relative_records_column_map):
            column = relative_records_column_map[column_index]
            col_name = column.col_name_str
            if self.version == 3 and i in relative_record_metadata.variable_length_jump_table:
                jump_table_addition += 0x100
            if i >= len(relative_offsets):
                self.parsed_table[col_name].append(None)
                continue
            rel_start = relative_offsets[i]
            rel_end = (
                relative_record_metadata.var_len_count
                if i + 1 == len(relative_offsets)
                else relative_offsets[i + 1]
            )
            if rel_start == rel_end:
                self.parsed_table[col_name].append("")
                continue
            relative_obj_data = original_record[
                rel_start + jump_table_addition : rel_end + jump_table_addition
            ]
            if column.type == ap.TYPE_MEMO:
                try:
                    parsed_type = parse_memo_compat(self, column, relative_obj_data)
                except Exception:
                    parsed_type = relative_obj_data
            elif getattr(ap, "TYPE_OLE", None) is not None and column.type == ap.TYPE_OLE:
                try:
                    parsed_type = parse_memo_compat(
                        self, column, relative_obj_data, return_raw=True
                    )
                except Exception:
                    parsed_type = relative_obj_data
            elif column.type == ap.TYPE_96_bit_17_BYTES:
                if len(relative_obj_data) != 17:
                    parsed_type = relative_obj_data
                else:
                    parsed_type = ap.numeric_to_string(relative_obj_data, column_scale(column))
            else:
                parsed_type = parse_variable_type(self, column, relative_obj_data)
            self.parsed_table[col_name].append(parsed_type)

    AccessTable._parse_fixed_length_data = legacy_fixed
    AccessTable._parse_dynamic_length_data = legacy_dynamic
    try:
        yield True
    finally:
        AccessTable._parse_fixed_length_data = original_fixed
        AccessTable._parse_dynamic_length_data = original_dynamic


class MDBAlternativeReaderUnavailable(MDBDependencyError):
    pass


def _ado_helper_script() -> Path:
    if bool(getattr(sys, "frozen", False)):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        candidate = base / "app" / "mdb_ado_helper.ps1"
        if candidate.exists():
            return candidate
    candidate = Path(__file__).resolve().with_name("mdb_ado_helper.ps1")
    if not candidate.exists():
        raise MDBAlternativeReaderUnavailable("Der ADO-Helfer 'mdb_ado_helper.ps1' fehlt")
    return candidate


def _powershell_candidates() -> list[tuple[str, str]]:
    if os.name != "nt":
        return []
    root = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates: list[tuple[str, Path]] = [
        ("x86", root / "SysWOW64" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
        ("x64", root / "Sysnative" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
        ("native", root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
    ]
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for architecture, path in candidates:
        text = str(path)
        identity = text.casefold()
        if path.exists() and identity not in seen:
            found.append((architecture, text))
            seen.add(identity)
    for name in ("powershell.exe", "pwsh.exe"):
        resolved = shutil.which(name)
        if resolved and resolved.casefold() not in seen:
            found.append(("path", resolved))
            seen.add(resolved.casefold())
    return found


def _decode_ado_value(value: Any) -> Any:
    if isinstance(value, dict) and value.get("__reportflow_type") == "bytes":
        return base64.b64decode(str(value.get("base64") or ""))
    if isinstance(value, dict) and value.get("__reportflow_type") == "datetime":
        text = str(value.get("value") or "")
        try:
            datetime.fromisoformat(text.replace("Z", "+00:00"))
            return text.replace("T", " ", 1)
        except ValueError:
            return text
    return _cell_value(value)


# The former wait(timeout=60) ran only after blocking pipe reads. Apply that
# existing response bound to the actual I/O wait, including startup and exit.
_ADO_RESPONSE_TIMEOUT_SECONDS = 60.0
_ADO_POLL_SECONDS = 0.1


@contextmanager
def _ado_output_lines(process: Any, check_cancelled: Callable[[], None] | None = None):
    """Read both pipes concurrently, with cancellable waits on Windows too."""
    events: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=128)
    stop = threading.Event()
    stderr: deque[str] = deque(maxlen=32)

    def emit(kind: str, value: Any) -> None:
        while not stop.is_set():
            try:
                events.put((kind, value), timeout=_ADO_POLL_SECONDS)
                return
            except queue.Full:
                continue

    def pump(name: str, stream: Any) -> None:
        try:
            if stream is not None:
                for line in stream:
                    emit(name, line)
                    if stop.is_set():
                        return
        except Exception as exc:
            emit("error", exc)
        finally:
            emit("eof", name)

    readers = [
        threading.Thread(target=pump, args=(name, stream), daemon=True, name=f"ReportFlow-MDB-{name}")
        for name, stream in (("stdout", process.stdout), ("stderr", process.stderr))
    ]
    for reader in readers:
        reader.start()

    def lines() -> Iterator[str]:
        finished: set[str] = set()
        deadline = time.monotonic() + _ADO_RESPONSE_TIMEOUT_SECONDS
        while len(finished) < 2 or process.poll() is None:
            if check_cancelled is not None:
                check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MDBContentError("ADO/Jet/ACE: Keine Antwort des MDB-Readers innerhalb von 60 Sekunden")
            try:
                kind, value = events.get(timeout=min(_ADO_POLL_SECONDS, remaining))
            except queue.Empty:
                continue
            if kind == "eof":
                finished.add(str(value))
            elif kind == "error":
                raise OSError(f"MDB-Reader-Ausgabe konnte nicht gelesen werden: {value}") from value
            elif kind == "stderr":
                stderr.append(str(value)[-4096:])
            else:
                deadline = time.monotonic() + _ADO_RESPONSE_TIMEOUT_SECONDS
                yield str(value)

    try:
        yield lines(), stderr
    finally:
        stop.set()
        if process.poll() is None:
            try:
                process.kill()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired) as exc:
                log_ignored_exception("MDB-Hilfsprozess konnte beim Cleanup nicht beendet werden", exc)
        for reader in readers:
            reader.join(timeout=0.3)
        # Closing a pipe while a live thread owns its read lock can itself
        # block. A terminated child normally releases both readers promptly.
        for reader, stream in zip(readers, (process.stdout, process.stderr)):
            if stream is not None and not reader.is_alive():
                try:
                    stream.close()
                except OSError as exc:
                    log_ignored_exception("MDB-Reader-Ausgabekanal konnte nicht geschlossen werden", exc)


def _run_ado_helper(
    path: Path,
    *,
    mode: str,
    table_name: str = "",
    selected_columns: list[str] | None = None,
    row_limit: int | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[list[dict[str, Any]], str, str]:
    helpers = _powershell_candidates()
    if not helpers:
        raise MDBAlternativeReaderUnavailable(
            "Windows PowerShell wurde nicht gefunden; der ADO/Jet/ACE-Reader ist nicht verfügbar"
        )
    script = _ado_helper_script()
    encoded_columns = ""
    if selected_columns:
        encoded_columns = base64.b64encode(
            json.dumps([str(value) for value in selected_columns], ensure_ascii=False).encode("utf-8")
        ).decode("ascii")

    errors: list[str] = []
    for architecture, executable in helpers:
        if check_cancelled is not None:
            check_cancelled()
        command = [
            executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(script), "-Mode", mode, "-Database", str(path),
        ]
        if table_name:
            command += ["-Table", table_name]
        if encoded_columns:
            command += ["-ColumnsBase64", encoded_columns]
        if row_limit is not None:
            command += ["-RowLimit", str(max(1, int(row_limit)))]
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            records: list[dict[str, Any]] = []
            with _ado_output_lines(process, check_cancelled) as (lines, error_lines):
                for raw_line in lines:
                    line = raw_line.strip()
                    if not line:
                        continue
                    parsed = json.loads(line, parse_float=Decimal)
                    if isinstance(parsed, dict):
                        records.append(parsed)
                stderr = "".join(error_lines).strip()
                return_code = process.poll()
            if return_code == 0 and records:
                provider = str(records[0].get("provider") or "ADO/OLEDB")
                return records, provider, architecture
            errors.append(f"{architecture}: {stderr or 'kein Ergebnis'}")
        except ScenarioCancelled:
            raise
        except Exception as exc:
            errors.append(f"{architecture}: {exc}")
    raise MDBAlternativeReaderUnavailable(
        "ADO/Jet/ACE konnte die MDB-Datei nicht lesen. " + " | ".join(errors)
    )


def _inspect_mdb_ado(path: Path) -> dict[str, list[str]]:
    records, _provider, _architecture = _run_ado_helper(path, mode="inspect")
    payload = records[0]
    raw_tables = payload.get("tables") or {}
    if not isinstance(raw_tables, dict):
        return {}
    result: dict[str, list[str]] = {}
    for table_name, columns in raw_tables.items():
        name = str(table_name).strip()
        if not name or name.casefold().startswith("msys"):
            continue
        result[name] = [str(column) for column in (columns or []) if str(column).strip()]
    return dict(sorted(result.items(), key=lambda item: item[0].casefold()))


def _iter_ado_records(
    path: Path,
    *,
    table_name: str,
    selected_columns: list[str] | None,
    row_limit: int | None,
    check_cancelled: Callable[[], None] | None = None,
) -> Iterator[tuple[dict[str, Any], str]]:
    helpers = _powershell_candidates()
    if not helpers:
        raise MDBAlternativeReaderUnavailable(
            "Windows PowerShell wurde nicht gefunden; der ADO/Jet/ACE-Reader ist nicht verfügbar"
        )
    script = _ado_helper_script()
    encoded_columns = ""
    if selected_columns:
        encoded_columns = base64.b64encode(
            json.dumps([str(value) for value in selected_columns], ensure_ascii=False).encode("utf-8")
        ).decode("ascii")

    errors: list[str] = []
    for architecture, executable in helpers:
        if check_cancelled is not None:
            check_cancelled()
        command = [
            executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(script), "-Mode", "read", "-Database", str(path), "-Table", table_name,
        ]
        if encoded_columns:
            command += ["-ColumnsBase64", encoded_columns]
        if row_limit is not None:
            command += ["-RowLimit", str(max(1, int(row_limit)))]
        process = None
        meta_seen = False
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            with _ado_output_lines(process, check_cancelled) as (lines, error_lines):
                for raw_line in lines:
                    line = raw_line.strip()
                    if not line:
                        continue
                    item = json.loads(line, parse_float=Decimal)
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "meta":
                        meta_seen = True
                    if meta_seen:
                        yield item, architecture
                stderr = "".join(error_lines).strip()
                return_code = process.poll()
            if return_code == 0 and meta_seen:
                return
            if meta_seen:
                raise MDBContentError(
                    f"ADO/Jet/ACE ({architecture}) wurde während des Tabellenlesens beendet: "
                    + (stderr or f"Code {return_code}")
                )
            errors.append(f"{architecture}: {stderr or 'keine Spaltenmetadaten'}")
        except (MDBContentError, ScenarioCancelled):
            raise
        except Exception as exc:
            if meta_seen:
                raise MDBContentError(f"ADO/Jet/ACE ({architecture}) ist während des Lesens fehlgeschlagen: {exc}") from exc
            errors.append(f"{architecture}: {exc}")
    raise MDBAlternativeReaderUnavailable(
        "ADO/Jet/ACE konnte die MDB-Tabelle nicht öffnen. " + " | ".join(errors)
    )


def iter_mdb_ado_chunks(
    value: str | Path,
    table_name: str,
    *,
    selected_columns: list[str] | None = None,
    chunk_size: int = 5000,
    row_limit: int | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> Iterator[pd.DataFrame]:
    path = _normalize_path(value)
    selected = str(table_name or "").strip()
    if not selected:
        raise ValueError(MSG_MDB_TABLE_REQUIRED)

    columns: list[str] | None = None
    chosen: list[str] = []
    provider = "ADO/OLEDB"
    architecture = ""
    rows: list[list[Any]] = []
    size = max(1, int(chunk_size))
    yielded = False

    def make_frame(buffer: list[list[Any]]) -> pd.DataFrame:
        assert columns is not None
        frame = pd.DataFrame(buffer, columns=columns, dtype=object)
        if chosen:
            frame = _select_frame_columns(frame, chosen, fill_missing=False)
        frame = frame.reset_index(drop=True)
        counts = _non_empty_counts(frame)
        frame.attrs["mdb_all_non_empty_counts"] = dict(counts)
        frame.attrs["mdb_decoded_columns"] = [str(column) for column in frame.columns]
        frame.attrs["mdb_reader_mode"] = "ado-oledb"
        frame.attrs["mdb_ado_provider"] = provider
        frame.attrs["mdb_ado_architecture"] = architecture
        return frame

    for item, item_architecture in _iter_ado_records(
        path, table_name=selected, selected_columns=selected_columns, row_limit=row_limit,
        check_cancelled=check_cancelled,
    ):
        item_type = item.get("type")
        if item_type == "meta":
            columns = [str(value) for value in (item.get("columns") or [])]
            if not columns:
                raise MDBContentError("ADO/Jet/ACE hat keine Spaltenmetadaten geliefert")
            chosen = _resolve_selected_columns(columns, selected_columns) if selected_columns else list(columns)
            provider = str(item.get("provider") or "ADO/OLEDB")
            architecture = item_architecture
            continue
        if item_type != "row":
            continue
        if columns is None:
            raise MDBContentError("ADO/Jet/ACE lieferte Daten vor den Spaltenmetadaten")
        values = [_decode_ado_value(value) for value in (item.get("values") or [])]
        if len(values) < len(columns):
            values.extend([None] * (len(columns) - len(values)))
        rows.append(values[:len(columns)])
        if len(rows) >= size:
            yielded = True
            yield make_frame(rows)
            rows = []

    if columns is None:
        raise MDBContentError("ADO/Jet/ACE hat keine Spaltenmetadaten geliefert")
    if rows:
        yielded = True
        yield make_frame(rows)
    if not yielded:
        yield make_frame([])


def _pyodbc_module():
    try:
        import pyodbc
    except ImportError as exc:
        raise MDBAlternativeReaderUnavailable(
            "Der alternative MDB-Reader 'pyodbc' ist nicht verfügbar. Beim Start über Python die Abhängigkeiten aus requirements.txt installieren; in einer kompilierten Version eine vollständige Programmversion verwenden"
        ) from exc
    return pyodbc


def _access_odbc_driver(pyodbc: Any) -> str:
    try:
        drivers = [str(value) for value in pyodbc.drivers()]
    except Exception as exc:
        raise MDBAlternativeReaderUnavailable(
            "Die installierten ODBC-Treiber konnten nicht ermittelt werden: " + str(exc)
        ) from exc

    preferred = [
        "Microsoft Access Driver (*.mdb, *.accdb)",
        "Microsoft Access Driver (*.mdb)",
    ]
    by_casefold = {value.casefold(): value for value in drivers}
    for candidate in preferred:
        actual = by_casefold.get(candidate.casefold())
        if actual:
            return actual
    for driver in reversed(drivers):
        lowered = driver.casefold()
        if "access" in lowered and "driver" in lowered and "mdb" in lowered:
            return driver
    raise MDBAlternativeReaderUnavailable(
        "Kein Microsoft-Access-ODBC/ACE-Treiber für .mdb wurde gefunden. "
        "Der alternative Reader kann auf diesem Windows-System deshalb nicht verwendet werden. "
        + _access_runtime_install_hint()
    )


def _odbc_quote_identifier(value: str) -> str:
    return "[" + str(value).replace("]", "]]") + "]"


def _inspect_mdb_odbc(path: Path) -> dict[str, list[str]]:
    connection, _driver = _odbc_connection(path)
    cursor = None
    try:
        cursor = connection.cursor()
        tables: list[str] = []
        for item in cursor.tables(tableType="TABLE"):
            name = str(getattr(item, "table_name", "") or "").strip()
            if name and not name.casefold().startswith("msys") and name not in tables:
                tables.append(name)
        result: dict[str, list[str]] = {}
        for table_name in sorted(tables, key=str.casefold):
            columns: list[str] = []
            for item in cursor.columns(table=table_name):
                name = str(getattr(item, "column_name", "") or "").strip()
                if name and name not in columns:
                    columns.append(name)
            result[table_name] = columns
        return result
    finally:
        try:
            if cursor is not None:
                cursor.close()
        finally:
            connection.close()


def _odbc_connection(path: Path):
    pyodbc = _pyodbc_module()
    driver = _access_odbc_driver(pyodbc)
    connection_string = f"DRIVER={{{driver}}};DBQ={path};"
    try:
        return pyodbc.connect(connection_string, autocommit=True, timeout=10), driver
    except Exception as exc:
        raise MDBAlternativeReaderUnavailable(
            f"Microsoft-Access-ODBC/ACE-Treiber '{driver}' konnte die MDB-Datei nicht öffnen: {exc}"
        ) from exc


def iter_mdb_odbc_chunks(
    value: str | Path,
    table_name: str,
    *,
    selected_columns: list[str] | None = None,
    chunk_size: int = 5000,
    row_limit: int | None = None,
) -> Iterator[pd.DataFrame]:
    path = _normalize_path(value)
    selected = str(table_name or "").strip()
    if not selected:
        raise ValueError(MSG_MDB_TABLE_REQUIRED)

    connection, driver = _odbc_connection(path)
    cursor = None
    try:
        cursor = connection.cursor()
        metadata = list(cursor.columns(table=selected))
        available = []
        for item in metadata:
            name = str(getattr(item, "column_name", "") or "").strip()
            if name and name not in available:
                available.append(name)
        if not available:
            table_names = [
                str(getattr(item, "table_name", "") or "").strip()
                for item in cursor.tables(tableType="TABLE")
            ]
            lookup = {_column_identity(name): name for name in table_names if name}
            actual_table = lookup.get(_column_identity(selected))
            if actual_table is None:
                raise ValueError(
                    f"MDB-Tabelle wurde vom ODBC-Reader nicht gefunden: {selected}. "
                    "MDB-Struktur erneut lesen und Tabelle auswählen"
                )
            selected = actual_table

        chosen = _resolve_selected_columns(available, selected_columns) if available else [
            str(value) for value in (selected_columns or []) if str(value).strip()
        ]
        select_clause = ", ".join(_odbc_quote_identifier(name) for name in chosen) if chosen else "*"
        top_clause = ""
        if row_limit is not None:
            top_clause = f"TOP {max(1, int(row_limit))} "
        sql = f"SELECT {top_clause}{select_clause} FROM {_odbc_quote_identifier(selected)}"
        cursor.execute(sql)
        result_columns = [str(item[0]) for item in (cursor.description or [])]
        if chosen:
            result_lookup = {_column_identity(name): name for name in result_columns}
            missing = [name for name in chosen if _column_identity(name) not in result_lookup]
            if missing:
                raise MDBContentError(
                    "ODBC-Reader lieferte folgende ausgewählte MDB-Spalten nicht: " + ", ".join(missing)
                )

        size = max(1, int(chunk_size))
        yielded = False
        while True:
            rows = cursor.fetchmany(size)
            if not rows:
                break
            data = [[_cell_value(value) for value in row] for row in rows]
            frame = pd.DataFrame(data, columns=result_columns, dtype=object)
            if chosen:
                frame = _select_frame_columns(frame, chosen, fill_missing=False)
            frame = frame.reset_index(drop=True)
            counts = _non_empty_counts(frame)
            frame.attrs["mdb_all_non_empty_counts"] = dict(counts)
            frame.attrs["mdb_decoded_columns"] = [str(column) for column in frame.columns]
            frame.attrs["mdb_reader_mode"] = "odbc-ace"
            frame.attrs["mdb_odbc_driver"] = driver
            yielded = True
            yield frame

        if not yielded:
            empty_columns = chosen or result_columns or available
            frame = pd.DataFrame(columns=empty_columns, dtype=object)
            frame.attrs["mdb_all_non_empty_counts"] = {str(column): 0 for column in empty_columns}
            frame.attrs["mdb_decoded_columns"] = [str(column) for column in empty_columns]
            frame.attrs["mdb_reader_mode"] = "odbc-ace"
            frame.attrs["mdb_odbc_driver"] = driver
            yield frame
    finally:
        try:
            if cursor is not None:
                cursor.close()
        finally:
            connection.close()


def _column_identity(value: Any) -> str:
    return str(value or "").strip().rstrip("\x00").casefold()


def _resolve_selected_columns(available: list[str], selected_columns: list[str] | None) -> list[str]:
    requested = [str(value).strip() for value in (selected_columns or []) if str(value).strip()]
    if not requested:
        return list(available)
    lookup = {_column_identity(column): column for column in available}
    resolved: list[str] = []
    missing: list[str] = []
    for requested_name in requested:
        actual = lookup.get(_column_identity(requested_name))
        if actual is None:
            missing.append(requested_name)
        elif actual not in resolved:
            resolved.append(actual)
    if missing:
        raise KeyError(
            "MDB-Spalten wurden nicht gefunden: " + ", ".join(missing)
            + ". MDB-Struktur erneut lesen und Spaltenauswahl prüfen"
        )
    return resolved


def _select_frame_columns(
    frame: pd.DataFrame,
    selected_columns: list[str] | None,
    *,
    fill_missing: bool = False,
) -> pd.DataFrame:
    if not selected_columns:
        return frame
    requested = [str(value) for value in selected_columns if str(value).strip()]
    if not fill_missing:
        resolved = _resolve_selected_columns([str(column) for column in frame.columns], requested)
        return frame.loc[:, resolved].copy()

    lookup = {_column_identity(column): str(column) for column in frame.columns}
    result = frame.copy()
    ordered: list[str] = []
    for requested_name in requested:
        actual = lookup.get(_column_identity(requested_name))
        if actual is None:
            result[requested_name] = None
            actual = requested_name
        ordered.append(actual)
    return result.loc[:, ordered].copy()


def _iter_parser_table_chunks(
    parser: Any,
    selected: str,
    *,
    selected_columns: list[str] | None,
    chunk_size: int,
    row_limit: int | None,
) -> Iterator[pd.DataFrame]:
    available = _catalog_names(parser)
    if selected not in available:
        raise ValueError(f"MDB-Tabelle nicht gefunden: {selected}. MDB-Struktur erneut lesen und Tabelle auswählen")

    table = parser.get_table(selected)
    can_stream = all(
        hasattr(table, attr)
        for attr in ("table", "version", "_parse_row", "parsed_table", "_get_overflow_record")
    ) and hasattr(getattr(table, "table", None), "linked_pages")
    if not can_stream:
        frame = _frame_from_parsed(parser, selected, parser.parse_table(selected))
        decoded_columns = [str(column) for column in frame.columns]
        all_counts = _non_empty_counts(frame)
        chosen = _resolve_selected_columns(_table_column_names(parser, selected), selected_columns)
        frame = _select_frame_columns(frame, chosen, fill_missing=True)
        frame.attrs["mdb_all_non_empty_counts"] = all_counts
        frame.attrs["mdb_decoded_columns"] = decoded_columns
        if row_limit is not None:
            frame = frame.head(max(1, int(row_limit))).copy()
            frame.attrs["mdb_all_non_empty_counts"] = all_counts
            frame.attrs["mdb_decoded_columns"] = decoded_columns
        size = max(1, int(chunk_size))
        if frame.empty:
            yield frame
            return
        for start in range(0, len(frame), size):
            chunk = frame.iloc[start:start + size].copy().reset_index(drop=True)
            chunk.attrs["mdb_all_non_empty_counts"] = dict(frame.attrs.get("mdb_all_non_empty_counts", all_counts))
            chunk.attrs["mdb_decoded_columns"] = decoded_columns
            yield chunk
        return

    try:
        import access_parser.access_parser as ap
    except ImportError:
        frame = _frame_from_parsed(parser, selected, parser.parse_table(selected))
        decoded_columns = [str(column) for column in frame.columns]
        all_counts = _non_empty_counts(frame)
        chosen = _resolve_selected_columns(_table_column_names(parser, selected), selected_columns)
        frame = _select_frame_columns(frame, chosen, fill_missing=True)
        frame.attrs["mdb_all_non_empty_counts"] = all_counts
        frame.attrs["mdb_decoded_columns"] = decoded_columns
        if row_limit is not None:
            frame = frame.head(max(1, int(row_limit))).copy()
        frame = frame.reset_index(drop=True)
        frame.attrs["mdb_all_non_empty_counts"] = all_counts
        frame.attrs["mdb_decoded_columns"] = decoded_columns
        yield frame
        return

    chosen = _resolve_selected_columns(_table_column_names(parser, selected), selected_columns)
    size = max(1, int(chunk_size))
    limit = None if row_limit is None else max(1, int(row_limit))
    buffered_rows = 0
    parsed_rows = 0

    def flush() -> pd.DataFrame:
        nonlocal buffered_rows
        parsed = table.parsed_table
        table.parsed_table = defaultdict(list)
        buffered_rows = 0
        frame = _frame_from_parsed(parser, selected, parsed)
        decoded_columns = [str(column) for column in frame.columns]
        all_counts = _non_empty_counts(frame)
        if chosen:
            frame = _select_frame_columns(frame, chosen, fill_missing=True)
        frame = frame.reset_index(drop=True)
        frame.attrs["mdb_all_non_empty_counts"] = all_counts
        frame.attrs["mdb_decoded_columns"] = decoded_columns
        return frame

    linked_pages = list(getattr(table.table, "linked_pages", []) or [])
    if not linked_pages:
        parsed = table.create_empty_table() if hasattr(table, "create_empty_table") else {}
        frame = _frame_from_parsed(parser, selected, parsed)
        decoded_columns = [str(column) for column in frame.columns]
        all_counts = _non_empty_counts(frame)
        if chosen:
            frame = _select_frame_columns(frame, chosen, fill_missing=True)
        frame = frame.reset_index(drop=True)
        frame.attrs["mdb_all_non_empty_counts"] = all_counts
        frame.attrs["mdb_decoded_columns"] = decoded_columns
        yield frame
        return

    stop = False
    for data_chunk in linked_pages:
        if stop:
            break
        original_data = data_chunk
        parsed_data = ap.parse_data_page_header(original_data, version=table.version)
        last_offset = None
        for rec_offset in parsed_data.record_offsets:
            record = None
            if rec_offset & 0x8000:
                last_offset = rec_offset & 0xFFF
                continue
            if rec_offset & 0x4000:
                rec_ptr_offset = rec_offset & 0xFFF
                last_offset = rec_ptr_offset
                overflow_rec_ptr = original_data[rec_ptr_offset:rec_ptr_offset + 4]
                if len(overflow_rec_ptr) == 4:
                    overflow_rec_ptr = struct.unpack("<I", overflow_rec_ptr)[0]
                    record = table._get_overflow_record(overflow_rec_ptr)
            else:
                record = original_data[rec_offset:] if not last_offset else original_data[rec_offset:last_offset]
                last_offset = rec_offset

            if not record:
                continue
            table._parse_row(record)
            buffered_rows += 1
            parsed_rows += 1

            if buffered_rows >= size:
                chunk = flush()
                if len(chunk) or len(chunk.columns):
                    yield chunk
            if limit is not None and parsed_rows >= limit:
                stop = True
                break

    if buffered_rows:
        chunk = flush()
        if len(chunk) or len(chunk.columns):
            yield chunk


def iter_mdb_table_chunks(
    value: str | Path,
    table_name: str,
    *,
    selected_columns: list[str] | None = None,
    chunk_size: int = 5000,
    row_limit: int | None = None,
    mode: str = "standard",
) -> Iterator[pd.DataFrame]:
    path = _normalize_path(value)
    selected = str(table_name or "").strip()
    if not selected:
        raise ValueError(MSG_MDB_TABLE_REQUIRED)

    if mode == "standard":
        if not reader1_runtime_safe():
            raise MDBContentError(reader1_skip_reason())
        parser = _access_parser_class()(str(path))
        yield from _iter_parser_table_chunks(
            parser,
            selected,
            selected_columns=selected_columns,
            chunk_size=chunk_size,
            row_limit=row_limit,
        )
        return
    if mode != "legacy-null-bitmap":
        raise ValueError(f"Unbekannter MDB-Lesemodus: {mode}")
    if not reader1_runtime_safe():
        raise MDBContentError(reader1_skip_reason())

    with _legacy_null_bitmap_mode() as enabled:
        if not enabled:
            raise MDBContentError("Der MDB-Kompatibilitätsmodus ist mit der installierten access-parser-Version nicht verfügbar")
        parser = _access_parser_class()(str(path))
        yield from _iter_parser_table_chunks(
            parser,
            selected,
            selected_columns=selected_columns,
            chunk_size=chunk_size,
            row_limit=row_limit,
        )


