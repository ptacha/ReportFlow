from __future__ import annotations

from functools import partial
from pathlib import Path
from threading import Event
from typing import Callable

from PySide6.QtCore import QLocale, QSignalBlocker, Qt, QThread, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout,
    QLabel, QProgressBar, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from app.core.diagnostics import log_ignored_exception
from app.data_reserve import (
    DataReserve, RESERVE_SETTINGS_FILENAME, ReserveCancelled,
    create_automatic_data_reserve, create_dated_data_reserve, default_reserve_directory,
)
from app.error_reporting import safe_exception_text
from app.json_store import JsonStore
from app.storage_maintenance import CleanupResult, StorageUsage, clean_preview_cache, clean_storage, scan_storage
from .dialogs import FORM_CONTROL_HEIGHT, configure_text_button
from .task_visuals import configure_action_tool_button


STORAGE_TITLE = "Speicherbelegung"


def _configure_reserve_button(button: QPushButton) -> QPushButton:
    configure_text_button(button)
    button.setStyleSheet("QPushButton { padding-left: 12px; padding-right: 12px; }")
    return button


def automatic_reserve_enabled(data_dir: Path) -> bool:
    try:
        settings = JsonStore.read(data_dir / RESERVE_SETTINGS_FILENAME, {})
    except (OSError, ValueError) as exc:
        log_ignored_exception("Einstellung der automatischen Datensicherung konnte nicht gelesen werden", exc)
        return False
    if not isinstance(settings, dict):
        return False
    if "enabled" in settings:
        return settings["enabled"] is True
    # Older installations stored the opt-in as an absolute destination directory.
    directory = settings.get("directory")
    return isinstance(directory, str) and Path(directory).is_absolute()


def _size_text(size: int) -> str:
    if not size:
        return "0 MB"
    if size < 100_000:
        return "< 0,1 MB"
    locale = QLocale(QLocale.Language.German)
    return locale.toString(size / 1_000_000, "f", 1) + " MB"


class _StorageWorker(QThread):
    def __init__(self, operation: Callable[[], object], parent: QWidget) -> None:
        super().__init__(parent)
        self.operation = operation
        self.result: object = None
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            self.result = self.operation()
        except Exception as exc:
            self.error = exc


