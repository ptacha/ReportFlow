from __future__ import annotations
import io
import itertools
import os
import zipfile
from pathlib import Path
from typing import Any, Iterable
import pandas as pd
from ..columns import normalize_column_names, normalize_source_column_names, protect_source_column_names, row_is_blank
from ..io_diagnostics import excel_format_error, file_access_error
from ..disk_table import DiskTableRef
from ..provenance import attach_provenance
from ..source_text import source_frame_as_text, source_rows_as_text_frame
from ..zip_member_identity import select_zip_member, zip_member_name
from ..system_columns import QUELLBLATT, QUELLDATEI, QUELLPFAD, service_column_aliases, system_source_columns


def _open_excel_workbook(loader, *args, source_path, parser_errors=(zipfile.BadZipFile,), **kwargs):
    try:
        return loader(*args, **kwargs)
    except PermissionError as exc:
        raise file_access_error(str(source_path)) from exc
    except parser_errors as exc:
        raise excel_format_error(str(source_path)) from exc

def _build_excel_dataframe(rows, columns, settings=None):
    clean_columns, clean_rows = _reconcile_excel_row_width(columns, rows, strict=_strict_excel_structure(settings))
    return source_rows_as_text_frame(clean_rows, clean_columns)

def _require_excel_sheet_name(available_names, requested_name, *, known_sheet_names=()):
    names = [str(name) for name in available_names]
    # Existing worksheet names are literal identities, including edge spaces.
    requested = '' if requested_name is None else str(requested_name)
    if not names:
        raise ValueError('Die Excel-Arbeitsmappe enthält kein Arbeitsblatt')
    if not requested:
        return names[0]
    if requested in names:
        return requested
    if requested.isdecimal() and requested not in known_sheet_names:
        index = int(requested)
        if 0 <= index < len(names):
            return names[index]
    raise ValueError(f"Das ausgewählte Excel-Arbeitsblatt '{requested}' ist nicht vorhanden. Verfügbar: {', '.join(names)}")

def _read_xls_row_values(sheet, row_index, workbook=None, xlrd_module=None):
    if xlrd_module is None:
        try:
            import xlrd as xlrd_module
        except ImportError:
            xlrd_module = None
    raw_values = None
    row_values = getattr(sheet, 'row_values', None)
    if callable(row_values):
        try:
            raw_values = list(row_values(row_index))
        except (AttributeError, TypeError, ValueError, IndexError):
            raw_values = None
    try:
        declared_columns = int(getattr(sheet, 'ncols', 0))
    except (TypeError, ValueError):
        declared_columns = 0
    column_count = max(declared_columns, len(raw_values or []))
    result = []
    for column_index in range(column_count):
        cell = None
        cell_reader = getattr(sheet, 'cell', None)
        if callable(cell_reader):
            try:
                cell = cell_reader(row_index, column_index)
            except (AttributeError, TypeError, ValueError, IndexError):
                cell = None
        if cell is not None:
            value = getattr(cell, 'value', None)
            cell_type = getattr(cell, 'ctype', None)
        else:
            value = raw_values[column_index] if raw_values is not None and column_index < len(raw_values) else None
            cell_type = None
        if xlrd_module is not None and cell_type == getattr(xlrd_module, 'XL_CELL_DATE', object()):
            time_only = 0 <= value < 1
            converter = getattr(xlrd_module, 'xldate_as_datetime', None)
            if converter is not None:
                value = converter(value, int(getattr(workbook, 'datemode', 0)))
                if time_only:
                    value = value.time()
            else:
                parts = xlrd_module.xldate_as_tuple(value, int(getattr(workbook, 'datemode', 0)))
                from datetime import datetime, time
                value = time(*parts[3:]) if time_only else datetime(*parts)
        elif xlrd_module is not None and cell_type == getattr(xlrd_module, 'XL_CELL_BOOLEAN', object()):
            value = bool(value)
        elif xlrd_module is not None and cell_type == getattr(xlrd_module, 'XL_CELL_ERROR', object()):
            errors = getattr(xlrd_module, 'error_text_from_code', {})
            if value not in errors:
                raise ValueError(f'Unbekannter Excel-Fehlercode in Zeile {row_index + 1}, Spalte {column_index + 1}: {value}')
            value = errors[value]
        result.append(value)
    return result

