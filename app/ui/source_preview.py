"""Background generation of file-list previews for CSV and XML editors."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal, Slot

from app.core.source_preview import source_preview_snapshot
from app.workers import ScenarioWorker
from app.runner import DEFAULT_PREVIEW_ROWS


class SourcePreviewController(QObject):
    completed = Signal(str, str, object)
    idle = Signal()

    def __init__(self, repository, paths, parent=None) -> None:
        super().__init__(parent)
        self.repository = repository
        self.paths = paths
        self._worker = None
        self._active = None
        self._queued = None
        self._active_valid = False
        self._delivered = False

    def is_running(self) -> bool:
        return self._worker is not None or self._queued is not None

    def request(self, token: str, reference: str, scenario: dict, *, full_file_references: bool = False) -> None:
        self.cancel()
        try:
            snapshot, target = source_preview_snapshot(scenario, reference)
        except Exception as exc:
            self.completed.emit(token, reference, {"status": "error", "error": {"message": str(exc)}})
            return
        self._queued = (token, reference, snapshot, target, bool(full_file_references))
        self._start_next()

    def cancel(self) -> None:
        self._queued = None
        self._active_valid = False
        if self._worker is not None:
            self._worker.cancel()

    def _start_next(self) -> None:
        if self._worker is not None or self._queued is None:
            return
        self._active, self._queued = self._queued, None
        token, reference, snapshot, target, full_file_references = self._active
        self._active_valid = True
        self._delivered = False
        try:
            worker = ScenarioWorker(self.repository, self.paths, snapshot, mode="preview",
                                    target_step_id=target, preview_rows=DEFAULT_PREVIEW_ROWS,
                                    full_file_references=full_file_references)
            self._worker = worker
            worker.completed.connect(self._receive, Qt.ConnectionType.QueuedConnection)
            worker.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
            worker.start()
        except Exception as exc:
            worker, self._worker = self._worker, None
            self._active = None
            self._active_valid = False
            if worker is not None:
                worker.deleteLater()
            self.completed.emit(token, reference, {"status": "error", "error": {"message": str(exc)}})
            self.idle.emit()

    @Slot(object)
    def _receive(self, result) -> None:
        if self._active_valid and self._active is not None:
            self._delivered = True
            token, reference, _snapshot, _target, _full_file_references = self._active
            self.completed.emit(token, reference, result)

    @Slot()
    def _finished(self) -> None:
        if self._active_valid and not self._delivered and self._active is not None:
            token, reference, _snapshot, _target, _full_file_references = self._active
            self.completed.emit(token, reference, {
                "status": "error", "error": {"message": "Die automatische Vorschau wurde ohne Ergebnis beendet"},
            })
        worker, self._worker = self._worker, None
        self._active = None
        self._active_valid = False
        if worker is not None:
            worker.deleteLater()
        if self._queued is not None:
            self._start_next()
        else:
            self.idle.emit()
