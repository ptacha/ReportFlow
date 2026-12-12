from __future__ import annotations
import threading
from time import monotonic
from typing import Any
from pathlib import Path
from PySide6.QtCore import QThread, Signal
from .paths import AppPaths
from .error_reporting import safe_exception_report
from .core.failure_logging import write_failure_log
from .core.diagnostics import log_ignored_exception
from .ocr_progress import OCR_SAVING_LABEL
from .runner import DEFAULT_PREVIEW_ROWS, ScenarioRunner
from .storage import ScenarioRepository

_OCR_PROGRESS_INTERVAL = 0.2

def _normalise_worker_preview_rows(value, default=None, minimum=1, maximum=10000):
    if default is None:
        default = globals().get('DEFAULT_PREVIEW_ROWS', 100)
    from app.core.preview_limits import normalise_preview_row_limit
    return normalise_preview_row_limit(value, default=default, minimum=minimum, maximum=maximum)

class ScenarioWorker(QThread):
    progress = Signal(str)
    step_changed = Signal(int, str)
    task_progress = Signal(int, int, int, str)
    completed = Signal(object)

    def __init__(self, repository: ScenarioRepository, paths: AppPaths, scenario: dict[str, Any], *, mode: str='run', target_step_id: str='', preview_rows: int=DEFAULT_PREVIEW_ROWS, run_id: str='', started_at: str='', output_stamp: str='', full_file_references: bool=False) -> None:
        super().__init__()
        self.repository = repository
        self.paths = paths
        self.scenario = scenario
        self.mode = mode
        self.target_step_id = target_step_id
        self.preview_rows = _normalise_worker_preview_rows(preview_rows)
        self.full_file_references = bool(full_file_references)
        self.run_id = str(run_id or '')
        self.started_at = str(started_at or '')
        self.output_stamp = str(output_stamp or '')
        self._cancel_event = threading.Event()
        self._ocr_summary_lock = threading.Lock()
        self._ocr_file_summaries: dict[int, list[dict[str, Any]]] = {}
        self._ocr_steps = {
            index for index, step in enumerate(scenario.get('steps') or ())
            if isinstance(step, dict) and step.get('type') == 'ocr_text_search'
        } if mode == 'run' else set()
        self._last_ocr_progress: tuple[int, int, int, str] | None = None
        self._last_ocr_progress_at = 0.0
        self._pending_ocr_progress: tuple[int, int, int, str] | None = None

    def cancel(self) -> None:
        self._cancel_event.set()
        self.requestInterruption()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or self.isInterruptionRequested()

    def _collect_ocr_summary(self, index: int, summary: dict[str, Any]) -> None:
        with self._ocr_summary_lock:
            self._ocr_file_summaries.setdefault(index, []).append(dict(summary))

    def ocr_file_summaries_snapshot(self) -> dict[int, list[dict[str, Any]]]:
        with self._ocr_summary_lock:
            return {index: list(rows) for index, rows in self._ocr_file_summaries.items()}

    def _dispatch_task_progress(self, index: int, current: int, total: int, label: str) -> None:
        if index not in self._ocr_steps:
            self.task_progress.emit(index, current, total, label)
            return

        # Coalesce page updates before Qt queues them for the GUI thread.
        now = monotonic()
        previous = self._last_ocr_progress
        self._pending_ocr_progress = (index, current, total, label)
        if (previous is None or index != previous[0] or total != previous[2]
                or current < previous[1] or previous[1] < total <= current
                or label == OCR_SAVING_LABEL
                or now - self._last_ocr_progress_at >= _OCR_PROGRESS_INTERVAL):
            self._flush_ocr_progress(now)

    def _flush_ocr_progress(self, now: float) -> None:
        pending = self._pending_ocr_progress
        if pending is None:
            return
        self._pending_ocr_progress = None
        if pending != self._last_ocr_progress:
            self._last_ocr_progress = pending
            self._last_ocr_progress_at = now
            self.task_progress.emit(*pending)

    def _dispatch_step_changed(self, index: int, status: str) -> None:
        self._flush_ocr_progress(monotonic())
        self._last_ocr_progress = None
        self.step_changed.emit(index, status)

    def run(self) -> None:
        runner: ScenarioRunner | None = None
        try:
            runner = ScenarioRunner(
                repository=self.repository, paths=self.paths, scenario=self.scenario, progress=self.progress.emit,
                step_changed=self._dispatch_step_changed, task_progress=self._dispatch_task_progress,
                cancel_check=self.is_cancelled, run_id=self.run_id, started_at=self.started_at,
                output_stamp=self.output_stamp,
            )
            runner.ocr_file_summary_callback = self._collect_ocr_summary
            if self.mode == 'preview':
                result = runner.preview(self.target_step_id, self.preview_rows,
                                        full_file_references=self.full_file_references)
            else:
                result = runner.run()
        except Exception as exc:
            result = {'status': 'error', 'error': {'message': str(exc), 'traceback': safe_exception_report(exc)}}
        finally:
            if runner is not None:
                try:
                    runner.close()
                except Exception as close_exc:
                    # Qt must receive a completion signal even if cleanup
                    # failed. Otherwise the global excepthook terminates the
                    # entire application instead of showing a scenario error.
                    log_ignored_exception("Szenario-Worker: Bereinigung fehlgeschlagen", close_exc)
                    if not isinstance(locals().get('result'), dict) or result.get('status') not in {'error', 'cancelled'}:
                        result = {'status': 'error', 'error': {
                            'message': f'Szenario-Bereinigung fehlgeschlagen: {close_exc}',
                            'traceback': safe_exception_report(close_exc),
                        }}
        if not isinstance(result, dict):
            result = {'status': 'error', 'error': {'message': 'Ungültiges Ausführungsergebnis'}}
        existing_error_log = str(result.get('error_log', '') or '').strip()
        if result.get('status') == 'error' and (
            not existing_error_log or not Path(existing_error_log).is_file()
        ):
            # A failure in ScenarioRunner.__init__, validation or store setup
            # precedes ordinary run logs. Persist the failure in the scenario.
            error = result.get('error') or {}
            if isinstance(error, dict):
                try:
                    directory = self.repository.logs_dir(str(self.scenario.get('id', '')))
                    report = write_failure_log(directory, self.run_id or self.mode, [
                        f"Szenario: {self.scenario.get('name', '')}",
                        f"Modus: {self.mode}",
                        str(error.get('traceback') or error.get('message') or 'Unbekannter Fehler'),
                    ])
                    if report is not None:
                        result['error_log'] = str(report)
                except Exception as exc:
                    log_ignored_exception("Fehlerbericht aus Worker konnte nicht erstellt werden", exc)
        result['_worker_context'] = {'mode': self.mode, 'scenario_id': str(self.scenario.get('id', '')), 'scenario_name': str(self.scenario.get('name', 'Szenario')), 'target_step_id': self.target_step_id, 'run_id': self.run_id, 'started_at': self.started_at}
        self._flush_ocr_progress(monotonic())
        self.completed.emit(result)
