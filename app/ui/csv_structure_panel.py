"""A settings-local progress card; it never closes the task editor."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QTextBrowser, QToolButton, QVBoxLayout, QWidget

from .segmented_progress import SegmentedProgressBar
from .task_visuals import configure_action_tool_button
from .theme import ERROR_BORDER, ERROR_TEXT


XML_STRUCTURE_INITIAL_LIMIT_SECONDS = 15
XML_STRUCTURE_RETRY_LIMIT_SECONDS = 5 * 60


class CsvStructurePanel(QFrame):
    cancelRequested = Signal()
    retryRequested = Signal()
    SHOW_DELAY_MS = 500
    PANEL_WIDTH = 480
    PANEL_HEIGHT = 320
    TITLE = "Prüfen der CSV-Struktur"
    CHECKING_TEXT = "Quellenprüfung"
    SEARCHING_TEXT = "Dateisuche"
    READING_TEXT = "Einlesen der CSV-Dateien"
    WAITING_TEXT = "Warten auf Antwort"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("CsvStructurePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedSize(self.PANEL_WIDTH, self.PANEL_HEIGHT)
        self._host: QWidget | None = None
        self._source_type = "csv_merge"
        self._reading_text = self.READING_TEXT
        self._full_path = ""
        self.state = "idle"
        self.is_busy = False
        self._started = 0.0
        self._overall_timeout_seconds: int | None = None
        self._last_progress = 0.0
        self._phase_text = self.CHECKING_TEXT
        self._progress = {"folders": 0, "files": 0, "records": 0}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        title = QHBoxLayout()
        self.title_label = QLabel(self.TITLE, self)
        self.title_label.setWordWrap(True)
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        title.addWidget(self.title_label, 1)
        self.dismiss_button = QToolButton(self)
        configure_action_tool_button(self.dismiss_button, "cancel", button_size=24, icon_pixels=16)
        self.dismiss_button.setAccessibleName("Status ausblenden")
        self.dismiss_button.clicked.connect(self.hide)
        title.addWidget(self.dismiss_button)
        layout.addLayout(title)
        self.progress_bar = SegmentedProgressBar("#56738D", self)
        layout.addWidget(self.progress_bar)
        self.phase_label = QLabel(self)
        self.phase_label.setTextFormat(Qt.TextFormat.PlainText)
        self.phase_label.setWordWrap(True)
        layout.addWidget(self.phase_label)
        self.reason_text = QTextBrowser(self)
        self.reason_text.setFrameShape(QFrame.Shape.NoFrame)
        self.reason_text.setOpenLinks(False)
        self.reason_text.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.reason_text.setFixedHeight(64)
        self.reason_text.hide()
        layout.addWidget(self.reason_text)
        self.path_label = QLabel(self)
        self.path_label.setTextFormat(Qt.TextFormat.PlainText)
        self.path_label.setWordWrap(False)
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path_label.installEventFilter(self)
        layout.addWidget(self.path_label)
        self.counters_label = QLabel(self)
        self.counters_label.setWordWrap(True)
        layout.addWidget(self.counters_label)
        self.elapsed_label = QLabel(self)
        layout.addWidget(self.elapsed_label)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Abbrechen", self)
        self.cancel_button.setObjectName("CsvStructureCancel")
        self.cancel_button.clicked.connect(self.cancelRequested)
        self.retry_button = QPushButton("Erneut versuchen", self)
        self.retry_button.setObjectName("CsvStructureRetry")
        self.retry_button.clicked.connect(self.retryRequested)
        for button in (self.cancel_button, self.retry_button):
            button.setFixedSize(120, 36)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.retry_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.timeout.connect(self._show_busy)
        self._clock = QTimer(self)
        self._clock.setInterval(100)
        self._clock.timeout.connect(self._tick)
        self.set_host(parent)
        self._style(False)
        self.hide()

    def _style(self, error: bool) -> None:
        border = ERROR_BORDER if error else "#AEB7C2"
        self.setStyleSheet(
            f"QFrame#CsvStructurePanel {{ background: palette(window); border: 1px solid {border}; border-radius: 8px; }}"
            "QFrame#CsvStructurePanel QLabel { border: none; background: transparent; }"
        )
        self.phase_label.setStyleSheet(f"color: {ERROR_TEXT};" if error else "")
        self.reason_text.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; "
            + (f"color: {ERROR_TEXT}; " if error else "") + "}"
        )

    def set_host(self, host: QWidget | None) -> None:
        if self._host is host:
            return
        if self._host is not None:
            self._host.removeEventFilter(self)
        self._host = host
        if host is not None:
            self.setParent(host)
            host.installEventFilter(self)
        self._center()

    def configure_source(self, source_type: str) -> None:
        self._source_type = str(source_type)
        names = {"excel_load": "Excel", "mdb_load": "MDB", "xml_read": "XML"}
        name = names.get(self._source_type, "CSV")
        self.title_label.setText(f"Prüfen der {name}-Struktur")
        self._reading_text = self.READING_TEXT if name == "CSV" else "Einlesen der Daten"

    def _center(self) -> None:
        if self._host is None:
            return
        self.move((self._host.width() - self.width()) // 2,
                  (self._host.height() - self.height()) // 2)
        self.raise_()

    def eventFilter(self, watched, event):
        if watched is self.path_label and event.type() in {QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.FontChange}:
            self._refresh_path_text()
        if watched is self._host and event.type() in {QEvent.Type.Resize, QEvent.Type.Show}:
            self._center()
        return super().eventFilter(watched, event)

    def _set_path_text(self, path: str) -> None:
        self._full_path = path
        self.path_label.setAccessibleDescription(path)
        self.layout().activate()
        self._refresh_path_text()

    def _refresh_path_text(self) -> None:
        self.path_label.setText(self.path_label.fontMetrics().elidedText(
            self._full_path, Qt.TextElideMode.ElideRight, max(0, self.path_label.contentsRect().width())
        ))

    def begin(self, *, max_files: int | None = 25, max_records: int | None = 100,
              overall_timeout_seconds: int | None = None) -> None:
        self._delay.stop()
        self.hide()
        self.state = "busy"
        self.is_busy = True
        self._started = self._last_progress = time.monotonic()
        self._overall_timeout_seconds = overall_timeout_seconds
        self._progress = {"folders": 0, "files": 0, "records": 0,
                          "max_files": max_files, "max_records": max_records}
        self._phase_text = self.CHECKING_TEXT
        self.phase_label.setText(self._phase_text)
        self.reason_text.clear()
        self.reason_text.hide()
        self._set_path_text("")
        self._style(False)
        self.progress_bar.show()
        self.progress_bar.setRange(0, 0)
        self.cancel_button.show()
        self.retry_button.hide()
        self.dismiss_button.hide()
        self._tick()
        self._clock.start()
        self._delay.start(self.SHOW_DELAY_MS)

    def _show_busy(self) -> None:
        if self.is_busy:
            self.show()
            self._center()

    def update_progress(self, progress: dict) -> None:
        if not self.is_busy:
            return
        self._last_progress = time.monotonic()
        self._progress.update(progress)
        phase = str(progress.get("phase", ""))
        if phase in {"read_csv", "open_csv", "decode", "file", "read", "read_done", "open",
                     "file_open", "read_bytes", "sheet_read", "table_read", "mdb_reader_1", "mdb_reader_2",
                     "mdb_reader_3", "xml_open", "xml_read", "xml_parse", "xml_node", "parse_xml", "flatten_xml",
                     "xml_document", "xml_document_done", "xml_schema", "xml_layout", "archive_open", "member_open"}:
            self._phase_text = self._reading_text
        elif phase in {"scan_folder", "open_folder", "check_path", "checkpoint", "folder", "scan",
                       "candidate", "hidden", "folder_open", "folder_next", "entry_type", "entry_link",
                       "entry_file", "checkpoint_read", "checkpoint_row", "folder_stat", "entry", "member_select"}:
            self._phase_text = self.SEARCHING_TEXT
        elif phase not in {"done", "complete"}:
            self._phase_text = self.CHECKING_TEXT
        if phase == "upstream" and "upstream_current" in progress:
            current = int(progress["upstream_current"])
            total = int(progress.get("upstream_total", 0) or 0)
            self._phase_text += f" ({current} / {total})" if total > 0 else f" ({current})"
        self.phase_label.setText(self._phase_text)
        if "path" in progress:
            self._set_path_text(str(progress["path"] or ""))
        self._tick()
        if self.isVisible():
            self._center()

    def _tick(self) -> None:
        elapsed = max(0, int(time.monotonic() - self._started)) if self._started else 0
        duration = f"Dauer: {elapsed // 60:02d}:{elapsed % 60:02d}"
        if self._overall_timeout_seconds is not None:
            minutes, seconds = divmod(self._overall_timeout_seconds, 60)
            duration += f" / {minutes:02d}:{seconds:02d}"
        self.elapsed_label.setText(duration)
        folders = int(self._progress.get("folders", 0) or 0)
        files = int(self._progress.get("files", 0) or 0)
        records = int(self._progress.get("records", 0) or 0)
        def counter(label: str, value: int, limit: str) -> str:
            maximum = self._progress.get(limit)
            return f"{label}: {value}" + (f" (max. {maximum})" if maximum is not None else "")

        if self._source_type == "excel_load":
            lines = [counter("Dateien geprüft", files, "max_files"),
                     f"Tabellenblätter: {int(self._progress.get('sheets', 0) or 0)}",
                     counter("Datensätze", records, "max_records")]
        elif self._source_type == "mdb_load":
            lines = [counter("Dateien geprüft", files, "max_files"),
                     f"Tabellen: {int(self._progress.get('tables', 0) or 0)}",
                     f"Spalten: {int(self._progress.get('column_count', 0) or 0)}"]
        else:
            kind = "XML Dateien" if self._source_type == "xml_read" else "CSV Dateien"
            lines = [f"Ordner geprüft: {folders}, davon:", counter(kind, files, "max_files"),
                     counter("Datensätze", records, "max_records")]
        self.counters_label.setText("\n".join(lines))
        if self.is_busy and time.monotonic() - self._last_progress >= 3:
            self.phase_label.setText(self.WAITING_TEXT)

    def finish(self, status: str, message: str = "") -> None:
        self._delay.stop()
        self._clock.stop()
        self.is_busy = False
        self.state = status
        self.progress_bar.setRange(0, 100)
        self.progress_bar.hide()
        self.cancel_button.hide()
        self._tick()
        if status == "ok":
            self.hide()
            return
        self._style(status in {"error", "timeout"})
        status_text = {"cancelled": "Abbruch", "partial": "Teilweise geprüft"}
        self.phase_label.setText(status_text.get(status, "Prüfungsfehler"))
        if status == "cancelled":
            self.reason_text.clear()
            self.reason_text.hide()
        else:
            self.reason_text.setPlainText(message or "Quelle prüfen und erneut versuchen.")
            self.reason_text.show()
            self.reason_text.verticalScrollBar().setValue(0)
        if status in {"timeout", "partial"} and self._source_type == "xml_read":
            minutes = XML_STRUCTURE_RETRY_LIMIT_SECONDS // 60
            self.retry_button.setText(f"Erneut versuchen (bis zu {minutes} Minuten)")
            self.retry_button.setFixedWidth(max(120, self.retry_button.sizeHint().width()))
        else:
            self.retry_button.setText("Erneut versuchen")
            self.retry_button.setFixedWidth(120)
        self.retry_button.show()
        self.dismiss_button.show()
        self.show()
        self._center()

    def shutdown(self) -> None:
        self._clock.stop()
        self._delay.stop()
        self.progress_bar.setRange(0, 100)
        self.is_busy = False
        self.hide()