def _reconcile_excel_row_width(columns, rows, strict=True):
    clean_columns = [str(column) for column in columns]
    clean_rows = [list(row) for row in rows]
    actual_width = max((len(row) for row in clean_rows), default=len(clean_columns))
    if actual_width > len(clean_columns):
        if strict:
            raise ValueError(f'Excel-Struktur stimmt nicht überein: Kopfzeile {len(clean_columns)} Spalten, Datenzeile bis zu {actual_width} Spalten')
        for index in range(len(clean_columns), actual_width):
            clean_columns.append(f'Spalte_{index + 1}')
    width = len(clean_columns)
    return (clean_columns, [row[:width] + [None] * max(0, width - len(row)) for row in clean_rows])

def _strict_excel_structure(settings):
    if not isinstance(settings, dict):
        return True
    value = settings.get('structure_mode', settings.get('schema_mode', settings.get('mode', 'strict')))
    return str(value).strip().lower() not in {'flexible', 'flexibel', 'union', 'erweitern', 'false', '0'}

class ExcelInputTaskRuntimeMixin:

    def _excel_load(self, step: dict[str, Any]) -> DiskTableRef:
        from app.excel_compat import import_openpyxl
        import tempfile
        load_workbook = import_openpyxl().load_workbook
        settings = step.get('settings', {})
        if step.get('inputs') or settings.get('files'):
            raise ValueError('Für diese Aufgabe genau eine Excel-Datei direkt auswählen')
        references = self._table_references(step, {'.xlsx', '.xls'})
        if not references:
            raise FileNotFoundError('Keine Excel-Datei gefunden. Pfad und Dateiendung (.xls/.xlsx) prüfen')
        if len(references) != 1:
            raise ValueError('Mehrere Excel-Dateien gefunden. Genau eine Excel-Datei auswählen')
        table_name = self._store().new_name(str(step.get('output') or 'excel_load'))
        created = False
        total_rows = 0
        limit = self._preview_limit()
        header_mode = str(settings.get('header_mode', 'first_row')).lower()
        custom_columns = [str(value) for value in settings.get('custom_columns', [])]
        requested_sheet = settings.get('sheet', '')
        known_sheet_names = settings.get('discovered_sheets') or ()
        all_sheets = bool(settings.get('all_sheets', False))
        all_sheets_structure_mode = str(settings.get('all_sheets_structure_mode', 'strict') or 'strict').lower()
        expected_sheet_columns: list[str] | None = None
        excel_progress_total = 0
        metadata_settings = {**settings, 'add_source_sheet_column': settings.get('add_source_sheet_column', all_sheets)}
        metadata_requested = system_source_columns(metadata_settings)
        metadata_aliases: dict[str, str] = {}
        metadata_columns: list[str] = []
        source_column_context: list[str] = []

        def metadata_names(header_rows):
            reserved = list(settings.get('discovered_columns', []) or [])
            for header in header_rows:
                raw = header if header_mode in {'first_row', 'header', 'yes'} else (custom_columns or [''] * len(header))
                columns = normalize_column_names(raw)
                source_column_context.extend(column for column in columns if column not in source_column_context)
            metadata_columns[:] = protect_source_column_names(source_column_context)
            reserved.extend(metadata_columns)
            return service_column_aliases(reserved, metadata_requested)

        def process_rows(
            rows: Iterable[Iterable[Any]],
            source_name: str,
            source_path: str,
            sheet_name: str,
            *,
            archive_path: str = "",
            archive_member: str = "",
        ) -> int:
            nonlocal created, total_rows, expected_sheet_columns, excel_progress_total
            raw_iterator = iter(rows)
            if header_mode in {'first_row', 'header', 'yes'}:
                header_values = list(next(raw_iterator, []) or [])
                columns = normalize_source_column_names(header_values, source_columns=source_column_context)
                iterator = enumerate(raw_iterator, start=2)
            elif header_mode in {'no_header', 'none', 'no'}:
                first_row = list(next(raw_iterator, []) or [])
                columns = normalize_source_column_names(custom_columns or [''] * len(first_row), source_columns=source_column_context)
                iterator = itertools.chain([(1, first_row)], enumerate(raw_iterator, start=2))
            else:
                raise ValueError('Gespeicherte Kopfzeileneinstellung ist ungültig. Kopfzeile erneut auswählen')
            if all_sheets:
                if all_sheets_structure_mode not in {'strict', 'flexible'}:
                    raise ValueError('Ungültiger Modus für die Spaltenstruktur der Excel-Blätter')
                if expected_sheet_columns is None:
                    expected_sheet_columns = list(columns)
                elif all_sheets_structure_mode == 'strict' and list(columns) != expected_sheet_columns:
                    raise ValueError(f"Tabellenblatt '{sheet_name}' besitzt eine abweichende Spaltenstruktur. Im Modus 'Streng' müssen Namen und Reihenfolge aller Spalten identisch sein")
            batch: list[list[Any]] = []
            batch_row_numbers: list[int] = []
            written = 0

            def flush_batch() -> None:
                nonlocal created, batch, batch_row_numbers
                if not batch:
                    return
                frame = _build_excel_dataframe(batch, columns, None)
                frame = source_frame_as_text(frame.reindex(columns=list(dict.fromkeys([*metadata_columns, *frame.columns]))))
                frame = attach_provenance(
                    frame,
                    source_file=source_name,
                    source_path=source_path,
                    source_rows=batch_row_numbers,
                    source_sheet=sheet_name,
                    archive_path=archive_path,
                    archive_member=archive_member,
                )
                if settings.get('add_source_file_column', False):
                    frame[metadata_aliases[QUELLDATEI]] = source_name
                if settings.get('add_source_path_column', False):
                    frame[metadata_aliases[QUELLPFAD]] = source_path
                if settings.get('add_source_sheet_column', all_sheets):
                    frame[metadata_aliases[QUELLBLATT]] = sheet_name
                self._store().append_frame(table_name, frame, create=not created)
                created = True
                batch = []
                batch_row_numbers = []

            for physical_row, raw_row in iterator:
                self._check_cancelled()
                values = list(raw_row)
                if not values or row_is_blank(values):
                    continue
                if len(values) > len(columns):
                    columns.extend(normalize_column_names([''] * (len(values) - len(columns)), existing=columns))
                    for existing_row in batch:
                        existing_row.extend([None] * (len(columns) - len(existing_row)))
                if len(values) < len(columns):
                    values.extend([None] * (len(columns) - len(values)))
                batch.append(values[:len(columns)])
                batch_row_numbers.append(int(physical_row))
                written += 1
                total_rows += 1
                if excel_progress_total > 0 and self._is_progress_checkpoint(total_rows, excel_progress_total, interval=100):
                    self._report_task_progress(min(total_rows, excel_progress_total), excel_progress_total, f'Excel-Zeilen gelesen: {min(total_rows, excel_progress_total)}/{excel_progress_total}')
                if len(batch) >= self.chunk_size:
                    flush_batch()
                if limit is not None and total_rows >= limit:
                    break
            flush_batch()
            return written
        for file_index, reference in enumerate(references, start=1):
            self._check_cancelled()
            self.current_source_label = str(reference.get('path') or f"{reference.get('archive_path', '')}::{reference.get('member_path', '')}")
            temp_path: Path | None = None
            preview_excel_bytes: bytes | None = None
            provenance_archive_path = ''
            provenance_archive_member = ''
            if reference['kind'] == 'file':
                path = self._register_source_file(reference['path'])
                local_path: Path | None = path
                source_suffix = path.suffix.lower()
                source_name = path.name
                source_path = str(path)
            else:
                archive_path = self._register_source_file(reference['archive_path'])
                member_path = reference['member_path']
                source_suffix = Path(member_path).suffix.lower()
                source_name = Path(member_path).name
                source_path = f'{archive_path}::{member_path}'
                provenance_archive_path = str(archive_path)
                provenance_archive_member = zip_member_name(str(member_path))
                if self.preview_mode and source_suffix in {'.xls', '.xlsx'}:
                    with zipfile.ZipFile(archive_path, 'r') as archive:
                        preview_excel_bytes = archive.read(select_zip_member(archive, member_path))
                    local_path = None
                else:
                    temp_dir = self.repository.cache_dir(self.scenario_id) / self.run_id / 'excel_sources'
                    temp_dir.mkdir(parents=True, exist_ok=True)
                    fd, tmp = tempfile.mkstemp(suffix=source_suffix, dir=temp_dir)
                    os.close(fd)
                    temp_path = Path(tmp)
                    with zipfile.ZipFile(archive_path, 'r') as archive, archive.open(select_zip_member(archive, member_path), 'r') as source_handle, temp_path.open('wb') as target_handle:
                        while True:
                            block = source_handle.read(1024 * 1024)
                            if not block:
                                break
                            target_handle.write(block)
                    local_path = temp_path
            try:
                file_rows = 0
                if source_suffix == '.xlsx':
                    if self.preview_mode:
                        if preview_excel_bytes is None:
                            if local_path is None or not local_path.is_file():
                                raise FileNotFoundError(f'Excel-Vorschau: Quelldatei nicht mehr verfügbar: {source_path}')
                            preview_excel_bytes = local_path.read_bytes()
                        workbook = _open_excel_workbook(load_workbook, io.BytesIO(preview_excel_bytes), source_path=source_path, read_only=True, data_only=True)
                    else:
                        if local_path is None:
                            raise FileNotFoundError(f'Excel-Quelldatei nicht verfügbar: {source_path}')
                        workbook = _open_excel_workbook(load_workbook, local_path, source_path=source_path, read_only=True, data_only=True)
                    try:
                        sheet_names = workbook.sheetnames if all_sheets else [
                            _require_excel_sheet_name(workbook.sheetnames, requested_sheet, known_sheet_names=known_sheet_names)
                        ]
                        metadata_aliases = metadata_names(
                            next(workbook[name].iter_rows(min_row=1, max_row=1, values_only=True), ())
                            for name in sheet_names
                        )
                        header_rows = 1 if header_mode in {'first_row', 'header', 'yes'} else 0
                        excel_progress_total = sum((max(0, int(workbook[_require_excel_sheet_name(workbook.sheetnames, sheet_name)].max_row or 0) - header_rows) for sheet_name in sheet_names))
                        if limit is not None:
                            excel_progress_total = min(excel_progress_total, max(0, int(limit)))
                        if excel_progress_total > 0:
                            self._report_task_progress(0, excel_progress_total, f'Excel-Zeilen gelesen: 0/{excel_progress_total}')
                        for sheet_name in sheet_names:
                            file_rows += process_rows(
                                workbook[_require_excel_sheet_name(workbook.sheetnames, sheet_name)].iter_rows(values_only=True),
                                source_name, source_path, sheet_name,
                                archive_path=provenance_archive_path, archive_member=provenance_archive_member,
                            )
                            if limit is not None and total_rows >= limit:
                                break
                    finally:
                        workbook.close()
                else:
                    import xlrd
                    if self.preview_mode:
                        if preview_excel_bytes is None:
                            if local_path is None or not local_path.is_file():
                                raise FileNotFoundError(f'Excel-Vorschau: Quelldatei nicht mehr verfügbar: {source_path}')
                            preview_excel_bytes = local_path.read_bytes()
                        workbook = _open_excel_workbook(xlrd.open_workbook, source_path=source_path, parser_errors=(getattr(xlrd, 'XLRDError', zipfile.BadZipFile),), file_contents=preview_excel_bytes, on_demand=True)
                    else:
                        if local_path is None:
                            raise FileNotFoundError(f'Excel-Quelldatei nicht verfügbar: {source_path}')
                        workbook = _open_excel_workbook(xlrd.open_workbook, str(local_path), source_path=source_path, parser_errors=(getattr(xlrd, 'XLRDError', zipfile.BadZipFile),), on_demand=True)
                    try:
                        if all_sheets:
                            sheet_indexes = list(range(workbook.nsheets))
                        else:
                            available_names = workbook.sheet_names()
                            sheet_name = _require_excel_sheet_name(
                                available_names, requested_sheet, known_sheet_names=known_sheet_names,
                            )
                            sheet_indexes = [available_names.index(sheet_name)]
                        metadata_aliases = metadata_names(
                            _read_xls_row_values(workbook.sheet_by_index(index), 0, workbook)
                            if workbook.sheet_by_index(index).nrows else []
                            for index in sheet_indexes
                        )
                        header_rows = 1 if header_mode in {'first_row', 'header', 'yes'} else 0
                        excel_progress_total = sum((max(0, int(workbook.sheet_by_index(sheet_index).nrows) - header_rows) for sheet_index in sheet_indexes))
                        if limit is not None:
                            excel_progress_total = min(excel_progress_total, max(0, int(limit)))
                        if excel_progress_total > 0:
                            self._report_task_progress(0, excel_progress_total, f'Excel-Zeilen gelesen: 0/{excel_progress_total}')
                        for sheet_index in sheet_indexes:
                            sheet_obj = workbook.sheet_by_index(sheet_index)
                            file_rows += process_rows(
                                (_read_xls_row_values(sheet_obj, row_index, workbook) for row_index in range(sheet_obj.nrows)),
                                source_name, source_path, sheet_obj.name,
                                archive_path=provenance_archive_path, archive_member=provenance_archive_member,
                            )
                            workbook.unload_sheet(sheet_index)
                            if limit is not None and total_rows >= limit:
                                break
                    finally:
                        workbook.release_resources()
                self._log(f'Excel-Datei gelesen: {source_path} | Zeilen: {file_rows} | Gesamt: {total_rows}')
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
            self._report_task_progress(file_index, len(references), f'Excel-Dateien geladen: {file_index}/{len(references)}')
            if limit is not None and total_rows >= limit:
                break
        if not created:
            raise ValueError('Excel-Datei enthält keine Datenzeilen. Tabellenblatt und Kopfzeile prüfen')
        ref = self._store().ref(table_name)
        self._log(f'Geladene Excel-Tabellenblätter: Zeilen: {ref.row_count}')
        return ref
