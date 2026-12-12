"""Shared supervised import readers, with the existing CSV API kept compatible."""
from __future__ import annotations

import atexit
import json
import multiprocessing
from multiprocessing import util as _multiprocessing_util  # Register MP exit hook before our bounded cleanup.
import threading
import time
from typing import Any, Callable
import uuid

from PySide6.QtCore import QCoreApplication, QObject, QThread, Qt, Signal, Slot

from app.core.csv_structure_process import (
    CsvStructureProcessScope, csv_structure_process_entry, csv_structure_worker, structure_worker,
)


TIMEOUT_SECONDS = 15.0
POLL_SECONDS = 0.05
_STOP_SECONDS = 0.3
_LIVE_SUPERVISORS: set["_CsvStructureSupervisor"] = set()
_QUIT_APPLICATION: QCoreApplication | None = None


def _error(status: str, message: str, **details: Any) -> dict[str, Any]:
    return {"status": status, "message": message, "error": {"message": message}, **details}


def _progress_key(event: dict[str, Any]) -> tuple[Any, ...] | None:
    # Clock/heartbeat updates must not conceal a blocked network operation.
    fields = ("phase", "path", "folders", "files", "records", "bytes_read", "entries", "checkpoint_rows",
              "upstream_current", "upstream_total", "sheets", "sheet_index", "tables", "table_index",
              "xml_nodes", "bytes", "work_units", "columns", "column_index", "column_count")
    if not any(field in event for field in fields):
        return None
    return tuple(event.get(field) for field in fields)


def _stop_at_application_exit() -> None:
    # No waits or joins on the GUI thread, including during application exit.
    for supervisor in tuple(_LIVE_SUPERVISORS):
        supervisor.cancel()


def _detach_pending_owned_process(process: Any) -> None:
    # A driver may leave TerminateProcess pending even after JobObject closure.
    # Never let multiprocessing's default exit hook join that owned child
    # without a deadline. Its native tree has already received termination.
    from multiprocessing.process import _children
    _children.discard(process)


def _stop_at_interpreter_exit() -> None:
    # Qt's event loop has ended. A bounded final reap is safe here; normal
    # cancel/close callbacks never wait for a process or a QThread.
    workers = tuple(_LIVE_SUPERVISORS)
    for worker in workers:
        worker.cancel()
    deadline = time.monotonic() + 1.5
    for worker in workers:
        remaining = deadline - time.monotonic()
        if remaining > 0:
            worker.wait(max(1, int(remaining * 1000)))
        if worker.process is not None:
            _detach_pending_owned_process(worker.process)


atexit.register(_stop_at_interpreter_exit)


