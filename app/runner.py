from __future__ import annotations
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4
import pandas as pd
from .core.data_audit import AUDIT_RESULT_COLUMN_DEFAULT
from .core.execution import ScenarioCancelled, ScenarioValidationError, SourceFingerprint, StepOutcome
from .branding import APP_VERSION
from .core.scenario_validation import validate_scenario
from .core.table_runtime import TableRuntimeMixin
from .core.run_context import RunContextMixin
from .core.parallel_workers import normalise_parallel_workers
from .core.run_logging import RunLoggingMixin
from .core.record_balance import RecordBalanceMixin
from .core.source_protection import SourceProtectionMixin
from .core.output_planning import OutputPlanningMixin
from .core.resources import ResourceConflictError, RunResourceScope
from .dependencies import preview_dependency_steps
from .disk_table import DiskTableRef, RunTableStore
from .error_reporting import safe_exception_report, safe_exception_text
from .models import now_iso
from .paths import AppPaths
from .preview_data import MAX_PREVIEW_ROWS, prepare_preview_frame
from .provenance import visible_columns, BALANCE_COLUMNS_ACTIVE
from .storage import ScenarioRepository
from .tasks.csv_runtime import CsvTaskRuntimeMixin
from .tasks.csv_row_export_runtime import CsvRowExportRuntimeMixin
from .tasks.excel_input_runtime import ExcelInputTaskRuntimeMixin
from .tasks.excel_runtime import ExcelTaskRuntimeMixin
from .tasks.excel_sheet_source_runtime import ExcelSheetSourceRuntimeMixin
from .tasks.file_runtime import FileTaskRuntimeMixin
from .tasks.mdb_runtime import MdbTaskRuntimeMixin
from .tasks.pdf_runtime import PdfTaskRuntimeMixin
from .tasks.pdf_input_runtime import PdfInputRuntimeMixin
from .tasks.ocr_runtime import OcrTaskRuntimeMixin
from .tasks.table_aggregation_runtime import TableAggregationRuntimeMixin
from .tasks.xml_runtime import XmlTaskRuntimeMixin
from .tasks.join_runtime import JoinTaskRuntimeMixin
from .tasks.append_runtime import AppendTaskRuntimeMixin
from .tasks.consolidate_runtime import ConsolidateTaskRuntimeMixin
from .tasks.registry import handler_name_for
from .tasks.transform_runtime import TransformTaskRuntimeMixin
from .tasks.calculation_runtime import CalculationTaskRuntimeMixin
from .tasks.column_concat_runtime import ColumnConcatTaskRuntimeMixin
from .tasks.text_extraction_runtime import TextExtractionTaskRuntimeMixin
from .tasks.type_conversion_runtime import TypeConversionTaskRuntimeMixin
from .tasks.replacement_runtime import ReplacementTaskRuntimeMixin
from .tasks.row_transform_runtime import RowTransformTaskRuntimeMixin
from .tasks.data_audit_runtime import DataAuditTaskRuntimeMixin
from .texts_de import TYPE_CATEGORIES, TYPE_LABELS
from .service_column_migration import migrate_service_column_references

def _normalise_preview_row_limit(value, default=None, minimum=1, maximum=10000):
    if default is None:
        default = globals().get('DEFAULT_PREVIEW_ROWS', 100)
    from app.core.preview_limits import normalise_preview_row_limit
    return normalise_preview_row_limit(value, default=default, minimum=minimum, maximum=maximum)
ProgressCallback = Callable[[str], None]
StepCallback = Callable[[int, str], None]
TaskProgressCallback = Callable[[int, int, int, str], None]
from .task_catalog import CREATABLE_TASK_TYPES, CSV_STRUCTURE_SAMPLE_ROWS, DEFAULT_PREVIEW_FILES, DEFAULT_PREVIEW_ROWS, FILE_LIST_INPUT_TYPES, OPTIONAL_SINGLE_INPUT_TYPES, SINGLE_INPUT_TYPES, SOURCE_TYPES, STEP_TEMPLATES
from .ocr_options import OCR_PREVIEW_PAGE_LIMIT