class StorageDialog(QDialog):
    def __init__(
        self, data_dir: Path, protected_caches: tuple[Path, ...], parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("storageDialog")
        self.setWindowTitle(STORAGE_TITLE)
        self.setModal(True)
        self.setMinimumWidth(480)
        self._data_dir = data_dir
        self._protected_caches = protected_caches
        self._worker: _StorageWorker | None = None
        self._reserve_cancel: Event | None = None
        self._usage: StorageUsage | None = None
        self._scan_note = ""
        self._automatic_enabled = automatic_reserve_enabled(data_dir)
        try:
            self._reserve_directory = default_reserve_directory()
        except OSError:
            self._reserve_directory = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(12)
        figures = QGridLayout()
        figures.setColumnStretch(0, 1)
        self.preview_clean_button = QToolButton(self)
        self.clean_button = QToolButton(self)
        for button, title in (
            (self.preview_clean_button, "Bereinigung des Vorschau-Caches"),
            (self.clean_button, "Bereinigung alter Tabellen"),
        ):
            configure_action_tool_button(button, "delete", button_size=FORM_CONTROL_HEIGHT, icon_pixels=24)
            button.setAccessibleName(title)
        self.preview_clean_button.clicked.connect(self._clean_preview)
        self.clean_button.clicked.connect(self._clean)
        cleanup_buttons = {"preview_reclaimable": self.preview_clean_button, "reclaimable": self.clean_button}
        self._figures: dict[str, QLabel] = {}
        for row, (key, title) in enumerate((
            ("total", "Datenordner insgesamt"),
            ("tables", "Zwischentabellen, davon:"),
            ("preview_reclaimable", "Vorschau-Cache freigebbar"),
            ("reclaimable", "Alte Tabellen freigebbar"),
            ("results", "Ergebnisdateien"),
            ("other", "Sonstige Dateien"),
        )):
            label = QLabel(title, self)
            if key in cleanup_buttons:
                label.setIndent(14)
                figures.addWidget(cleanup_buttons[key], row, 2)
            if key == "total":
                font = label.font()
                font.setBold(True)
                label.setFont(font)
            value = QLabel("–", self)
            value.setObjectName(f"storageSize_{key}")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._figures[key] = value
            figures.addWidget(label, row, 0)
            figures.addWidget(value, row, 1)
        layout.addLayout(figures)

        self._automatic = QCheckBox("Automatische Sicherung beim Schließen", self)
        self._automatic.setChecked(self._automatic_enabled)
        self._automatic.toggled.connect(self._toggle_automatic)
        layout.addWidget(self._automatic)
        layout.addWidget(self._reserve_location_label(self))

        self._status = QLabel(self)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._backup_progress = QProgressBar(self)
        self._backup_progress.setRange(0, 0)
        self._backup_progress.setTextVisible(False)
        layout.addWidget(self._backup_progress)

        actions = QHBoxLayout()
        self.backup_button = _configure_reserve_button(QPushButton("Sicherung erstellen", self))
        self.close_button = _configure_reserve_button(QPushButton("Schließen", self))
        self.backup_button.clicked.connect(self._backup)
        self.close_button.clicked.connect(self.reject)
        self.close_button.setDefault(True)
        actions.addWidget(self.backup_button)
        actions.addStretch()
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        self._scan()

    def _reserve_location_label(self, parent: QWidget) -> QLabel:
        directory = self._reserve_directory or "Temporärer Ordner nicht verfügbar"
        label = QLabel(f"Speicherort: {directory}", parent)
        label.setObjectName("reserveLocation")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    @Slot(bool)
    def _toggle_automatic(self, checked: bool) -> None:
        try:
            JsonStore.write_atomic(
                self._data_dir / RESERVE_SETTINGS_FILENAME,
                {"enabled": checked},
                backup=False,
            )
        except (OSError, ValueError) as exc:
            self._status.setText(safe_exception_text(exc))
            with QSignalBlocker(self._automatic):
                self._automatic.setChecked(self._automatic_enabled)
            return
        self._automatic_enabled = checked
        self._scan()

    def _scan(self) -> None:
        self._start(
            partial(scan_storage, self._data_dir, protected_caches=self._protected_caches),
            "Ermittlung der Speicherbelegung …",
        )

    @Slot()
    def _clean(self) -> None:
        if self._worker is not None or self._usage is None or not self._usage.reclaimable:
            return
        self._start(
            partial(clean_storage, self._data_dir, protected_caches=self._protected_caches),
            "Bereinigung der Tabellen früherer Ausführungen …",
        )

    @Slot()
    def _clean_preview(self) -> None:
        if self._worker is not None or self._usage is None or not self._usage.preview_reclaimable:
            return
        self._start(
            partial(clean_preview_cache, self._data_dir, protected_caches=self._protected_caches),
            "Bereinigung des Vorschau-Caches …",
        )

    @Slot()
    def _backup(self) -> None:
        if self._worker is not None:
            return
        options = QDialog(self)
        options.setWindowTitle("Sicherungsumfang")
        layout = QVBoxLayout(options)
        explanation = QLabel("Szenarien, Einstellungen und Ausführungsverlauf", options)
        layout.addWidget(explanation)
        results = QCheckBox("Ergebnisdateien einschließen", options)
        results.setChecked(True)
        tables = QCheckBox("Zwischentabellen einschließen", options)
        layout.addWidget(results)
        layout.addWidget(tables)
        layout.addWidget(self._reserve_location_label(options))
        buttons = QDialogButtonBox(options)
        _configure_reserve_button(buttons.addButton("Erstellen", QDialogButtonBox.ButtonRole.AcceptRole))
        _configure_reserve_button(buttons.addButton("Abbrechen", QDialogButtonBox.ButtonRole.RejectRole))
        buttons.accepted.connect(options.accept)
        buttons.rejected.connect(options.reject)
        layout.addWidget(buttons)
        accepted = options.exec() == QDialog.DialogCode.Accepted
        include_results, include_tables = results.isChecked(), tables.isChecked()
        options.deleteLater()
        if not accepted:
            return

        self._reserve_cancel = Event()
        self._start(
            partial(
                create_dated_data_reserve, self._data_dir, self._reserve_directory,
                include_results=include_results, include_tables=include_tables,
                cancelled=self._reserve_cancel.is_set,
            ),
            "Erstellung der Sicherung …",
        )

    def _start(self, operation: Callable[[], object], status: str) -> None:
        self._status.setText(status)
        worker = _StorageWorker(operation, self)
        self._worker = worker
        worker.finished.connect(self._finished)
        self._update_controls()
        worker.start()

    @Slot()
    def _finished(self) -> None:
        worker, self._worker = self._worker, None
        if worker is None:
            return
        self._reserve_cancel = None
        result, error = worker.result, worker.error
        worker.deleteLater()
        if isinstance(error, ReserveCancelled):
            self._status.setText("Abbruch der Sicherung")
        elif error is not None:
            self._status.setText(safe_exception_text(error))
        elif isinstance(result, StorageUsage):
            self._usage = result
            for key, label in self._figures.items():
                label.setText(_size_text(getattr(result, key)))
            self._status.setText(self._scan_note)
            self._scan_note = ""
        elif isinstance(result, CleanupResult):
            self._usage = None
            self._scan_note = f"Freigegebener Speicher: {_size_text(result.removed_bytes)}"
            if result.failed:
                self._scan_note += f" · Nicht gelöschte Dateien: {len(result.failed)}"
            self._scan()
            return
        elif isinstance(result, DataReserve):
            self._status.setText(f"Sicherung erstellt: {result.path}\nGröße: {_size_text(result.archive_bytes)}")
        self._update_controls()

    def _update_controls(self) -> None:
        idle = self._worker is None
        self.clean_button.setEnabled(idle and bool(self._usage and self._usage.reclaimable))
        self.preview_clean_button.setEnabled(idle and bool(self._usage and self._usage.preview_reclaimable))
        self.backup_button.setEnabled(idle and self._usage is not None)
        self._automatic.setEnabled(idle)
        self._backup_progress.setVisible(self._reserve_cancel is not None)
        self.close_button.setText("Abbrechen" if self._reserve_cancel else "Schließen")
        self.close_button.setEnabled(idle or bool(self._reserve_cancel and not self._reserve_cancel.is_set()))

    def reject(self) -> None:
        if self._worker is None:
            super().reject()
        elif self._reserve_cancel is not None:
            self._reserve_cancel.set()
            self._status.setText("Abbruch der Sicherung …")
            self._update_controls()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._worker is not None:
            self.reject()
            event.ignore()
            return
        super().closeEvent(event)


class CloseReserveDialog(QDialog):
    def __init__(self, data_dir: Path, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Datensicherung")
        self.setMinimumWidth(400)
        self._cancel = Event()

        def make_reserve() -> DataReserve:
            return create_automatic_data_reserve(data_dir, cancelled=self._cancel.is_set)

        self._worker = _StorageWorker(make_reserve, self)
        self._worker.finished.connect(self._finished)
        layout = QVBoxLayout(self)
        self._message = QLabel("Prüfung der Datensicherung …", self)
        self._message.setTextFormat(Qt.TextFormat.PlainText)
        self._message.setWordWrap(True)
        layout.addWidget(self._message)
        self._progress = QProgressBar(self)
        self._progress.setRange(0, 0)
        self._progress.setTextVisible(False)
        layout.addWidget(self._progress)
        actions = QHBoxLayout()
        actions.addStretch()
        self._back = _configure_reserve_button(QPushButton("Zurück", self))
        self._back.clicked.connect(self.reject)
        self._back.hide()
        self._skip = _configure_reserve_button(QPushButton("Ohne Sicherung schließen", self))
        self._skip.clicked.connect(self._skip_backup)
        actions.addWidget(self._back)
        actions.addWidget(self._skip)
        layout.addLayout(actions)
        self._worker.start()

    @Slot()
    def _skip_backup(self) -> None:
        if not self._worker.isFinished():
            self._cancel.set()
            self._skip.setEnabled(False)
            self._message.setText("Abbruch der Datensicherung …")
            return
        self.accept()

    @Slot()
    def _finished(self) -> None:
        error = self._worker.error
        if error is None or isinstance(error, ReserveCancelled):
            self.accept()
            return
        self._message.setText(f"Datensicherung fehlgeschlagen\n{safe_exception_text(error)}")
        self._progress.hide()
        self._back.show()
        self._skip.setEnabled(True)

    def reject(self) -> None:
        if self._worker.isFinished():
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._worker.isFinished():
            event.ignore()
            return
        super().closeEvent(event)
