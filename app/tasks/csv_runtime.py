from __future__ import annotations
import csv
import io
from pathlib import Path
from typing import Any, Iterable
import pandas as pd
from ..columns import normalize_column_names, normalize_source_column_names, protect_source_column_names, source_column_references
from ..core.csv_header_modes import normalize_csv_header_mode
from ..io_diagnostics import csv_read_error
from ..disk_table import DiskTableRef
from ..source_exclusions import ExclusionReport, SourceExclusionMatcher
from .csv_source_listing import empty_csv_merge_result, iter_csv_paths
from ..excel_snapshot import is_transient_excel_path
from ..provenance import attach_provenance, is_internal_provenance_column, provenance_logical_type_overrides, visible_columns
from ..system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, QUELLDATEI, QUELLPFAD, VOLLSTAENDIGER_PFAD, find_column
from ..text_encoding import normalize_encoding
from .csv_profile_runtime import CsvReferenceProfileMixin
from ..zip_member_identity import zip_member_name, zip_member_reference_from_virtual
from ..zip_pdf_source import pdf_source

class CsvTaskRuntimeMixin(CsvReferenceProfileMixin):

    @staticmethod
    def _normalize_encoding(value: Any) -> str:
        return normalize_encoding(value)

    @staticmethod
    def _normalize_delimiter(value: Any) -> str:
        delimiter = str(value or ';')
        return '\t' if delimiter.lower() in {'\\t', 'tab'} else delimiter

    def _iter_csv_reference_chunks(self, reference: dict[str, str], settings: dict[str, Any], index: int, common_columns: list[str] | None, row_limit: int | None=None, profile: dict[str, Any] | None=None, *, binary: Any = None, column_normalizer: Any = None, raw_columns_holder: list[str] | None = None) -> tuple[Iterable[pd.DataFrame], str, str, list[str]]:
        normalize_csv_header_mode(settings.get('header_mode', 'each_file'))
        profile = dict(profile or self._csv_reference_profile(reference, settings))
        requested_encoding = str(profile['requested_encoding'])
        detected_encoding = str(profile['detected_encoding'])
        source_name = str(profile['source_name'])
        source_path = str(profile['source_path'])
        leading_blank = int(profile['leading_blank'])
        delimiter = str(profile['delimiter'])
        sep_directive = bool(profile['sep_directive'])
        if profile.get('format_mode') == 'automatic':
            self._log(f'{source_name}: CSV-Format automatisch erkannt: Kodierung {detected_encoding}; Trennzeichen {repr(delimiter)}; Anführungszeichen {repr(profile["quote_character"])}; Kopfzeile {profile["header_mode"]}; geprüfte Datensätze {profile.get("sampled_records", 0)}')
        elif detected_encoding != requested_encoding:
            self._log(f'{source_name}: ausgewählte Kodierung {requested_encoding}, tatsächlich erkannt: {detected_encoding}')
        quote_character = str(profile['quote_character'])
        header_mode = normalize_csv_header_mode(profile['header_mode'])
        custom_columns = ([] if profile.get('format_mode') == 'automatic' else
                          [str(value) for value in settings.get('custom_columns', [])])
        structure_mode = str(settings.get('column_structure_mode', 'strict'))
        missing_value = self._missing_value_fill(settings)
        if header_mode == 'each_file':
            has_header = True
            supplied_names = None
        else:
            has_header = False
            supplied_names = custom_columns or None
        columns_holder: list[str] = []
        opened_binary = binary

        def update_columns(raw_columns: list[str]) -> None:
            if raw_columns_holder is not None:
                raw_columns_holder[:] = self._normalize_csv_runtime_columns(
                    normalize_column_names(raw_columns), settings, common_columns, source_path,
                )
            normalizer = column_normalizer or self._normalize_csv_source_columns
            columns_holder[:] = normalizer(raw_columns, settings, common_columns, source_path)

        def generator() -> Iterable[pd.DataFrame]:
            from contextlib import nullcontext
            nonlocal columns_holder
            source_context = (self._open_reference_binary(reference) if opened_binary is None
                              else nullcontext((opened_binary, source_name, source_path)))
            with source_context as (binary, _name, _path):
                text = io.TextIOWrapper(binary, encoding=detected_encoding, errors='strict', newline='')
                reader_kwargs: dict[str, Any] = {'delimiter': delimiter, 'strict': profile.get('format_mode') == 'automatic'}
                if quote_character:
                    reader_kwargs['quotechar'] = quote_character
                else:
                    reader_kwargs['quoting'] = csv.QUOTE_NONE
                reader = csv.reader(text, **reader_kwargs)
                skip_control = leading_blank + (1 if sep_directive else 0)
                skip_rows = max(0, int(settings.get('skip_rows', 0) or 0))
                raw_columns: list[str] | None = supplied_names
                header_pending = bool(has_header and raw_columns is None)
                columns_dirty = raw_columns is not None
                chunk_rows: list[list[Any]] = []
                chunk_line_numbers: list[int] = []
                produced = 0
                line_number = 0
                previous_reader_line = 0
                original_width: int | None = len(raw_columns) if raw_columns is not None else None
                wider_count = 0
                first_wider_line: int | None = None
                first_wider_width = 0
                for row in reader:
                    self._check_cancelled()
                    # csv.reader.line_num gives the last physical line; keep the first
                    # so quoted multiline records can be located in the source file.
                    line_number = previous_reader_line + 1
                    previous_reader_line = int(reader.line_num)
                    if skip_control:
                        skip_control -= 1
                        continue
                    if skip_rows:
                        skip_rows -= 1
                        continue
                    if not row:  # Пустая физическая строка != запись с пустыми полями.
                        continue
                    if header_pending:
                        raw_columns = list(row)
                        original_width = len(raw_columns)
                        header_pending = False
                        columns_dirty = True
                        continue
                    if raw_columns is None:
                        raw_columns = [''] * len(row)
                        original_width = len(raw_columns)
                        columns_dirty = True
                    expected = len(raw_columns)
                    if len(row) > expected:
                        if structure_mode != 'flexible':
                            raise ValueError(f'CSV-Datei konnte nicht gelesen werden: {source_path}\nBetroffene Zeile: {line_number}\nErwartete Felder: {expected}\nGefundene Felder: {len(row)}')
                        wider_count += 1
                        if first_wider_line is None:
                            first_wider_line = line_number
                            first_wider_width = len(row)
                        raw_columns.extend([''] * (len(row) - expected))
                        columns_dirty = True
                        for existing in chunk_rows:
                            existing.extend([missing_value] * (len(row) - len(existing)))
                    if len(row) < len(raw_columns):
                        if structure_mode != 'flexible':
                            raise ValueError(f'CSV-Datei konnte nicht gelesen werden: {source_path}\nBetroffene Zeile: {line_number}\nErwartete Felder: {len(raw_columns)}\nGefundene Felder: {len(row)}')
                        row = list(row) + [missing_value] * (len(raw_columns) - len(row))
                    if columns_dirty or not columns_holder:
                        update_columns(raw_columns)
                        columns_dirty = False
                    chunk_rows.append(list(row))
                    chunk_line_numbers.append(int(line_number))
                    produced += 1
                    if len(chunk_rows) >= self.chunk_size:
                        frame = pd.DataFrame(chunk_rows, columns=columns_holder)
                        yield attach_provenance(
                            frame,
                            source_file=source_name,
                            source_path=source_path,
                            source_rows=chunk_line_numbers,
                            archive_path=str(reference.get('archive_path', '')) if reference.get('kind') == 'zip' else '',
                            archive_member=zip_member_name(str(reference.get('member_path', ''))) if reference.get('kind') == 'zip' else '',
                        )
                        chunk_rows = []
                        chunk_line_numbers = []
                    if row_limit is not None and produced >= max(1, int(row_limit)):
                        break
                if raw_columns is not None and (not columns_holder):
                    update_columns(raw_columns)
                if chunk_rows:
                    frame = pd.DataFrame(chunk_rows, columns=columns_holder)
                    yield attach_provenance(
                        frame,
                        source_file=source_name,
                        source_path=source_path,
                        source_rows=chunk_line_numbers,
                        archive_path=str(reference.get('archive_path', '')) if reference.get('kind') == 'zip' else '',
                        archive_member=zip_member_name(str(reference.get('member_path', ''))) if reference.get('kind') == 'zip' else '',
                    )
                if structure_mode == 'flexible' and wider_count and (first_wider_line is not None):
                    base_width = int(original_width or 0)
                    displayed_columns = raw_columns_holder if column_normalizer is not None else columns_holder
                    generated = (displayed_columns or [])[base_width:first_wider_width]
                    generated_text = ', '.join(generated) if generated else f'Spalte_{base_width + 1}'
                    self._warn(f'{source_path}: {wider_count} Zeile(n) enthalten zusätzliche Felder. Erste betroffene Zeile: {first_wider_line}. Übernommene Spalten: {generated_text}')
        def guarded_chunks():
            try:
                yield from generator()
            except (UnicodeDecodeError, csv.Error) as exc:
                raise csv_read_error(exc, source_path, detected_encoding) from exc
        return (guarded_chunks(), source_name, source_path, columns_holder)

    def _csv_references(self, step: dict[str, Any], exclusions: SourceExclusionMatcher | None = None,
                        report: ExclusionReport | None = None,
    ) -> list[dict[str, str]]:
        self._report_task_progress(0, 0, 'CSV-Dateien werden gesucht')
        exclusions = exclusions or SourceExclusionMatcher(step.get('settings', {}), self._resolve)
        source_input = self._input(step, 'source')
        references: list[dict[str, str]] = []
        seen: set[tuple[str, ...]] = set()

        def add_reference(reference: dict[str, str]) -> bool:
            if reference['kind'] == 'file':
                value = str(reference['path'])
                if Path(value).suffix.lower() != '.csv':
                    return False
                if exclusions is not None:
                    reason = exclusions.reason(self._resolve(value))
                    if reason:
                        if report is not None:
                            report.record('file', self._resolve(value), reason)
                        return False
                key = ('file', value)
            else:
                archive_value = str(reference['archive_path'])
                member_value = str(reference['member_path'])
                if Path(member_value).suffix.lower() != '.csv':
                    return False
                key = ('zip', archive_value, member_value)
            if key not in seen:
                seen.add(key)
                references.append(reference)
            return self._preview_file_limit_reached(len(references))
        if isinstance(source_input, (pd.DataFrame, DiskTableRef)):
            self._log('CSV-Dateipfade werden aus der Dateiliste übernommen')
            columns = self._table_columns(source_input)
            archive_column = find_column(columns, ARCHIVPFAD)
            member_column = find_column(columns, PFAD_IM_ARCHIV)
            path_column = find_column(columns, VOLLSTAENDIGER_PFAD)
            processed = 0
            if isinstance(source_input, pd.DataFrame):
                source_input = self._persist_tabular_value(source_input, 'csv_paths')
            assert isinstance(source_input, DiskTableRef)
            if archive_column and member_column:
                requested = [archive_column, member_column, *([path_column] if path_column else [])]
                for values in self._iter_table_rows(source_input, requested):
                    archive_value, member_value = values[:2]
                    if archive_value is None or member_value is None:
                        continue
                    member_reference = zip_member_reference_from_virtual(str(archive_value), str(member_value),
                                                                         str(values[2] or '') if path_column else '')
                    processed += 1
                    if add_reference({'kind': 'zip', 'archive_path': str(archive_value), 'member_path': member_reference}):
                        break
                    if processed % 1000 == 0:
                        self._log(f'CSV-Dateipfade geprüft: {processed}; passend: {len(references)}')
            elif path_column:
                for value, in self._iter_table_rows(source_input, [path_column]):
                    if value is None or not str(value).strip():
                        continue
                    processed += 1
                    parsed = pdf_source(str(self._resolve(str(value))))
                    reference = ({'kind': 'zip', 'archive_path': parsed.archive,
                                  'member_path': parsed.member_reference or parsed.member} if parsed.archive else
                                 {'kind': 'file', 'path': str(value)})
                    if add_reference(reference):
                        break
                    if processed % 1000 == 0:
                        self._log(f'CSV-Dateipfade geprüft: {processed}; passend: {len(references)}')
            else:
                raise TypeError(f"Die Dateiliste muss '{VOLLSTAENDIGER_PFAD}' oder '{ARCHIVPFAD}'/'{PFAD_IM_ARCHIV}' enthalten. Vorherige Aufgabe oder Spalten prüfen")
        elif isinstance(source_input, (str, Path)):
            add_reference({'kind': 'file', 'path': str(source_input)})
        elif isinstance(source_input, (list, tuple, set)):
            self._log('CSV-Dateipfade werden aus der übergebenen Liste übernommen')
            for processed, value in enumerate(source_input, start=1):
                self._check_cancelled()
                if add_reference({'kind': 'file', 'path': str(value)}):
                    break
                if processed % 1000 == 0:
                    self._log(f'CSV-Dateipfade geprüft: {processed}; passend: {len(references)}')
        elif source_input is not None:
            raise TypeError('Ungültige Dateiliste. Dateiliste aus einer vorherigen Aufgabe auswählen')
        else:
            settings = step.get('settings', {})
            source = self._resolve(settings.get('source_directory', ''))
            if not source.exists() or not source.is_dir():
                raise FileNotFoundError(f'Ordner nicht gefunden: {source}. Ordnerpfad prüfen')
            recursive = bool(settings.get('recursive', True))
            include_hidden = bool(settings.get('include_hidden_files', True))
            mode_text = 'mit Unterordnern' if recursive else 'ohne Unterordner'
            self._log(f'CSV-Dateisuche gestartet: {source} | alle CSV-Dateien | {mode_text}')
            checked = 0
            unreadable_directories = 0

            def on_search_error(exc: OSError) -> None:
                nonlocal unreadable_directories
                self._check_cancelled()
                unreadable_directories += 1
                if unreadable_directories <= 20:
                    location = getattr(exc, 'filename', None) or source
                    self._warn(f'Ordner konnte nicht gelesen werden und wurde übersprungen: {location} ({exc})')

            for path in iter_csv_paths(
                source, check_cancelled=self._check_cancelled, is_hidden_or_dot_path=self._is_hidden_or_dot_path,
                recursive=recursive, include_hidden=include_hidden, exclusions=exclusions, report=report,
                on_error=on_search_error,
            ):
                self._check_cancelled()
                checked += 1
                if add_reference({'kind': 'file', 'path': str(path)}):
                    break
                if checked % 500 == 0:
                    self._log(f'CSV-Dateisuche: {checked} Dateien geprüft; passend: {len(references)}')
            if unreadable_directories > 20:
                self._warn(f'Weitere nicht lesbare Ordner wurden übersprungen: {unreadable_directories - 20}')
        references.sort(key=lambda reference: (str(reference.get('archive_path', reference.get('path', ''))).casefold(), str(reference.get('member_path', '')).casefold()))
        self._log(f'CSV-Dateipfade ermittelt: {len(references)}')
        self._report_task_progress(0, len(references), f'CSV-Dateien gelesen: 0/{len(references)}')
        return references

    def _prepare_columns(self, frame: pd.DataFrame, settings: dict[str, Any], source_name: str) -> pd.DataFrame | None:
        frame = frame.copy()
        frame.columns = normalize_column_names(frame.columns)
        provenance = [str(column) for column in frame.columns if is_internal_provenance_column(column)]
        selected = source_column_references(settings.get('selected_columns', []), settings.get('_source_column_context', settings.get('discovered_columns', [])))
        if selected:
            missing = [column for column in selected if column not in frame.columns]
            action = str(settings.get('missing_column_action', 'error'))
            if missing:
                if action in {'skip', 'skip_file'}:
                    self._warn(f"Datei übersprungen. In {source_name} fehlen Spalten: {', '.join(missing)}")
                    return None
                if action == 'fill':
                    fill_value = self._missing_value_fill(settings)
                    for column in missing:
                        frame[column] = fill_value
                else:
                    raise KeyError(f"In {source_name} fehlen Spalten: {', '.join(missing)}")
            include_new = bool(settings.get('include_new_columns', False))
            discovered = source_column_references(settings.get('discovered_columns', []), settings.get('_source_column_context', settings.get('discovered_columns', [])))
            if include_new and discovered:
                excluded = [column for column in discovered if column not in selected]
                frame = frame.drop(columns=[column for column in excluded if column in frame.columns])
                additional = [
                    column for column in frame.columns
                    if column not in discovered and column not in selected and column not in provenance
                ]
                frame = frame[[*selected, *additional, *provenance]]
            else:
                frame = frame[[*selected, *provenance]]
        return frame

    def _csv_merge(self, step: dict[str, Any]) -> DiskTableRef:
        from .csv_merge_stream import merge_csv_stream
        settings = dict(step.get('settings', {}) or {})
        settings['header_mode'] = normalize_csv_header_mode(settings.get('header_mode', 'each_file'))
        step = {**step, 'settings': settings}
        return merge_csv_stream(self, step)


    def _table_references(self, step: dict[str, Any], allowed: set[str] | None=None) -> list[dict[str, str]]:
        source_input = self._input(step, 'source')
        references: list[dict[str, str]] = []
        if isinstance(source_input, (pd.DataFrame, DiskTableRef)):
            columns = self._table_columns(source_input)
            archive_column = find_column(columns, ARCHIVPFAD)
            member_column = find_column(columns, PFAD_IM_ARCHIV)
            path_column = find_column(columns, VOLLSTAENDIGER_PFAD)
            if isinstance(source_input, pd.DataFrame):
                source_input = self._persist_tabular_value(source_input, 'table_references')
            assert isinstance(source_input, DiskTableRef)
            if archive_column and member_column:
                requested = [archive_column, member_column, *([path_column] if path_column else [])]
                for values in self._iter_table_rows(source_input, requested):
                    archive_value, member_value = values[:2]
                    if archive_value is not None and member_value is not None:
                        member_reference = zip_member_reference_from_virtual(str(archive_value), str(member_value),
                                                                             str(values[2] or '') if path_column else '')
                        references.append({'kind': 'zip', 'archive_path': str(archive_value), 'member_path': member_reference})
            elif path_column:
                for value, in self._iter_table_rows(source_input, [path_column]):
                    if value is not None and str(value).strip():
                        parsed = pdf_source(str(self._resolve(str(value))))
                        references.append({'kind': 'zip', 'archive_path': parsed.archive,
                                           'member_path': parsed.member_reference or parsed.member} if parsed.archive else
                                          {'kind': 'file', 'path': str(value)})
            else:
                raise TypeError(f"Die Dateiliste muss '{VOLLSTAENDIGER_PFAD}' oder '{ARCHIVPFAD}'/'{PFAD_IM_ARCHIV}' enthalten. Vorherige Aufgabe oder Spalten prüfen")
        elif isinstance(source_input, (str, Path)):
            references.append({'kind': 'file', 'path': str(source_input)})
        elif isinstance(source_input, (list, tuple, set)):
            references.extend(({'kind': 'file', 'path': str(value)} for value in source_input))
        else:
            settings = step.get('settings', {})
            primary = settings.get('file')
            if primary:
                references.append({'kind': 'file', 'path': str(primary)})
            additional = settings.get('files', [])
            if isinstance(additional, (list, tuple, set)):
                references.extend(({'kind': 'file', 'path': str(value)} for value in additional if value))
            elif additional:
                references.append({'kind': 'file', 'path': str(additional)})
        supported = allowed or {'.csv', '.xlsx', '.xls'}
        normalized: list[dict[str, str]] = []
        seen: set[tuple[str, ...]] = set()
        for reference in references:
            self._check_cancelled()
            if reference['kind'] == 'file':
                raw_path = Path(str(reference['path']))
                if raw_path.suffix.lower() in {'.xls', '.xlsx'} and is_transient_excel_path(raw_path):
                    self._log(f'Temporäre Excel-Datei übersprungen: {raw_path}')
                    continue
                path = self._register_source_file(reference['path'])
                key = ('file', str(path))
                if path.suffix.lower() in supported and key not in seen:
                    seen.add(key)
                    normalized.append({'kind': 'file', 'path': str(path)})
                    if self._preview_file_limit_reached(len(normalized)):
                        break
            else:
                archive_path = self._register_source_file(reference['archive_path'])
                member_path = reference['member_path']
                key = ('zip', str(archive_path), member_path)
                if Path(member_path).suffix.lower() in supported and key not in seen:
                    seen.add(key)
                    normalized.append({'kind': 'zip', 'archive_path': str(archive_path), 'member_path': member_path})
                    if self._preview_file_limit_reached(len(normalized)):
                        break
        return normalized

    def _csv_load(self, step: dict[str, Any]) -> DiskTableRef:
        settings = dict(step.get('settings', {}) or {})
        settings['header_mode'] = normalize_csv_header_mode(settings.get('header_mode', 'first_row'), multiple_files=False)
        settings.pop('skip_rows', None)
        if step.get('inputs') or settings.get('files'):
            raise ValueError('Für diese Aufgabe genau eine CSV-Datei direkt auswählen')
        references = self._table_references(step, {'.csv'})
        if not references:
            raise FileNotFoundError('Keine CSV-Datei gefunden. Pfad und Dateiendung (.csv) prüfen')
        if len(references) != 1:
            raise ValueError('Mehrere CSV-Dateien gefunden. Genau eine CSV-Datei auswählen')
        table_name = self._store().new_name(str(step.get('output') or 'csv_load'))
        created = False
        common_columns: list[str] | None = None
        total_rows = 0
        limit = self._preview_limit()
        profiles = [self._csv_reference_profile(reference, settings) for reference in references]
        metadata_aliases = self._csv_metadata_aliases(references, settings, profiles)
        for index, reference in enumerate(references):
            remaining = None if limit is None else max(0, limit - total_rows)
            if remaining == 0:
                break
            self.current_source_label = str(reference.get('path') or f"{reference.get('archive_path', '')}::{reference.get('member_path', '')}")
            chunks, source_name, source_path, _ = self._iter_csv_reference_chunks(reference, settings, index, common_columns, remaining, profiles[index])
            file_rows = 0
            for chunk in chunks:
                if common_columns is None:
                    common_columns = visible_columns(chunk.columns)
                if settings.get('add_source_file_column', False):
                    chunk[metadata_aliases[QUELLDATEI]] = source_name
                if settings.get('add_source_path_column', False):
                    chunk[metadata_aliases[QUELLPFAD]] = source_path
                self._store().append_frame(table_name, chunk, create=not created, logical_types={
                    **{str(column): 'text' for column in chunk.columns},
                    **provenance_logical_type_overrides(chunk.columns),
                })
                created = True
                file_rows += len(chunk)
                total_rows += len(chunk)
                if limit is not None and total_rows >= limit:
                    break
            self._log(f'CSV-Datei gelesen: {source_path} | Zeilen: {file_rows} | Gesamt: {total_rows}')
            self._report_task_progress(index + 1, len(references), f'CSV-Dateien geladen: {index + 1}/{len(references)}')
        if not created:
            raise ValueError('CSV-Datei enthält keine Datenzeilen. Datei, Trennzeichen und Kopfzeile prüfen')
        ref = self._store().ref(table_name)
        self._log(f"CSV-Datei geladen: {(Path(references[0]['path']).name if references[0].get('kind') == 'file' else references[0].get('member_path', ''))}; Zeilen: {ref.row_count}")
        return ref

    @staticmethod
    def _csv_name_mode(settings: dict[str, Any]) -> str:
        mode = str(settings.get('column_name_comparison', 'exact') or 'exact').strip().lower()
        return mode if mode in {'exact', 'insensitive'} else 'exact'

    def _normalize_csv_source_columns(self, raw_columns, settings, common_columns, source_path):
        context = settings.get('_source_column_context', [])
        # Apply configured source-name comparison before assigning aliases;
        # differently cased spellings of one raw field still identify one field.
        raw_names = self._normalize_csv_runtime_columns(
            normalize_column_names(raw_columns), settings, context, source_path,
        )
        public_names = protect_source_column_names(raw_names, source_columns=context)
        return self._normalize_csv_runtime_columns(public_names, settings, common_columns, source_path)

    def _normalize_csv_runtime_columns(self, columns: list[str], settings: dict[str, Any], common_columns: list[str] | None, source_path: str) -> list[str]:
        if self._csv_name_mode(settings) == 'exact':
            return list(columns)
        seen: dict[str, str] = {}
        conflicts: list[tuple[str, str]] = []
        for column in columns:
            key = str(column).casefold()
            previous = seen.get(key)
            if previous is not None and previous != column:
                conflicts.append((previous, column))
            else:
                seen[key] = column
        if conflicts:
            pairs = ', '.join((f'"{left}" / "{right}"' for left, right in conflicts[:6]))
            raise ValueError(f'{source_path}: Spaltennamen unterscheiden sich nur durch Groß-/Kleinschreibung: {pairs}. In der Aufgabe unter "Vergleich der Spaltennamen" den exakten Vergleich auswählen')
        if common_columns:
            canonical = {str(value).casefold(): str(value) for value in common_columns}
            return [canonical.get(str(column).casefold(), str(column)) for column in columns]
        return list(columns)