class ScenarioRunner(
    RecordBalanceMixin, TableRuntimeMixin, RunContextMixin, RunLoggingMixin, SourceProtectionMixin,
    OutputPlanningMixin, FileTaskRuntimeMixin, PdfInputRuntimeMixin, PdfTaskRuntimeMixin, OcrTaskRuntimeMixin,
    XmlTaskRuntimeMixin, MdbTaskRuntimeMixin, CsvTaskRuntimeMixin, CsvRowExportRuntimeMixin,
    ExcelInputTaskRuntimeMixin, TransformTaskRuntimeMixin, CalculationTaskRuntimeMixin,
    ColumnConcatTaskRuntimeMixin, TextExtractionTaskRuntimeMixin, TypeConversionTaskRuntimeMixin,
    ReplacementTaskRuntimeMixin, RowTransformTaskRuntimeMixin, JoinTaskRuntimeMixin, AppendTaskRuntimeMixin,
    ConsolidateTaskRuntimeMixin, ExcelSheetSourceRuntimeMixin, ExcelTaskRuntimeMixin, DataAuditTaskRuntimeMixin,
    TableAggregationRuntimeMixin,
):

    def __init__(self, repository: ScenarioRepository, paths: AppPaths, scenario: dict[str, Any], progress: ProgressCallback | None=None, step_changed: StepCallback | None=None, task_progress: TaskProgressCallback | None=None, cancel_check: Callable[[], bool] | None=None, run_id: str='', started_at: str='', output_stamp: str='') -> None:
        self.repository = repository
        self.paths = paths
        self.scenario = migrate_service_column_references(
            repository.path_migration.normalize(scenario, 'scenario', str(scenario.get('id', '')))
        )
        self.scenario_id = scenario.get('id', '')
        self.progress = progress or (lambda message: None)
        self.step_changed = step_changed or (lambda index, status: None)
        self.task_progress = task_progress or (lambda step_index, current, total, label: None)
        self.cancel_check = cancel_check or (lambda: False)
        self.current_step_index = -1
        self.values: dict[str, Any] = {}
        self.warnings: list[str] = []
        self.current_step_warnings: list[str] = []
        self.log_messages: list[str] = []
        self.run_id = str(run_id or '')
        self.run_started_at = str(started_at or '')
        self.source_fingerprints: dict[Path, SourceFingerprint] = {}
        self.preview_mode = False
        self.full_file_references = False
        self.preview_file_limit = DEFAULT_PREVIEW_FILES
        self.preview_row_limit = DEFAULT_PREVIEW_ROWS
        self.table_store: RunTableStore | None = None
        options = self.scenario.get('options', {}) or {}
        self.chunk_size = max(500, int(options.get('chunk_rows', 5000) or 5000))
        self.parallel_workers = normalise_parallel_workers(options.get('parallel_workers', 3))
        self.execution_log_path: Path | None = None
        self.error_log_path: Path | None = None
        self.current_source_label = ''
        self.resource_owner_id = self.run_id or f'runner_{uuid4().hex[:12]}'
        self.resource_scope = RunResourceScope(self.resource_owner_id)
        self._registry_release_registered = False
        self._planned_output_paths: dict[str, Path] = {}
        self._excel_row_highlights: dict[str, str] = {}
        self._audit_highlight_columns: dict[str, tuple[str, bool, bool]] = {}
        self._run_output_stamp = str(output_stamp or datetime.now().strftime('%Y%m%d_%H%M%S'))
        self._active_run: dict[str, Any] | None = None
        self.ocr_file_summary_callback: Callable[[int, dict[str, Any]], None] | None = None
        self._current_step_started_perf: float | None = None
        # Heavy SQLite VACUUM must never delay cancellation or failed runs.
        self._last_run_status: str | None = None

    @staticmethod
    def validate(scenario: dict[str, Any], require_export: bool=True) -> list[str]:
        return validate_scenario(scenario, require_export=require_export)

    def preview(self, target_step_id: str, row_limit: int=DEFAULT_PREVIEW_ROWS, *, full_file_references: bool=False) -> dict[str, Any]:
        row_limit = _normalise_preview_row_limit(row_limit)
        original_steps = list(self.scenario.get('steps', []))
        try:
            steps = preview_dependency_steps(original_steps, target_step_id)
        except ValueError as exc:
            return {'status': 'error', 'error': {'message': str(exc)}}
        errors = self.validate({**self.scenario, 'steps': steps}, require_export=False)
        if errors:
            return {'status': 'error', 'error': {'message': '\n'.join(errors)}}
        target_position = len(steps) - 1
        self.preview_mode = True
        # XML discovery needs the complete dependency result to keep its schema
        # stable. Keep preview mode active so no exports or copies are written.
        full_file_references = bool(full_file_references)
        self.full_file_references = full_file_references
        self.preview_file_limit = DEFAULT_PREVIEW_FILES
        self.preview_row_limit = min(MAX_PREVIEW_ROWS, max(1, int(row_limit)))
        self.run_id = f"preview_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        self._init_table_store()
        if self.full_file_references:
            self._log('XML-Quellvorbereitung: vollständige Dateiliste ohne Stichprobenlimit; Quelldateien werden nicht verändert')
        else:
            self._log(f'Vorschau: maximal {self.preview_file_limit} Dateien und {self.preview_row_limit} Zeilen. Quelldateien werden nur so weit gelesen, wie für diese Stichprobe erforderlich')
        complete_source_steps: set[int] = set()
        if not full_file_references and any(step.get('type') == 'zip_content' for step in steps):
            zip_sources: set[str] = set()
            for step in steps:
                if step.get('type') in {'filter_rows', 'xml_read'}:
                    prerequisites = preview_dependency_steps(steps, str(step.get('id', '')))[:-1]
                    zip_sources.update(str(source.get('id', '')) for source in prerequisites
                                       if source.get('type') == 'zip_content')
            # A mixed ZIP's first preview rows may contain none of the files
            # selected by the filter or XML import.
            for source_id in zip_sources:
                complete_source_steps.update(id(source) for source in preview_dependency_steps(steps, source_id))
            if complete_source_steps:
                self._log('ZIP-Vorschau: Dateilisten für Filterung oder XML-Import werden vollständig ermittelt')
        current_index = -1
        try:
            target_value: Any = None
            target_name = ''
            target_result_file: Path | None = None
            for index, step in enumerate(steps):
                current_index = index
                self._check_cancelled()
                self.current_step_warnings = []
                self.current_step_index = index
                self.current_source_label = ''
                self.step_changed(index, 'running')
                self._log(f"[Vorschau {index + 1}/{target_position + 1}] {step.get('name', 'Aufgabe')}")
                self.full_file_references = full_file_references or id(step) in complete_source_steps
                try:
                    outcome = self._execute_step(step)
                finally:
                    self.full_file_references = full_file_references
                outcome.value = self._persist_tabular_value(outcome.value, step.get('output', step.get('name', 'table')))
                outcome.extras = {name: self._persist_tabular_value(value, name) for name, value in outcome.extras.items()}
                self._check_cancelled()
                output_name = str(step.get('output', '')).strip()
                if output_name:
                    self.values[output_name] = outcome.value
                for name, value in outcome.extras.items():
                    if name:
                        self.values[name] = value
                if self.current_step_warnings:
                    self.step_changed(index, 'warning')
                else:
                    self.step_changed(index, 'success')
                target_value = outcome.value
                target_name = step.get('name', '')
                target_result_file = outcome.result_file
            result: dict[str, Any] = {'status': 'warning' if self.warnings else 'success', 'preview_step_id': target_step_id, 'preview_step_type': str(steps[target_position].get('type', '')), 'step_name': target_name, 'warnings': list(self.warnings), 'rows': self._row_count(target_value), 'preview_limited': not self.full_file_references, 'full_file_references': self.full_file_references, 'preview_file_limit': self._preview_file_limit(), 'preview_row_limit': self._preview_limit(), 'log': list(self.log_messages)}
            if not self.full_file_references and any(
                step.get("type") == "ocr_text_search"
                and (step.get("settings") or {}).get("ocr_text_mode") != "native"
                for step in steps
            ):
                result["ocr_preview_page_limit"] = OCR_PREVIEW_PAGE_LIMIT
            if target_result_file is not None:
                result['result_file'] = str(target_result_file)
            if str(steps[target_position].get('type', '')) == 'data_audit':
                audit_settings = steps[target_position].get('settings', {}) or {}
                result['audit_highlight'] = {
                    'column': str(audit_settings.get('result_column', AUDIT_RESULT_COLUMN_DEFAULT)),
                    'success': bool(audit_settings.get('highlight_success', False)),
                    'errors': bool(audit_settings.get('highlight_errors', True)),
                }
            if isinstance(target_value, (pd.DataFrame, DiskTableRef)):
                preview_frame = self._table_head(target_value, self.preview_row_limit)
                result['preview_frame'] = preview_frame
                result['columns'] = visible_columns(self._table_columns(target_value))
                if isinstance(target_value, DiskTableRef):
                    result['pipeline_database'] = str(self._store().database_path)
                    result['checkpoint_table'] = target_value.table_name
            elif isinstance(target_value, Path):
                result['result_file'] = str(target_value)
                target_step = steps[target_position]
                if target_step.get('type') == 'excel_export':
                    export_frame = self._export_preview_frame(target_step)
                    result['rows'] = self._row_count(export_frame)
                    result['preview_frame'] = self._table_head(export_frame, self.preview_row_limit)
                    result['columns'] = self._table_columns(export_frame)
            else:
                result['value'] = str(target_value)
            # Редактор может выбирать также дополнительную таблицу (например исключения).
            checkpoints = {name: value.table_name for name, value in self.values.items()
                           if isinstance(value, DiskTableRef)}
            if checkpoints:
                result['pipeline_database'] = str(self._store().database_path)
                result['output_checkpoints'] = checkpoints
            return result
        except ScenarioCancelled as exc:
            if current_index >= 0:
                self.step_changed(current_index, 'cancelled')
            return {'status': 'cancelled', 'message': str(exc), 'warnings': list(self.warnings), 'log': list(self.log_messages)}
        except Exception as exc:
            self._write_error_report(exc, steps[current_index] if 0 <= current_index < len(steps) else None)
            return {'status': 'error', 'error': {'message': str(exc), 'traceback': safe_exception_report(exc)}, 'warnings': list(self.warnings)}

    def _task_error_message(self, exc: BaseException, step: dict[str, Any] | None) -> str:
        message = safe_exception_text(exc)
        if step is None or self.current_step_index < 0:
            return f"Szenariovorbereitung: {message}"
        name = str(step.get("name") or "Aufgabe")
        return f'Aufgabe {self.current_step_index + 1} "{name}": {message}'

    def run(self) -> dict[str, Any]:
        self.current_step_index = -1
        validation_errors = self.validate(self.scenario)
        if validation_errors:
            raise ScenarioValidationError('\n'.join(validation_errors))
        run_started = time.perf_counter()
        steps = list(self.scenario.get('steps', []))
        if not self.run_id:
            self.run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        self._init_table_store()
        self._balance_init()
        run = {
            'id': self.run_id,
            'scenario_id': self.scenario_id,
            'scenario_name': self.scenario.get('name', ''),
            'scenario_revision': int(self.scenario.get('scenario_revision', 1) or 1),
            'reportflow_version': APP_VERSION,
            'started_at': self.run_started_at or now_iso(),
            'finished_at': None,
            'duration_seconds': None,
            'status': 'running',
            'steps': [],
            'result_files': [],
            'warnings': [],
            'error': None,
            'log': self.log_messages,
            'execution_log': str(self.execution_log_path or ''),
            'pipeline_database': str(self._store().database_path),
            'output_stamp': self._run_output_stamp,
        }
        run['execution_log'] = str(self.execution_log_path or '')
        run['pipeline_database'] = str(self._store().database_path)
        self._active_run = run
        self.repository.save_run(self.scenario_id, run)
        self._log('Quellmodus: schreibgeschützt. UTF-8 unterstützt ä, ö, ü und ß')
        try:
            try:
                self._plan_and_reserve_outputs()
            except ResourceConflictError as exc:
                raise ScenarioValidationError(f'Ausgabedatei wird bereits von Szenario "{exc.existing_label}" verwendet: {exc.path}. Andere Ausgabedatei wählen oder die andere Ausführung zuerst beenden') from exc
            for index, step in enumerate(steps):
                self._check_cancelled()
                step_started = time.perf_counter()
                self._current_step_started_perf = step_started
                self.current_step_warnings = []
                self.current_step_index = index
                self.current_source_label = ''
                self.step_changed(index, 'running')
                self._log(f"[{index + 1}/{len(steps)}] {step.get('name', 'Aufgabe')}")
                step_record = {'step_id': step.get('id'), 'name': step.get('name'), 'type': step.get('type'), 'status': 'running', 'started_at': now_iso(), 'finished_at': None, 'duration_seconds': None, 'rows': None, 'output': step.get('output', ''), 'additional_outputs': [], 'additional_output_rows': {}, 'additional_output_checkpoints': {}, 'warnings': [], 'message': ''}
                run['steps'].append(step_record)
                try:
                    outcome = self._execute_step(step)
                    outcome.value = self._persist_tabular_value(outcome.value, step.get('output', step.get('name', 'table')))
                    outcome.extras = {name: self._persist_tabular_value(value, name) for name, value in outcome.extras.items()}
                    audit_before_balance = (
                        outcome.value.table_name if isinstance(outcome.value, DiskTableRef) else ""
                    )
                    # Accounting is informational: a failed audit must not alter or
                    # interrupt the scenario's normal processing and exports.
                    if not self._balance_error:
                        token = BALANCE_COLUMNS_ACTIVE.set(True)
                        try:
                            outcome = self._balance_step(step, outcome)
                        except Exception as audit_exc:
                            self._balance_error = f"Bilanzpruefung nicht abgeschlossen: {audit_exc}"
                        finally:
                            BALANCE_COLUMNS_ACTIVE.reset(token)
                    if isinstance(outcome.value, DiskTableRef):
                        current_table = outcome.value.table_name
                        if audit_before_balance in self._audit_highlight_columns:
                            self._audit_highlight_columns[current_table] = self._audit_highlight_columns[audit_before_balance]
                        elif len((step.get("inputs", {}) or {})) == 1:
                            source_ref = str(next(iter(step.get("inputs", {}).values())) or "")
                            prior = self.values.get(source_ref)
                            if isinstance(prior, DiskTableRef) and prior.table_name in self._audit_highlight_columns:
                                audit_config = self._audit_highlight_columns[prior.table_name]
                                if audit_config[0] in outcome.value.columns:
                                    self._audit_highlight_columns[current_table] = audit_config
                    self._check_cancelled()
                    output_name = str(step.get('output', '')).strip()
                    if output_name:
                        self.values[output_name] = outcome.value
                    for name, value in outcome.extras.items():
                        if name:
                            self.values[name] = value
                            step_record['additional_outputs'].append(name)
                            step_record['additional_output_rows'][name] = self._row_count(value)
                            if isinstance(value, DiskTableRef):
                                step_record['additional_output_checkpoints'][name] = value.table_name
                    step_record['rows'] = self._row_count(outcome.value)
                    step_record['message'] = outcome.message
                    step_record['warnings'] = list(self.current_step_warnings)
                    if step.get('type') in {'excel_export', 'csv_row_export', 'csv_table_export'}:
                        self._check_cancelled()
                        if outcome.result_file is not None:
                            step_record['result_file'] = str(outcome.result_file)
                            if step.get('type') == 'csv_row_export':
                                step_record['created_result_directory'] = bool(getattr(self, '_csv_created_directory', False))
                        if isinstance(outcome.value, DiskTableRef):
                            step_record['checkpoint_table'] = outcome.value.table_name
                    elif output_name and isinstance(outcome.value, DiskTableRef):
                        self._check_cancelled()
                        step_record['checkpoint_table'] = outcome.value.table_name
                    if outcome.result_file is not None:
                        if step.get('type') == 'excel_export':
                            self._register_published_excel_output(outcome.result_file, step.get('id'))
                        else:
                            run['result_files'].append(str(outcome.result_file))
                    for value in [outcome.value, *outcome.extras.values()]:
                        if isinstance(value, Path):
                            run['result_files'].append(str(value))
                    if self.current_step_warnings:
                        step_record['status'] = 'warning'
                        step_record['message'] = self.current_step_warnings[0]
                        self.step_changed(index, 'warning')
                    else:
                        step_record['status'] = 'success'
                        self.step_changed(index, 'success')
                except ScenarioCancelled as exc:
                    step_record['status'] = 'cancelled'
                    step_record['message'] = str(exc)
                    step_record['warnings'] = list(self.current_step_warnings)
                    self.step_changed(index, 'cancelled')
                    raise
                except Exception as exc:
                    step_record['status'] = 'error'
                    step_record['message'] = self._task_error_message(exc, step)
                    step_record['warnings'] = list(self.current_step_warnings)
                    self.step_changed(index, 'error')
                    raise
                finally:
                    step_record['finished_at'] = now_iso()
                    step_record['duration_seconds'] = round(time.perf_counter() - step_started, 3)
                    run['warnings'] = list(self.warnings)
                    self.repository.save_run(self.scenario_id, run)
                    self._current_step_started_perf = None
            run['status'] = 'warning' if self.warnings else 'success'
            run['warnings'] = self.warnings
            if self.warnings:
                self._log(f'Szenario mit Warnungen abgeschlossen: {len(self.warnings)}')
            else:
                self._log('Szenario abgeschlossen')
        except ScenarioCancelled as exc:
            completed_count = len(run['steps'])
            for skipped_index, skipped_step in enumerate(steps[completed_count:], start=completed_count):
                run['steps'].append({'step_id': skipped_step.get('id'), 'name': skipped_step.get('name'), 'type': skipped_step.get('type'), 'status': 'skipped', 'started_at': None, 'finished_at': None, 'duration_seconds': 0, 'rows': None, 'output': skipped_step.get('output', ''), 'additional_outputs': [], 'additional_output_rows': {}, 'warnings': [], 'message': 'Nicht ausgeführt, weil der Benutzer das Szenario gestoppt hat'})
                self.step_changed(skipped_index, 'skipped')
            run['status'] = 'cancelled'
            run['warnings'] = self.warnings
            run['stop_reason'] = str(exc)
            self._log(str(exc), level='WARN')
        except Exception as exc:
            failed_step = steps[self.current_step_index] if 0 <= self.current_step_index < len(steps) else None
            error_message = self._task_error_message(exc, failed_step)
            self._write_error_report(exc, failed_step)
            completed_count = len(run['steps'])
            for skipped_index, skipped_step in enumerate(steps[completed_count:], start=completed_count):
                run['steps'].append({'step_id': skipped_step.get('id'), 'name': skipped_step.get('name'), 'type': skipped_step.get('type'), 'status': 'skipped', 'started_at': None, 'finished_at': None, 'duration_seconds': 0, 'rows': None, 'output': skipped_step.get('output', ''), 'additional_outputs': [], 'additional_output_rows': {}, 'warnings': [], 'message': 'Wegen eines Fehlers in der vorherigen Aufgabe nicht ausgeführt'})
                self.step_changed(skipped_index, 'skipped')
            run['status'] = 'error'
            run['warnings'] = self.warnings
            run['error'] = {'message': error_message, 'traceback': safe_exception_report(exc)}
            run['stop_reason'] = error_message
            if self.error_log_path is not None:
                run['error_log'] = str(self.error_log_path)
            self._log(f'Szenario wurde gestoppt. Fehler: {error_message}', level='ERROR')
            if self.error_log_path is not None:
                self._log(f'Fehlerdetails: {self.error_log_path}', level='INFO')
        finally:
            if run['status'] == 'cancelled':
                # No resumable tables survive a cancelled run. The still-needed
                # SQLite work file is deleted asynchronously after close().
                for record in run['steps']:
                    record.pop('checkpoint_table', None)
                    record['additional_output_checkpoints'] = {}
                run['pipeline_database'] = ''
            run['finished_at'] = now_iso()
            run['duration_seconds'] = round(time.perf_counter() - run_started, 3)
            if self.execution_log_path is not None:
                run['execution_log'] = str(self.execution_log_path)
            if self.error_log_path is not None and self.error_log_path.exists():
                run['error_log'] = str(self.error_log_path)
            self._last_run_status = str(run.get("status", ""))
            self.repository.save_run(self.scenario_id, run)
            self._active_run = None
            self._current_step_started_perf = None
        # On cancellation/error, do not read a saved result or delete large SQLite caches
        # synchronously. Both can hold the worker thread long after Stop was requested.
        if run['status'] in {'success', 'warning'}:
            self._attach_last_preview(run)
            try:
                removed_caches = self.repository.prune_run_caches(self.scenario_id, keep_run_ids={self.run_id})
                if removed_caches:
                    self._log(f'Alte Lauf-Zwischenspeicher bereinigt: {len(removed_caches)}')
            except OSError as exc:
                self._log(f'Alte Lauf-Zwischenspeicher konnten nicht vollständig bereinigt werden: {exc}', level='WARN')
        # The balance is the final terminal section, even on cancelled/failed
        # runs. No pictures, emojis, or new dialogs are used.
        try:
            self._balance_finish(run)
        except Exception as audit_exc:
            self._balance_error = f"Bilanzbericht nicht abgeschlossen: {audit_exc}"
            self._log('DATENSATZBILANZ')
            self._log(self._balance_error, level='WARN')
            self._log('Gesamtbilanz: UNVOLLSTAENDIG', level='WARN')
            run['datensatzbilanz'] = {'status': 'UNVOLLSTAENDIG', 'exports': []}
        self.repository.save_run(self.scenario_id, {key: value for key, value in run.items() if key != "preview_frame"})
        return run

    def _attach_last_preview(self, run: dict[str, Any]) -> None:
        limit = DEFAULT_PREVIEW_ROWS
        for step_record in reversed(run.get('steps', [])):
            if step_record.get('status') not in {'success', 'warning'}:
                continue
            table_name = str(step_record.get('checkpoint_table', '')).strip()
            if not table_name:
                continue
            try:
                ref = self._store().ref(table_name)
                frame = self._store().head(ref, limit)
            except Exception as exc:
                self._log(f'Vorschau eines gespeicherten Zwischenergebnisses konnte nicht gelesen werden: {exc}', level='WARN')
                continue
            run['preview_step_id'] = str(step_record.get('step_id', ''))
            run['step_name'] = str(step_record.get('name', 'Aufgabe'))
            run['rows'] = ref.row_count
            run['columns'] = visible_columns(ref.columns)
            run['preview_frame'] = prepare_preview_frame(frame, limit, display_formats=ref.display_formats)
            result_file = str(step_record.get('result_file', '')).strip()
            if result_file:
                run['result_file'] = result_file
            return

    def _register_published_excel_output(self, path: Path, step_id: Any = None) -> None:
        """Keep a committed XLSX visible even when its later read is cancelled."""
        run = self._active_run
        if self.preview_mode or not isinstance(run, dict):
            return
        result_file = str(path)
        if result_file not in run['result_files']:
            run['result_files'].append(result_file)
        records = run.get('steps', [])
        if 0 <= self.current_step_index < len(records):
            record = records[self.current_step_index]
            if record.get('type') == 'excel_export' and record.get('step_id') == step_id:
                record['result_file'] = result_file

    def _register_published_ocr_txt_output(self, path: Path, step_id: Any = None) -> None:
        """Expose completed document folders even when a later document is cancelled."""
        run = self._active_run
        if self.preview_mode or run is None:
            return
        result = str(path)
        if result not in run['result_files']:
            run['result_files'].append(result)
        records = run.get('steps', [])
        if 0 <= self.current_step_index < len(records):
            record = records[self.current_step_index]
            if record.get('type') == 'ocr_text_search' and record.get('step_id') == step_id:
                record['result_file'] = result
                record['created_result_directory'] = True

    def _notify_ocr_file_summary(self, summary: dict[str, Any]) -> None:
        if self.ocr_file_summary_callback is not None:
            self.ocr_file_summary_callback(self.current_step_index, summary)

    def _execute_step(self, step: dict[str, Any]) -> StepOutcome:
        self._check_cancelled()
        token = BALANCE_COLUMNS_ACTIVE.set(
            not self.preview_mode and hasattr(self, '_balance_tables') and not self._balance_error
        )
        try:
            handler = getattr(self, handler_name_for(str(step.get('type', ''))))
            raw = handler(step)
            self._check_cancelled()
            outcome = raw if isinstance(raw, StepOutcome) else StepOutcome(raw)
            if self.preview_mode:
                if isinstance(outcome.value, pd.DataFrame):
                    outcome.value = self._limit_preview_frame(outcome.value)
                outcome.extras = {name: self._limit_preview_frame(value) if isinstance(value, pd.DataFrame) else value for name, value in outcome.extras.items()}
            return outcome
        finally:
            BALANCE_COLUMNS_ACTIVE.reset(token)
