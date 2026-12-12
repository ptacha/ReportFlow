"""Single-pass CSV merge orchestration; source parsing and schema stay separate."""
from __future__ import annotations
import time
from typing import Any
from ..disk_table import DiskTableRef
from ..core.diagnostics import log_ignored_exception
from ..core.execution import StepOutcome
from ..provenance import provenance_logical_type_overrides
from ..source_exclusions import ExclusionReport, SourceExclusionMatcher
from .csv_source_listing import empty_csv_merge_result

def merge_csv_stream(self, step: dict[str, Any]) -> DiskTableRef:
    from ..zip_archive_session import scoped_zip_session

    outcome = None
    try:
        with scoped_zip_session():
            outcome = _merge_csv_stream(self, step)
        self._check_cancelled()
        return outcome
    except BaseException:
        values = ([outcome.value, *outcome.extras.values()]
                  if isinstance(outcome, StepOutcome) else [outcome])
        for value in values:
            if isinstance(value, DiskTableRef):
                try:
                    self._store().drop(value.table_name)
                except Exception as cleanup_error:
                    log_ignored_exception("Bereinigung der CSV-Ergebnistabelle fehlgeschlagen", cleanup_error)
        raise


def _merge_csv_stream(self, step: dict[str, Any]) -> DiskTableRef:
    from .csv_stream_schema import CsvStreamSchema
    from .csv_stream_buffer import CsvStreamBuffer
    from ..core.csv_network_reader import CsvNetworkReaderSession

    settings = dict(step.get('settings', {}) or {})
    exclusions = SourceExclusionMatcher(settings, self._resolve)
    excluded_report = ExclusionReport(self, settings)
    references = self._csv_references(step, exclusions, excluded_report)
    if not references:
        if excluded_report.count and excluded_report.output:
            return empty_csv_merge_result(self, step, settings, excluded_report)
        raise FileNotFoundError('Keine CSV-Dateien zum Zusammenführen gefunden. Dateiliste und Ordner prüfen')
    total = len(references)
    self._log(f'CSV-Dateien werden in einem Durchgang gelesen und gespeichert: {total}')
    self._log(f'Ein Lesestrom; Datenträger-Zwischenspeicher; Zeilen pro Block: {self.chunk_size}')
    table_name = self._store().new_name(str(step.get('output') or 'csv_merge') + '_stream')
    schema = CsvStreamSchema(self, settings)
    common_columns = None
    total_rows = 0
    completed = 0
    created = False
    finalized = None
    published = False
    limit = self._preview_limit()
    missing_value = self._missing_value_fill(settings)
    current_path = ''
    last_block_log = 0.0

    def publish(label):
        self._report_task_progress(completed, total, label)

    def write_block(frame):
        nonlocal created
        self._check_cancelled()
        # Normalize the growing field union once per block, not once per tiny
        # file. append_frame also fills prior rows when a late field is added.
        order = list(dict.fromkeys([*schema.staging_columns, *frame.columns]))
        frame = frame.reindex(columns=order).fillna(missing_value)
        publish(f'Speichern der CSV-Daten: Datensätze im Block: {len(frame)}; '
                f'bereits gespeichert: {buffer.saved_rows}')
        types = {**{str(c): 'text' for c in frame.columns},
                 **provenance_logical_type_overrides(frame.columns)}
        if schema.needs_shape_tracking:
            types.update({schema.file_column: 'integer', schema.shape_column: 'integer'})
        self._store().append_frame(
            table_name, frame, create=not created, new_column_fill=missing_value,
            logical_types=types,
        )
        created = True

    buffer = CsvStreamBuffer(write_block, max_rows=self.chunk_size,
                             check_cancelled=self._check_cancelled)

    def row_status():
        return (f'Datensätze gelesen: {total_rows}; gespeichert: {buffer.saved_rows}; '
                f'im Schreibpuffer: {buffer.buffered_rows}')

    def waiting(phase, path, elapsed):
        # The network child can still be waiting for its current file while
        # the parent safely persists data already obtained from earlier files.
        buffer.flush()
        label = (f'Warten auf die Netzwerkdatei: {path}; Wartezeit: {elapsed:.0f} s; '
                 f'Dateien gelesen: {completed}/{total}; {row_status()}')
        publish(label)
        self._log(label)

    previous_network = getattr(self, '_csv_single_pass_network', None)
    try:
        with CsvNetworkReaderSession(self, on_wait=waiting) as network:
            self._csv_single_pass_network = network
            for index, reference in enumerate(references):
                self._check_cancelled()
                buffer.flush_due()
                remaining = None if limit is None else max(0, limit - schema.preview_accepted_rows())
                if remaining == 0:
                    break
                current_path = str(reference.get('path') or
                                   f"{reference.get('archive_path', '')}::{reference.get('member_path', '')}")
                self.current_source_label = current_path
                position = index + 1
                publish(f'Öffnen der CSV-Datei: {position}/{total}; Datei: {current_path}; Datensätze: {total_rows}')
                if self._is_progress_checkpoint(position, total, 100):
                    self._log(f'[{position}/{total}] Öffnen der CSV-Datei: {current_path}')
                file_rows = 0
                try:
                    with self._stream_csv_reference_chunks(
                        reference, settings, index, common_columns, remaining,
                        column_normalizer=schema.map_columns,
                    ) as (chunks, source_name, source_path, columns_holder, raw_holder):
                        current_path = source_path
                        schema.start_file(index, source_path)
                        for chunk in chunks:
                            self._check_cancelled()
                            if common_columns is None and raw_holder:
                                common_columns = list(raw_holder)
                            shape = schema.record_chunk(index, len(chunk), chunk.columns)
                            if schema.needs_shape_tracking:
                                chunk[schema.file_column] = index
                                chunk[schema.shape_column] = shape
                            if settings.get('add_source_file_column', False):
                                chunk[schema.source_file_column] = source_name
                            if settings.get('add_source_path_column', False):
                                chunk[schema.source_path_column] = source_path
                            buffer.append(chunk)
                            file_rows += len(chunk)
                            total_rows += len(chunk)
                            now = time.monotonic()
                            publish(f'Einlesen der CSV-Dateien: {completed}/{total}; '
                                    f'Datensätze gespeichert: {buffer.saved_rows}; '
                                    f'Datensätze gelesen: {total_rows}; im Schreibpuffer: {buffer.buffered_rows}; Datei: {source_path}')
                            if now - last_block_log >= 5.0:
                                self._log(f'[{position}/{total}] {row_status()}; Datei: {source_path}')
                                last_block_log = now
                        if common_columns is None and raw_holder:
                            common_columns = list(raw_holder)
                        schema.finish_file(index, file_rows)
                    completed += 1
                    self._log(f'[{position}/{total}] Gelesen: {current_path} | Zeilen: {file_rows} | {row_status()}')
                    publish(f'CSV-Dateien gelesen: {completed}/{total}; {row_status()}')
                except Exception as exc:
                    self._log(f'[{position}/{total}] Fehler beim Lesen: {current_path}: {exc}')
                    raise
                if limit is not None and schema.preview_accepted_rows() >= limit:
                    self._log(f'Vorschau-Limit erreicht: {schema.preview_accepted_rows()} CSV-Zeilen')
                    break
            buffer.flush()
            if not created:
                raise ValueError('CSV-Dateien wurden gelesen, aber es wurden keine Datenzeilen gefunden. Kopfzeile, Trennzeichen und Daten unterhalb der Kopfzeile prüfen')
            self._check_cancelled()
            self._report_task_progress(0, 0,
                f'Abschluss der CSV-Zusammenführung: {completed}/{total}; Datensätze: {total_rows}')
            ref = schema.finalize(self._store(), table_name, str(step.get('output') or 'csv_merge'), allow_adopt=True)
            finalized = ref
            if not ref.row_count:
                raise ValueError('Nach der Strukturprüfung sind keine CSV-Dateien übrig. CSV-Struktur und Einstellungen prüfen')
            self._log(f'Zusammengeführte CSV-Dateien: {schema.kept_files}; Zeilen: {ref.row_count}')
            outcome = excluded_report.outcome(ref)
        self._check_cancelled()
        published = True
        return outcome
    finally:
        self._csv_single_pass_network = previous_network
        buffer.clear()
        # The task publishes only the finalized result. Partial source rows
        # never become an output if reading, validation or cancellation fails.
        self._store().drop(table_name)
        if finalized is not None and not published:
            self._store().drop(finalized.table_name)
