from __future__ import annotations

from typing import Any

import pandas as pd

from ..disk_table import DiskTableRef, quote_identifier
from ..columns import protect_source_column_names
from ..core.diagnostics import log_ignored_exception
from ..core.failure_logging import write_failure_log
from ..error_reporting import safe_exception_report
from ..io_diagnostics import mdb_failure_message
from ..core.execution import ScenarioCancelled
from ..mdb_worker import iter_mdb_worker_chunks
from ..provenance import attach_provenance
from ..source_text import source_frame_as_text
from ..mdb_reader import (
    MDBContentError, iter_mdb_ado_chunks,
    mdb_non_empty_counts, reader1_runtime_safe, reader1_skip_reason,
)
from ..system_columns import QUELLDATEI, QUELLPFAD, QUELLTABELLE, service_column_aliases, system_source_columns
from ..texts_de import MSG_MDB_FILE_REQUIRED, MSG_MDB_TABLE_REQUIRED


class MdbTaskRuntimeMixin:
    def _mdb_load(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {})
        filename = str(settings.get("file", "")).strip()
        selected_table = str(settings.get("table", "")).strip()
        selected_columns = [str(value) for value in (settings.get("selected_columns", []) or []) if str(value).strip()]
        if not filename:
            raise ValueError(MSG_MDB_FILE_REQUIRED)
        if not selected_table:
            raise ValueError(MSG_MDB_TABLE_REQUIRED)

        path = self._register_source_file(filename)
        if path.suffix.lower() != ".mdb":
            raise ValueError("Import einer MDB-Datei unterstützt ausschließlich Dateien mit der Endung .mdb")
        self.current_source_label = str(path)
        self._report_task_progress(0, 5, "MDB-Datei wird geöffnet")
        self._check_cancelled()
        table_name = self._store().new_name(str(step.get("output") or "mdb_load"))
        preview_limit = self._preview_limit()

        known_source_columns = [str(value) for value in ((settings.get("discovered_tables", {}) or {}).get(selected_table, []) or [])]
        target_columns = selected_columns or known_source_columns or [
            str(value) for value in (settings.get("discovered_columns", []) or []) if str(value).strip()
        ]
        aliases_by_table: dict[str, dict[str, str]] = {}

        def report_reader_failure(reader: str, error: Exception) -> None:
            log_path = getattr(self, 'execution_log_path', None)
            log_directory = log_path.parent if log_path is not None else self.paths.logs_dir
            details = write_failure_log(
                log_directory, f'{self.run_id}_mdb_reader_{reader}',
                [f'Datei: {path}', f'Tabelle: {selected_table}', safe_exception_report(error)],
            )
            self._log(f'MDB Reader {reader} konnte die Tabelle "{selected_table}" nicht lesen', level='WARN')
            if details is not None:
                self._log(f'MDB Reader {reader}: Technische Details: {details}')

        def missing_decoded_columns(decoded: set[str]) -> list[str]:
            decoded_identity = {str(value).strip().rstrip("\x00").casefold() for value in decoded}
            return [
                column for column in target_columns
                if column.strip().rstrip("\x00").casefold() not in decoded_identity
            ]

        def load_mode(
            mode: str, destination: str
        ) -> tuple[int, dict[str, int], dict[str, int], set[str]]:
            self._store().drop(destination)
            created = False
            total_rows = 0
            selected_counts: dict[str, int] = {}
            all_counts: dict[str, int] = {}
            decoded_columns: set[str] = set()
            metadata_aliases = None
            source_columns = list(dict.fromkeys(known_source_columns or [*target_columns, *(settings.get("discovered_columns", []) or [])]))
            previous_aliases: dict[str, str] = {}
            reserved = protect_source_column_names(source_columns)
            metadata_requested = system_source_columns(settings)
            iterator = None
            try:
                self._check_cancelled()
                if mode == "ado-oledb":
                    iterator = iter_mdb_ado_chunks(
                        path,
                        selected_table,
                        selected_columns=selected_columns or None,
                        chunk_size=self.chunk_size,
                        row_limit=preview_limit,
                        check_cancelled=self._check_cancelled,
                    )
                else:
                    iterator = iter_mdb_worker_chunks(
                        path,
                        selected_table,
                        selected_columns=selected_columns or None,
                        chunk_size=self.chunk_size,
                        row_limit=preview_limit,
                        mode=mode,
                        check_cancelled=self._check_cancelled,
                    )

                for chunk in iterator:
                    self._check_cancelled()
                    current_selected_counts = mdb_non_empty_counts(chunk)
                    current_all_counts = dict(chunk.attrs.get("mdb_all_non_empty_counts", {}) or current_selected_counts)
                    decoded_columns.update(
                        str(value)
                        for value in (chunk.attrs.get("mdb_decoded_columns", []) or current_selected_counts.keys())
                    )
                    for name, count in current_selected_counts.items():
                        selected_counts[name] = selected_counts.get(name, 0) + int(count)
                    for name, count in current_all_counts.items():
                        all_counts[name] = all_counts.get(name, 0) + int(count)

                    source_columns = list(dict.fromkeys([
                        *source_columns, *chunk.columns,
                        *(chunk.attrs.get("mdb_decoded_columns", []) or []), *current_all_counts,
                    ]))
                    aliases = dict(zip(source_columns, protect_source_column_names(source_columns)))
                    if any(aliases.get(name) != alias for name, alias in previous_aliases.items()):
                        raise ValueError("MDB-Quellspalten wurden nachträglich erweitert und kollidieren mit einem importierten Spaltennamen. Spaltenstruktur erneut ermitteln")
                    previous_aliases.update({str(name): aliases[str(name)] for name in chunk.columns})
                    aliases_by_table[destination] = aliases
                    chunk = chunk.rename(columns=aliases)
                    if metadata_aliases is None:
                        metadata_aliases = service_column_aliases([*reserved, *chunk.columns], metadata_requested)
                    elif any(name.casefold() in {str(column).casefold() for column in chunk.columns}
                             for name in metadata_aliases.values()):
                        raise ValueError("MDB-Quellspalte kollidiert mit einer zusätzlichen Service-Spalte. Spaltenstruktur erneut ermitteln")
                    chunk = attach_provenance(
                        source_frame_as_text(chunk),
                        source_file=path.name,
                        source_path=str(path),
                        source_rows=range(total_rows + 1, total_rows + len(chunk) + 1),
                        source_table=selected_table,
                    )
                    if settings.get("add_source_file_column", False):
                        chunk[metadata_aliases[QUELLDATEI]] = path.name
                    if settings.get("add_source_path_column", False):
                        chunk[metadata_aliases[QUELLPFAD]] = str(path)
                    if settings.get("add_source_table_column", False):
                        chunk[metadata_aliases[QUELLTABELLE]] = selected_table
                    self._store().append_frame(destination, chunk, create=not created)
                    created = True
                    total_rows += len(chunk)
                    self._report_task_progress(
                        max(1, total_rows),
                        max(1, total_rows),
                        f"MDB-Zeilen auf Datenträger geschrieben: {total_rows}",
                    )

                if not created:
                    aliases_by_table[destination] = dict(zip(source_columns, protect_source_column_names(source_columns)))
                    columns = protect_source_column_names(target_columns, source_columns=source_columns)
                    columns.extend(service_column_aliases(reserved, metadata_requested).values())
                    self._store().append_frame(destination, source_frame_as_text(pd.DataFrame(columns=columns)), create=True)
                return total_rows, selected_counts, all_counts, decoded_columns
            except Exception:
                self._store().drop(destination)
                raise
            finally:
                close = getattr(iterator, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception as exc:
                        log_ignored_exception("MDB-Reader konnte nicht geschlossen werden", exc)

        primary_error: Exception | None = None
        try:
            if not reader1_runtime_safe():
                raise MDBContentError(reader1_skip_reason())
            total_rows, non_empty_counts, all_non_empty_counts, decoded_columns = load_mode("standard", table_name)
            reader_mode = "access-parser/standard"
        except ScenarioCancelled:
            raise
        except Exception as exc:
            primary_error = exc
            total_rows = 0
            non_empty_counts = {}
            all_non_empty_counts = {}
            decoded_columns = set()
            reader_mode = "access-parser/error"
            if not reader1_runtime_safe():
                self._log(str(exc))
            else:
                report_reader_failure("1 (access-parser)", exc)

        substantive_cells = int(sum(non_empty_counts.values()))
        all_substantive_cells = int(sum(all_non_empty_counts.values()))
        missing_decoded = missing_decoded_columns(decoded_columns) if total_rows > 0 else []

        retry_legacy = primary_error is None and total_rows > 0 and (bool(missing_decoded) or all_substantive_cells == 0)
        if retry_legacy:
            if missing_decoded:
                self._log(
                    "MDB Reader 1 konnte ausgewählte Spalten nicht dekodieren; interner Kompatibilitätsmodus wird versucht: "
                    + ", ".join(missing_decoded)
                )
            else:
                self._log("MDB Reader 1 ergab nur leere Werte; interner Kompatibilitätsmodus wird versucht")

            legacy_table = self._store().new_name(f"{table_name}_legacy_retry")
            if legacy_table == table_name:
                legacy_table = self._store().new_name(f"{table_name}_legacy_retry_2")
            try:
                legacy_rows, legacy_counts, legacy_all_counts, legacy_decoded = load_mode(
                    "legacy-null-bitmap", legacy_table
                )
                legacy_substantive = int(sum(legacy_counts.values()))
                legacy_all_substantive = int(sum(legacy_all_counts.values()))
                legacy_missing = missing_decoded_columns(legacy_decoded) if legacy_rows > 0 else list(target_columns)

                if all_substantive_cells == 0 and legacy_rows == total_rows and legacy_all_substantive > all_substantive_cells:
                    self._store().drop(table_name)
                    table_name = legacy_table
                    total_rows = legacy_rows
                    non_empty_counts = legacy_counts
                    all_non_empty_counts = legacy_all_counts
                    decoded_columns = legacy_decoded
                    substantive_cells = legacy_substantive
                    all_substantive_cells = legacy_all_substantive
                    missing_decoded = legacy_missing
                    reader_mode = "access-parser/legacy-null-bitmap"
                elif missing_decoded and legacy_rows == total_rows:
                    recovered = [column for column in missing_decoded if column not in legacy_missing]
                    if recovered:
                        primary_ref = self._store().ref(table_name)
                        legacy_ref = self._store().ref(legacy_table)
                        with self._store().connect() as connection:
                            for column in recovered:
                                primary_name = aliases_by_table[table_name].get(column, column)
                                legacy_name = aliases_by_table[legacy_table].get(column, column)
                                q_column = quote_identifier(primary_ref.physical_column(primary_name))
                                q_legacy_column = quote_identifier(legacy_ref.physical_column(legacy_name))
                                connection.execute(
                                    f"UPDATE {quote_identifier(table_name)} "
                                    f"SET {q_column} = ("
                                    f"SELECT {q_legacy_column} FROM {quote_identifier(legacy_table)} "
                                    f"WHERE {quote_identifier(legacy_table)}.rowid = {quote_identifier(table_name)}.rowid"
                                    f")"
                                )
                        for column in recovered:
                            non_empty_counts[column] = int(legacy_counts.get(column, 0))
                        decoded_columns.update(recovered)
                        substantive_cells = int(sum(non_empty_counts.values()))
                        missing_decoded = missing_decoded_columns(decoded_columns)
                        reader_mode = "access-parser/standard+legacy-recovery"
                        self._log("MDB Reader 1 hat im Kompatibilitätsmodus Spalten wiederhergestellt: " + ", ".join(recovered))
                    self._store().drop(legacy_table)
                else:
                    self._store().drop(legacy_table)
            except ScenarioCancelled:
                self._store().drop(legacy_table)
                self._store().drop(table_name)
                raise
            except Exception as exc:
                self._store().drop(legacy_table)
                report_reader_failure("1 (Kompatibilitätsmodus)", exc)

        needs_alternative_reader = primary_error is not None or (
            total_rows > 0 and (bool(missing_decoded) or all_substantive_cells == 0)
        )

        if needs_alternative_reader:
            self._report_task_progress(2, 5, "Alternativer MDB-Reader ADO/Jet/ACE wird versucht")
            self._log("MDB Reader 2 (ADO/Jet/ACE) wird gestartet")
            ado_table = self._store().new_name(f"{table_name}_ado_retry")
            if ado_table == table_name:
                ado_table = self._store().new_name(f"{table_name}_ado_retry_2")
            try:
                ado_rows, ado_counts, ado_all_counts, ado_decoded = load_mode("ado-oledb", ado_table)
                ado_missing = missing_decoded_columns(ado_decoded) if ado_rows > 0 else []
                ado_substantive = int(sum(ado_counts.values()))

                if ado_rows <= 0:
                    raise MDBContentError("ADO/Jet/ACE hat keine Datenzeilen zurückgegeben")
                if ado_missing:
                    raise MDBContentError(
                        "ADO/Jet/ACE hat folgende ausgewählte Spalten nicht geliefert: " + ", ".join(ado_missing)
                    )
                if ado_substantive <= 0:
                    raise MDBContentError(
                        f"ADO/Jet/ACE erkannte {ado_rows} Datensätze, lieferte aber keine Zellinhalte"
                    )

                self._store().drop(table_name)
                table_name = ado_table
                total_rows = ado_rows
                non_empty_counts = ado_counts
                all_non_empty_counts = ado_all_counts
                decoded_columns = ado_decoded
                substantive_cells = ado_substantive
                all_substantive_cells = int(sum(ado_all_counts.values()))
                missing_decoded = []
                reader_mode = "ado-oledb-fallback"
                needs_alternative_reader = False
                self._log("MDB Reader 2 (ADO/Jet/ACE) hat die Tabelle erfolgreich gelesen")
            except ScenarioCancelled:
                self._store().drop(ado_table)
                self._store().drop(table_name)
                raise
            except Exception as exc:
                self._store().drop(ado_table)
                report_reader_failure("2 (ADO/Jet/ACE)", exc)

        if needs_alternative_reader:
            self._report_task_progress(3, 5, "Alternativer MDB-Reader ODBC/ACE wird versucht")
            self._log("MDB Reader 3 (ODBC/ACE) wird gestartet")
            odbc_table = self._store().new_name(f"{table_name}_odbc_retry")
            if odbc_table == table_name:
                odbc_table = self._store().new_name(f"{table_name}_odbc_retry_2")
            try:
                odbc_rows, odbc_counts, odbc_all_counts, odbc_decoded = load_mode("odbc-ace", odbc_table)
                odbc_missing = missing_decoded_columns(odbc_decoded) if odbc_rows > 0 else []
                odbc_substantive = int(sum(odbc_counts.values()))

                if odbc_rows <= 0:
                    raise MDBContentError("ODBC/ACE hat keine Datenzeilen zurückgegeben")
                if odbc_missing:
                    raise MDBContentError(
                        "ODBC/ACE hat folgende ausgewählte Spalten nicht geliefert: " + ", ".join(odbc_missing)
                    )
                if odbc_substantive <= 0:
                    raise MDBContentError(
                        f"ODBC/ACE erkannte {odbc_rows} Datensätze, lieferte aber ebenfalls keine Zellinhalte"
                    )

                self._store().drop(table_name)
                table_name = odbc_table
                total_rows = odbc_rows
                non_empty_counts = odbc_counts
                all_non_empty_counts = odbc_all_counts
                decoded_columns = odbc_decoded
                substantive_cells = odbc_substantive
                all_substantive_cells = int(sum(odbc_all_counts.values()))
                missing_decoded = []
                reader_mode = "odbc-ace-fallback"
                self._log("MDB Reader 3 (ODBC/ACE) hat die Tabelle erfolgreich gelesen")
            except ScenarioCancelled:
                self._store().drop(odbc_table)
                self._store().drop(table_name)
                raise
            except Exception as odbc_exc:
                self._store().drop(odbc_table)
                self._store().drop(table_name)
                report_reader_failure("3 (ODBC/ACE)", odbc_exc)
                raise MDBContentError(mdb_failure_message(str(path), selected_table, primary_error)) from odbc_exc

        self._log(
            f"MDB-Dekodierung: Reader={reader_mode}; nicht leere ausgewählte Zellen={substantive_cells}; "
            + "; ".join(f"{name}={count}" for name, count in non_empty_counts.items())
        )
        self._report_task_progress(4, 5, f"MDB-Tabelle gelesen: {total_rows} Zeilen")
        ref = self._store().ref(table_name)
        self._report_task_progress(5, 5, f"MDB-Tabelle bereit: {selected_table}")
        self._log(f"MDB-Tabelle gelesen: {selected_table}; Zeilen: {ref.row_count}; Spalten: {len(ref.columns)}")
        return ref