class _CsvStructureSupervisor(QThread):
    progress = Signal(object)
    completed = Signal(object)

    def __init__(self, job_id: str, token: str, snapshot: dict[str, Any], *,
                 timeout_seconds: float, poll_seconds: float,
                 worker_target: Callable[..., None], source_label: str = "CSV",
                 overall_timeout_seconds: float | None = None) -> None:
        # Deliberately no QObject parent: closing the settings page must not
        # destroy a still-running QThread. The live set owns it until finished.
        super().__init__()
        self.job_id = job_id
        self.token = token
        self.snapshot = snapshot
        self.timeout_seconds = max(0.01, float(timeout_seconds))
        self.overall_timeout_seconds = (
            None if overall_timeout_seconds is None else max(0.01, float(overall_timeout_seconds))
        )
        self.poll_seconds = max(0.005, min(0.1, float(poll_seconds)))
        self.worker_target = worker_target
        self.source_label = source_label
        self._cancel_event = threading.Event()
        self.process: Any = None
        self.process_pid: int | None = None
        self.process_exitcode: int | None = None
        self.cleanup_error: str = ""

    def cancel(self) -> None:
        self._cancel_event.set()

    @Slot()
    def release(self) -> None:
        _LIVE_SUPERVISORS.discard(self)
        self.deleteLater()

    def _stop_process(self, process: Any, scope: CsvStructureProcessScope) -> None:
        try:
            process.join(timeout=0.05)
            try:
                scope.close()
            except OSError as exc:
                self.cleanup_error = str(exc)
            if process.is_alive():
                try:
                    process.terminate()
                except OSError as exc:
                    self.cleanup_error = str(exc)
            process.join(timeout=_STOP_SECONDS)
            if process.is_alive():
                try:
                    process.kill()
                except OSError as exc:
                    self.cleanup_error = str(exc)
                process.join(timeout=_STOP_SECONDS)
            self.process_exitcode = process.exitcode
        finally:
            if not process.is_alive():
                process.close()
            else:
                self.cleanup_error = f"{self.source_label}-Leseprozess wurde beendet, wartet jedoch noch auf eine Betriebssystemantwort"
                _detach_pending_owned_process(process)
            self.process = None

    def run(self) -> None:
        started_at = last_progress_at = time.monotonic()
        overall_deadline = (
            None if self.overall_timeout_seconds is None else started_at + self.overall_timeout_seconds
        )
        last_progress: dict[str, Any] = {}
        previous_key = None
        last_emitted = 0.0
        pending_progress = False
        result: dict[str, Any] | None = None
        partial_xml_structure: dict[str, Any] | None = None
        receive = send = process = scope = None
        started = False
        try:
            if self._cancel_event.is_set():
                return
            scope = CsvStructureProcessScope()
            context = multiprocessing.get_context("spawn")
            receive, send = context.Pipe(duplex=True)
            process = context.Process(target=csv_structure_process_entry,
                                      args=(send, self.snapshot, self.worker_target), daemon=False)
            self.process = process
            # Spawn/start and all pipe reads happen here, never on the GUI thread.
            process.start()
            started = True
            self.process_pid = process.pid
            scope.assign(process)
            send.close()
            send = None
            receive.send(("start", scope.start_options(process)))
            while not self._cancel_event.is_set():
                now = time.monotonic()
                if pending_progress and now - last_emitted >= 0.1:
                    self.progress.emit({"job_id": self.job_id, "value": last_progress})
                    last_emitted = now
                    pending_progress = False
                deadline = overall_deadline if overall_deadline is not None else last_progress_at + self.timeout_seconds
                if now >= deadline:
                    if overall_deadline is None:
                        reason = (f"Die {self.source_label}-Strukturerkennung hat seit "
                                  f"{self.timeout_seconds:g} Sekunden keinen Fortschritt gemeldet.")
                    else:
                        reason = f"Das Zeitlimit für die {self.source_label}-Strukturerkennung ist erreicht."
                    if partial_xml_structure is None:
                        message = f"{reason} Quelle oder Netzwerkverbindung prüfen und erneut versuchen."
                        result = _error("timeout", message)
                    else:
                        accepted = partial_xml_structure["accepted_files"]
                        message = (f"{reason} Die Spalten aus {accepted} eingelesenen XML-Dateien "
                                   "wurden übernommen. Weitere Spalten können hinzukommen.")
                        result = {**partial_xml_structure, "status": "partial", "message": message}
                    result.update(progress=last_progress, elapsed_seconds=now - started_at)
                    break
                wait = min(self.poll_seconds, deadline - now)
                if receive.poll(wait):
                    try:
                        message = receive.recv()
                    except (EOFError, OSError) as exc:
                        raise RuntimeError(f"{self.source_label}-Leseprozess wurde ohne vollständiges Ergebnis beendet") from exc
                    if overall_deadline is not None and time.monotonic() >= overall_deadline:
                        continue
                    if not isinstance(message, tuple) or len(message) != 2:
                        raise ValueError(f"Ungültige Antwort des {self.source_label}-Leseprozesses")
                    kind, value = message
                    if kind == "ready" and isinstance(value, dict) and value.get("pid") == process.pid:
                        continue
                    if kind == "progress" and isinstance(value, dict):
                        key = _progress_key(value)
                        now = time.monotonic()
                        if key is not None and key != previous_key:
                            previous_key = key
                            last_progress_at = now
                        last_progress = {**value, "elapsed_seconds": now - started_at}
                        pending_progress = True
                        if now - last_emitted >= 0.1:
                            self.progress.emit({"job_id": self.job_id, "value": last_progress})
                            last_emitted = now
                            pending_progress = False
                    elif kind == "partial" and isinstance(value, dict) and self.snapshot.get("step_type") == "xml_read":
                        contract = value.get("xml_structure_contract")
                        if isinstance(contract, dict) and contract.get("keys") and value.get("accepted_files", 0) > 0:
                            partial_xml_structure = value
                    elif kind == "result" and isinstance(value, dict):
                        if value.get("status") not in {"ok", "error"}:
                            raise ValueError(f"Ungültiges Ergebnis des {self.source_label}-Leseprozesses")
                        result = value
                        break
                    elif kind == "error" and isinstance(value, str):
                        result = _error("error", value)
                        break
                    else:
                        raise ValueError(f"Ungültige Antwort des {self.source_label}-Leseprozesses")
                elif not process.is_alive() and not receive.poll(0):
                    # A child can send its result and exit between the first
                    # poll and the liveness check. Drain the final queued
                    # message before diagnosing an incomplete response.
                    raise RuntimeError(f"{self.source_label}-Leseprozess wurde unerwartet beendet (Code {process.exitcode})")
        except Exception as exc:
            result = _error("error", f"{self.source_label}-Strukturerkennung: {exc}")
        finally:
            for connection in (receive, send):
                if connection is not None:
                    connection.close()
            if process is not None:
                try:
                    if started:
                        self._stop_process(process, scope)
                    else:
                        process.close()
                        self.process = None
                except Exception as exc:
                    if result is None or result.get("status") not in {"error", "timeout"}:
                        result = _error("error", f"{self.source_label}-Leseprozess konnte nicht beendet werden: {exc}")
            if scope is not None:
                try:
                    scope.close()
                except Exception as exc:
                    self.cleanup_error = str(exc)
        if not self._cancel_event.is_set():
            if result is None:
                result = _error("error", f"{self.source_label}-Strukturerkennung wurde ohne Ergebnis beendet")
            self.completed.emit({"job_id": self.job_id, "value": result})


