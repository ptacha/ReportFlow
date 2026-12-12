from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterator

from app.disk_table import RunTableStore
from app.excel_snapshot import is_transient_excel_path
from app.system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD, find_column
from app.zip_member_identity import zip_member_reference_from_virtual


def checkpoint_file_references(
    database: str | Path,
    table_name: str,
    extensions: set[str],
    *,
    allow_zip: bool = False,
    limit: int | None = None,
    resolve_path: Callable[[str | Path], Path] | None = None,
) -> list[dict[str, str]]:
    """Compatibility list API; retain bulk reads for complete non-GUI consumers."""
    maximum = None if limit is None else max(1, int(limit))
    return list(_iter_checkpoint_references(database, table_name, extensions, allow_zip=allow_zip,
        limit=maximum, resolve_path=resolve_path, row_batch_size=maximum))


def iter_checkpoint_file_references(
    database: str | Path,
    table_name: str,
    extensions: set[str],
    *,
    allow_zip: bool = False,
    limit: int | None = None,
    resolve_path: Callable[[str | Path], Path] | None = None,
    report_progress: Callable[[dict[str, Any]], None] | None = None,
) -> Iterator[dict[str, str]]:
    """Pull one checkpoint row at a time; close when the consumer stops early."""
    return _iter_checkpoint_references(database, table_name, extensions, allow_zip=allow_zip,
        limit=limit, resolve_path=resolve_path, row_batch_size=1, report_progress=report_progress)


def _iter_checkpoint_references(
    database: str | Path,
    table_name: str,
    extensions: set[str],
    *,
    allow_zip: bool,
    limit: int | None,
    resolve_path: Callable[[str | Path], Path] | None,
    row_batch_size: int | None,
    report_progress: Callable[[dict[str, Any]], None] | None = None,
) -> Iterator[dict[str, str]]:
    maximum = None if limit is None else max(0, int(limit))
    if maximum == 0:
        return
    database_path = resolve_path(database) if resolve_path is not None else Path(database)
    rows_read = 0

    def report(phase: str) -> None:
        if report_progress is not None:
            report_progress({"phase": phase, "path": str(database_path), "checkpoint_rows": rows_read})

    report("checkpoint_stat")
    if not str(table_name).strip() or not database_path.is_file():
        raise ValueError(
            "Für die ausgewählte Dateiliste ist noch keine gespeicherte Ergebnistabelle verfügbar. "
            "Die vorherige Aufgabe zuerst ausführen oder eine Vorschau erzeugen"
        )

    normalized_extensions = {str(value).lower() for value in extensions}
    report("checkpoint_open")
    store = RunTableStore(database_path)
    chunks = None
    try:
        report("checkpoint_schema")
        ref = store.ref(str(table_name))
        path_column = find_column(ref.columns, VOLLSTAENDIGER_PFAD)
        archive_column = find_column(ref.columns, ARCHIVPFAD)
        member_column = find_column(ref.columns, PFAD_IM_ARCHIV)
        seen: set[tuple[str, ...]] = set()

        zip_columns = bool(allow_zip and archive_column and member_column)
        if not path_column and not zip_columns:
            requirement = (
                f"'{VOLLSTAENDIGER_PFAD}' oder '{ARCHIVPFAD}'/'{PFAD_IM_ARCHIV}'"
                if allow_zip
                else f"'{VOLLSTAENDIGER_PFAD}'"
            )
            raise ValueError(f"Die ausgewählte Dateiliste enthält keine geeignete Pfadangabe ({requirement})")

        # A table can mix physical paths and ZIP members. Preserve row order
        # and use a ZIP pair only when that particular row supplies one.
        requested = [column for column in (path_column, archive_column if zip_columns else None,
                                          member_column if zip_columns else None) if column]
        chunks = store.iter_chunks(ref, columns=requested, chunk_size=row_batch_size)
        while True:
            report("checkpoint_read")
            try:
                chunk = next(chunks)
            except StopIteration:
                break
            for values in chunk.itertuples(index=False, name=None):
                rows_read += 1
                report("checkpoint_row")
                # Preserve the same literal identities used by the runtimes.
                row = {column: str(value) if value is not None else ""
                       for column, value in zip(requested, values)}
                archive_path = row.get(archive_column, "") if zip_columns else ""
                member_path = row.get(member_column, "") if zip_columns else ""
                path_value = row.get(path_column, "") if path_column else ""
                if archive_path and member_path and Path(member_path).suffix.lower() in normalized_extensions:
                    # The visible member column retains its real ZIP name.
                    # A duplicate's stable identity lives in the virtual full
                    # path, exactly as in the CSV/XML execution runtimes.
                    member_path = zip_member_reference_from_virtual(archive_path, member_path, path_value)
                    if resolve_path is not None:
                        archive_path = str(resolve_path(archive_path))
                    key = ("zip", archive_path, member_path)
                    reference = {"kind": "zip", "archive_path": archive_path, "member_path": member_path}
                elif path_value and Path(path_value).suffix.lower() in normalized_extensions:
                    if Path(path_value).suffix.lower() in {".xls", ".xlsx"} and is_transient_excel_path(path_value):
                        continue
                    if resolve_path is not None:
                        path_value = str(resolve_path(path_value))
                    key = ("file", path_value)
                    reference = {"kind": "file", "path": path_value}
                else:
                    continue
                if key not in seen:
                    seen.add(key)
                    yield reference
                    if maximum is not None and len(seen) >= maximum:
                        return
    finally:
        if chunks is not None:
            chunks.close()
        store.close()