class CsvStructureController(QObject):
    progress = Signal(str, object)
    completed = Signal(str, object)
    idle = Signal()

    def __init__(self, parent: QObject | None = None, *, timeout_seconds: float = TIMEOUT_SECONDS,
                 poll_seconds: float = POLL_SECONDS,
                 worker_target: Callable[..., None] = csv_structure_worker, source_label: str = "CSV") -> None:
        super().__init__(parent)
        self.timeout_seconds = float(timeout_seconds)
        self.poll_seconds = float(poll_seconds)
        self.worker_target = worker_target
        self.source_label = str(source_label or "Datei").strip() or "Datei"
        self._jobs: dict[str, _CsvStructureSupervisor] = {}
        self._active_id: str | None = None
        self._closed = False
        # This closure owns only the jobs mapping, never the deleted QObject.
        jobs = self._jobs
        self.destroyed.connect(lambda *_: [job.cancel() for job in tuple(jobs.values())])
        global _QUIT_APPLICATION
        application = QCoreApplication.instance()
        if application is not None and application is not _QUIT_APPLICATION:
            application.aboutToQuit.connect(_stop_at_application_exit)
            _QUIT_APPLICATION = application

    def is_running(self) -> bool:
        return self._active_id is not None

    def request(self, token: str, snapshot: dict[str, Any], *,
                overall_timeout_seconds: float | None = None) -> None:
        """Check inactivity by default, or apply a fixed deadline for this request."""
        self.cancel()
        token = str(token)
        if self._closed:
            self.completed.emit(token, _error("error", f"{self.source_label}-Strukturerkennung ist bereits geschlossen"))
            if not self._jobs:
                self.idle.emit()
            return
        worker = None
        try:
            # Reject widgets/Path objects and detach nested mutable settings.
            plain = json.loads(json.dumps(snapshot, ensure_ascii=False, allow_nan=False))
            if not isinstance(plain, dict):
                raise ValueError(f"{self.source_label}-Einstellungen müssen ein einfaches Objekt sein")
            job_id = uuid.uuid4().hex
            worker = _CsvStructureSupervisor(job_id, token, plain, timeout_seconds=self.timeout_seconds,
                                             poll_seconds=self.poll_seconds, worker_target=self.worker_target,
                                             source_label=self.source_label, overall_timeout_seconds=overall_timeout_seconds)
            self._jobs[job_id] = worker
            self._active_id = job_id
            _LIVE_SUPERVISORS.add(worker)
            worker.progress.connect(self._receive_progress, Qt.ConnectionType.QueuedConnection)
            worker.completed.connect(self._receive_completed, Qt.ConnectionType.QueuedConnection)
            worker.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
            worker.finished.connect(worker.release, Qt.ConnectionType.QueuedConnection)
            worker.start()
        except Exception as exc:
            self._active_id = None
            if worker is not None:
                self._jobs.pop(worker.job_id, None)
                _LIVE_SUPERVISORS.discard(worker)
                worker.deleteLater()
            self.completed.emit(token, _error("error", f"{self.source_label}-Strukturerkennung konnte nicht gestartet werden: {exc}"))
            if not self._jobs:
                self.idle.emit()

    def cancel(self) -> None:
        job_id, self._active_id = self._active_id, None
        job = self._jobs.get(job_id) if job_id is not None else None
        if job is not None:
            job.cancel()
            self.completed.emit(job.token, {"status": "cancelled", "message": f"{self.source_label}-Strukturerkennung abgebrochen"})

    def shutdown(self) -> None:
        self._closed = True
        self.cancel()
        for job in tuple(self._jobs.values()):
            job.cancel()

    @Slot(object)
    def _receive_progress(self, message: dict[str, Any]) -> None:
        if message["job_id"] == self._active_id:
            job = self._jobs.get(self._active_id)
            if job is not None:
                self.progress.emit(job.token, message["value"])

    @Slot(object)
    def _receive_completed(self, message: dict[str, Any]) -> None:
        if message["job_id"] == self._active_id:
            job = self._jobs.get(self._active_id)
            self._active_id = None
            if job is not None:
                self.completed.emit(job.token, message["value"])

    @Slot()
    def _finished(self) -> None:
        worker = self.sender()
        if isinstance(worker, _CsvStructureSupervisor):
            self._jobs.pop(worker.job_id, None)
        if not self._jobs:
            self.idle.emit()


class StructureController(CsvStructureController):
    """All import formats share the exact CSV lifecycle and owned-job machinery."""

    def __init__(self, parent: QObject | None = None, *, timeout_seconds: float = TIMEOUT_SECONDS,
                 poll_seconds: float = POLL_SECONDS, worker_target: Callable[..., None] = structure_worker,
                 source_label: str = "Datei") -> None:
        super().__init__(parent, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds,
                         worker_target=worker_target, source_label=source_label)
