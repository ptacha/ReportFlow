from __future__ import annotations

import copy
import re
from datetime import datetime
from pathlib import Path

from app.paths import AppPaths
from app.core.failure_logging import write_failure_log
from typing import Any

from PySide6.QtCore import QSignalBlocker, QThread, Qt, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QGridLayout, QHBoxLayout, QScrollBar, QSizePolicy, QSpinBox, QTextEdit,
    QToolButton, QWidget,
)

from app.branding import APP_NAME
from app.ocr_progress import ocr_file_summary, ocr_progress_summary
from app.ui.check_window import (
    CHECK_BACKGROUND,
    CHECK_ERROR,
    CHECK_OK,
    CHECK_TEXT,
    CHECK_WARNING,
)
from app.ui.scenario_check_dialog import ScenarioCheckSummary, ScenarioCheckWorker
from app.ui.terminal_log_view import TerminalLogView


_LIVE_LIMIT = 150
_HISTORY_PAGE_SIZE = 150


def _live_tail(entries: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    tail = []
    ordinary = 0
    for entry in reversed(entries):
        if entry[1] in {"WARN", "ERROR"}:
            tail.append(entry)
        elif ordinary < _LIVE_LIMIT:
            tail.append(entry)
            ordinary += 1
    tail.reverse()
    return tail


class ScenarioTerminal(QWidget):

    check_completed = Signal(object, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: ScenarioCheckWorker | None = None
        self._scenario: dict = {}
        self._check_output_stamp = ""
        self._preflight_logs_directory: Path | None = None
        self._live_entries: list[tuple[str, str, str]] = []
        self._check_entries: list[tuple[str, str, str]] = []
        self._pending_balance: list[tuple[str, str, str]] = []
        self._collecting_balance = False
        self._live_session_id = ""
        self._execution_active = False
        self._view_mode = "live"
        self._details_run_id = ""
        self._history_entries: list[tuple[str, str, str]] = []
        self._build_ui()

    @property
    def is_checking(self) -> bool:
        return self._thread is not None and self._thread.isRunning()

    def _build_ui(self) -> None:
        self.setObjectName("scenario_terminal")
        self.setAutoFillBackground(False)

        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(0)
        layout.setVerticalSpacing(0)

        self.log = TerminalLogView(self)
        self.log.set_live_limit(_LIVE_LIMIT)
        self.log.setObjectName("scenario_terminal_log")
        self.log.setReadOnly(True)
        self.log.setUndoRedoEnabled(False)
        self.log.setAcceptRichText(True)
        self.log.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.log.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.log.setStyleSheet(
            f"QTextEdit {{ background: {CHECK_BACKGROUND}; color: {CHECK_TEXT}; border: 0px; "
            "padding: 8px 22px 8px 22px; selection-background-color: #444444; }"
        )
        log_font = QFont("Consolas")
        log_font.setPointSize(10)
        self.log.setFont(log_font)
        self.log.setTabStopDistance(72.0)

        self.vertical_scrollbar = QScrollBar(Qt.Orientation.Vertical, self)
        self.horizontal_scrollbar = QScrollBar(Qt.Orientation.Horizontal, self)
        self.vertical_scrollbar.setObjectName("scenario_terminal_vertical_scrollbar")
        self.horizontal_scrollbar.setObjectName("scenario_terminal_horizontal_scrollbar")
        self._bind_external_scrollbar(self.log.verticalScrollBar(), self.vertical_scrollbar)
        self._bind_external_scrollbar(self.log.horizontalScrollBar(), self.horizontal_scrollbar)

        corner = QWidget(self)
        corner.setObjectName("scenario_terminal_scroll_corner")
        corner.setFixedSize(
            self.vertical_scrollbar.sizeHint().width(),
            self.horizontal_scrollbar.sizeHint().height(),
        )

        layout.addWidget(self.log, 0, 0)
        layout.addWidget(self.vertical_scrollbar, 0, 1, 2, 1)
        layout.addWidget(self.horizontal_scrollbar, 2, 0)
        layout.addWidget(corner, 2, 1)

        self.history_footer = QWidget(self)
        self.history_footer.setObjectName("scenario_terminal_history_footer")
        self.history_footer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.history_footer.setFont(log_font)
        footer_height = self.log.fontMetrics().height() + 8
        self.history_footer.setFixedHeight(footer_height)
        self.history_footer.setStyleSheet(f"""
            QWidget#scenario_terminal_history_footer {{ background: {CHECK_BACKGROUND}; }}
            QSpinBox, QToolButton {{
                background: {CHECK_BACKGROUND}; color: {CHECK_TEXT};
                border: 1px solid transparent; padding: 0 3px;
            }}
            QSpinBox QLineEdit {{
                background: {CHECK_BACKGROUND}; color: {CHECK_TEXT};
                border: 0; padding: 0; selection-background-color: #444444;
                selection-color: {CHECK_TEXT};
            }}
            QSpinBox:focus, QToolButton:focus {{ border-color: {CHECK_TEXT}; }}
            QToolButton:disabled {{ color: #8C753C; }}
            QCheckBox {{ color: {CHECK_TEXT}; spacing: 5px; }}
        """)
        footer_layout = QGridLayout(self.history_footer)
        footer_layout.setContentsMargins(12, 0, 12, 0)
        footer_layout.setSpacing(0)
        footer_layout.setColumnStretch(0, 1)
        footer_layout.setColumnStretch(2, 1)
        self.history_pager = QWidget(self.history_footer)
        pager_layout = QHBoxLayout(self.history_pager)
        pager_layout.setContentsMargins(0, 0, 0, 0)
        pager_layout.setSpacing(4)

        self.history_page = QSpinBox(self.history_pager)
        self.history_page.setObjectName("scenario_terminal_history_page")
        self.history_page.setAccessibleName("Protokollseite")
        self.history_page.setPrefix("Seite ")
        self.history_page.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.history_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.history_page.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.history_page.setFixedHeight(footer_height)
        self.history_page.setKeyboardTracking(False)
        self.history_page.valueChanged.connect(self._render_history_page)

        self.history_previous = QToolButton(self.history_pager)
        self.history_previous.setObjectName("scenario_terminal_history_previous")
        self.history_next = QToolButton(self.history_pager)
        self.history_next.setObjectName("scenario_terminal_history_next")
        for button, text, label in (
            (self.history_previous, "‹", "Vorherige Protokollseite"),
            (self.history_next, "›", "Nächste Protokollseite"),
        ):
            button.setText(text)
            button.setAccessibleName(label)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setFixedSize(max(24, footer_height), footer_height)
        self.history_previous.clicked.connect(self.history_page.stepDown)
        self.history_next.clicked.connect(self.history_page.stepUp)
        QWidget.setTabOrder(self.history_previous, self.history_page)
        QWidget.setTabOrder(self.history_page, self.history_next)

        pager_layout.addWidget(self.history_previous)
        pager_layout.addWidget(self.history_page)
        pager_layout.addWidget(self.history_next)
        footer_layout.addWidget(self.history_pager, 0, 1)
        self.auto_refresh = QCheckBox("Automatische Aktualisierung", self.history_footer)
        self.auto_refresh.setObjectName("scenario_terminal_auto_refresh")
        self.auto_refresh.toggled.connect(self._auto_refresh_changed)
        footer_layout.addWidget(self.auto_refresh, 0, 2, Qt.AlignmentFlag.AlignRight)
        self._update_footer()
        layout.addWidget(self.history_footer, 1, 0)
        layout.setRowStretch(0, 1)
        layout.setColumnStretch(0, 1)

    @staticmethod
    def _bind_external_scrollbar(internal: QScrollBar, external: QScrollBar) -> None:
        def sync_range(minimum: int, maximum: int) -> None:
            external.setRange(minimum, maximum)
            external.setPageStep(internal.pageStep())
            external.setSingleStep(internal.singleStep())

        internal.rangeChanged.connect(sync_range)
        internal.valueChanged.connect(external.setValue)
        external.valueChanged.connect(internal.setValue)
        sync_range(internal.minimum(), internal.maximum())
        external.setValue(internal.value())

    def start_check(self, scenario: dict, *, results_dir: Path | None = None, paths: AppPaths | None = None) -> bool:
        if self.is_checking:
            return False
        # No source tasks means no preflight session, terminal output, or log.
        steps = scenario.get("steps", [])
        if isinstance(steps, list) and not steps:
            return False
        self._scenario = copy.deepcopy(scenario)
        if paths is not None and str(self._scenario.get("id", "")).strip():
            from app.app_log_paths import scenario_log_directory
            self._preflight_logs_directory = scenario_log_directory(paths.logs_dir, str(self._scenario["id"]))
        else:
            # Compatibility for tests that supply only an isolated results_dir.
            self._preflight_logs_directory = Path(results_dir).parent / "logs" if results_dir is not None else None
        self._check_output_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._live_entries.clear()
        self._check_entries.clear()
        self._pending_balance.clear()
        self._collecting_balance = False
        self._live_session_id = ""
        self._execution_active = False
        self._view_mode = "check"
        self._details_run_id = ""
        self._reset_display()
        self._append_check_log(
            "Szenarioprüfung",
            "INFO",
            f"Start: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}",
        )

        self._thread = QThread(self)
        self._worker = ScenarioCheckWorker(
            self._scenario, results_dir=results_dir, paths=paths,
            output_stamp=self._check_output_stamp,
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.check_started.connect(self._on_check_started)
        self._worker.check_finished.connect(self._on_check_finished)
        self._worker.detail.connect(self._on_detail)
        self._worker.finished.connect(self._on_finished)
        self._worker.finished.connect(self._thread.quit)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._cleanup_thread)
        self._thread.start()
        return True

    def append_log(self, name: str, status: str, message: str) -> None:
        entry = (str(name), str(status), str(message))
        self._live_entries.append(entry)
        if self._view_mode in {"live", "current", "check"}:
            self._append_visible_log(*entry)

    def _append_check_log(self, name: str, status: str, message: str) -> None:
        entry = (str(name), str(status), str(message))
        self._check_entries.append(entry)
        if self._view_mode == "check":
            self._append_visible_log(*entry)

    def clear_display(self) -> None:
        self._view_mode = "current"
        self._details_run_id = ""
        self._execution_active = False
        self._reset_display()

    def _reset_display(self) -> None:
        self._history_entries.clear()
        self.log.clear()
        self.log.set_live_limit(_LIVE_LIMIT)
        self._update_footer()

    def _update_footer(self) -> None:
        paused = self._view_mode == "paused"
        show_pages = (
            self._view_mode in {"details", "paused"}
            and bool(self._history_entries)
            and self.history_page.maximum() > 1
        )
        show_auto_refresh = paused or (
            self._execution_active and self._view_mode in {"live", "current"}
        )
        with QSignalBlocker(self.auto_refresh):
            self.auto_refresh.setChecked(show_auto_refresh and not paused)
        self.history_pager.setVisible(show_pages)
        self.auto_refresh.setVisible(show_auto_refresh)
        self.history_footer.setVisible(show_pages or show_auto_refresh)

    @Slot(bool)
    def _auto_refresh_changed(self, checked: bool) -> None:
        if checked and self._view_mode == "paused":
            self.show_live_session()
        elif not checked and self._execution_active and self._view_mode in {"live", "current"}:
            self._show_live_snapshot()

    def _show_live_snapshot(self) -> None:
        self._view_mode = "paused"
        self._details_run_id = self._live_session_id
        self._show_paged_entries(list(self._live_entries))

    def _append_visible_log(self, name: str, status: str, message: str) -> None:
        self.log.append_entry(str(name), str(status), str(message))

    def show_live_session(self) -> None:
        self._view_mode = "live"
        self._details_run_id = ""
        self._reset_display()
        for entry in _live_tail(self._live_entries):
            self._append_visible_log(*entry)

    def append_execution_log(self, message: str) -> None:
        parsed = self._parse_execution_log(message)
        if parsed is None:
            return
        # The worker finishes before the main window appends its final status.
        # Defer the terminal-only balance so it really becomes the LAST section.
        is_balance_header = bool(re.fullmatch(
            r"(?:\d{2}:\d{2}:\d{2}\s+)?(?:\[(?:INFO|WARN|ERROR|OK|RUN)\]\s+)?DATENSATZBILANZ", str(message).strip()
        ))
        if is_balance_header:
            self._collecting_balance = True
        is_postrun_link = bool(re.fullmatch(
            r"(?:\d{2}:\d{2}:\d{2}\s+)?(?:\[(?:INFO|WARN|ERROR|OK|RUN)\]\s+)?(?:Fehlerdetails|Ausführungsprotokoll):.*",
            str(message).strip(),
        ))
        if self._collecting_balance and not is_postrun_link:
            self._pending_balance.append(("Bilanz", parsed[1], parsed[2]))
        else:
            self.append_log(*parsed)

    def append_step_status(self, index: int, total: int, name: str, status: str) -> None:
        status_map = {
            "running": ("RUN", "Wird ausgeführt"),
            "success": ("OK", "Abgeschlossen"),
            "warning": ("WARN", "Mit Warnungen abgeschlossen"),
            "error": ("ERROR", "Wegen eines Fehlers gestoppt"),
            "cancelled": ("WARN", "Gestoppt"),
        }
        terminal_status, message = status_map.get(str(status), ("INFO", str(status)))
        self.append_log(f"{index + 1:02d}. {name}", terminal_status, f"Aufgabe {index + 1}/{total} | {message}")

    def append_execution_start(self, scenario_name: str, run_id: str, started_at: str) -> None:
        if self._live_session_id and self._live_session_id != run_id:
            self._live_entries.clear()
        if self._view_mode == "check":
            self._live_entries = list(self._check_entries)
        self._execution_active = True
        self._pending_balance.clear()
        self._collecting_balance = False
        self._live_session_id = str(run_id or "")
        display_time = self._display_datetime(started_at)
        self._live_entries.append((
            "Ausführung", "RUN", f"Start: {display_time} | Szenario: {scenario_name} | Ausführungs-ID: {run_id}",
        ))
        self._show_live_snapshot()

    def append_execution_result(self, result: dict[str, Any]) -> None:
        status = str(result.get("status", ""))
        terminal_status = {
            "success": "OK",
            "warning": "WARN",
            "cancelled": "WARN",
            "error": "ERROR",
        }.get(status, "INFO")
        label = {
            "success": "Ausführung erfolgreich abgeschlossen",
            "warning": "Ausführung mit Warnungen abgeschlossen",
            "cancelled": "Ausführung gestoppt",
            "error": "Ausführung wegen eines Fehlers gestoppt",
        }.get(status, "Ausführung abgeschlossen")
        finished = self._display_datetime(result.get("finished_at"))
        duration = self._display_duration(result.get("duration_seconds"))
        self.append_log("Ausführung", terminal_status, f"{label} | Ende: {finished} | Dauer: {duration}")
        for entry in self._pending_balance:
            self.append_log(*entry)
        self._pending_balance.clear()
        self._collecting_balance = False
        self._execution_active = False
        self._update_footer()

    def show_run_details(
        self,
        run: dict[str, Any],
        status_labels: dict[str, str],
        *,
        current_scenario: bool = False,
    ) -> None:
        run_id = str(run.get("id", "") or "")
        running = run.get("status") == "running"
        if current_scenario and run_id and self._view_mode == "paused" and run_id == self._details_run_id:
            return
        if running and not current_scenario and any(step.get("ocr_file_summaries") for step in run.get("steps", [])):
            self._details_run_id = run_id
            self._view_mode = "paused"
            self._show_paged_entries(self._run_detail_entries(run, status_labels, include_details=True))
            return
        if running and run_id and self._execution_active and (
            (self._view_mode == "live" and run_id == self._live_session_id)
            or (self._view_mode in {"current", "paused"} and run_id == self._details_run_id)
        ):
            if not current_scenario:
                self._show_live_snapshot()
            return

        entries = self._run_detail_entries(run, status_labels, include_details=not current_scenario and not running)
        if running:
            # Keep the balance deferred until completion, even when a running
            # scenario is reopened using the MainWindow's current log snapshot.
            self._pending_balance = [entry for entry in entries if entry[0] == "Bilanz"]
            self._collecting_balance = bool(self._pending_balance)
            entries = [entry for entry in entries if entry[0] != "Bilanz"]
            self._live_session_id = run_id
            self._live_entries = entries
            self._execution_active = True
            self._show_live_snapshot()
            return
        if current_scenario:
            self._execution_active = False
        self._view_mode = "current" if current_scenario else "details"
        self._details_run_id = run_id
        if current_scenario:
            self._reset_display()
            for entry in _live_tail(entries):
                self._append_visible_log(*entry)
            return

        self._show_paged_entries(entries)

    def _show_paged_entries(self, entries: list[tuple[str, str, str]]) -> None:
        self._reset_display()
        self.log.set_live_limit(None)
        self._history_entries = entries
        pages = max(1, (len(entries) + _HISTORY_PAGE_SIZE - 1) // _HISTORY_PAGE_SIZE)
        with QSignalBlocker(self.history_page):
            self.history_page.setRange(1, pages)
            self.history_page.setSuffix(f" / {pages}")
            self.history_page.setValue(pages)
        self._update_footer()
        self._render_history_page(pages)

    @Slot(int)
    def _render_history_page(self, page: int) -> None:
        if self._view_mode not in {"details", "paused"} or not self.history_page.minimum() <= page <= self.history_page.maximum():
            return
        self.history_previous.setEnabled(page > self.history_page.minimum())
        self.history_next.setEnabled(page < self.history_page.maximum())
        self.log.clear()
        start = (page - 1) * _HISTORY_PAGE_SIZE
        for entry in self._history_entries[start:start + _HISTORY_PAGE_SIZE]:
            self._append_visible_log(*entry)

    def _run_detail_entries(
        self, run: dict[str, Any], status_labels: dict[str, str], *, include_details: bool
    ) -> list[tuple[str, str, str]]:
        entries: list[tuple[str, str, str]] = []

        def add(name: str, status: str, message: str) -> None:
            entries.append((name, status, message))

        def add_log(line: str, *, balance: bool = False) -> None:
            parsed = self._parse_execution_log(line)
            if parsed is not None:
                name, level, message = parsed
                add("Bilanz" if balance else name, level, message)

        status = str(run.get("status", ""))
        terminal_status = {
            "success": "OK",
            "warning": "WARN",
            "cancelled": "WARN",
            "error": "ERROR",
            "running": "RUN",
        }.get(status, "INFO")
        add("Ausführungsdetails", "INFO", f"Szenario: {run.get('scenario_name', '')}")
        add("Ausführungsdetails", "INFO", f"Ausführungs-ID: {run.get('id', '')}")
        if run.get("scenario_revision") not in (None, ""):
            add("Ausführungsdetails", "INFO", f"Szenario-Revision: {run.get('scenario_revision')}")
        if str(run.get("reportflow_version", "") or "").strip():
            add("Ausführungsdetails", "INFO", f"ReportFlow-Version: {run.get('reportflow_version')}")
        add("Ausführungsdetails", "INFO", f"Start: {self._display_datetime(run.get('started_at'))}")
        add("Ausführungsdetails", "INFO", f"Ende: {self._display_datetime(run.get('finished_at'))}")
        add("Ausführungsdetails", "INFO", f"Dauer: {self._display_duration(run.get('duration_seconds'))}")
        add(
            "Ausführungsdetails",
            terminal_status,
            f"Status: {status_labels.get(status, status)}",
        )
        live_status = str(run.get("_live_status_text", "")).strip()
        if live_status:
            add("Ausführungsdetails", "RUN", live_status)

        for index, step in enumerate(run.get("steps", []), start=1):
            step_status = str(step.get("status", ""))
            step_terminal_status = {
                "success": "OK",
                "warning": "WARN",
                "error": "ERROR",
                "cancelled": "WARN",
                "running": "RUN",
            }.get(step_status, "INFO")
            rows = step.get("rows")
            rows_text = "-" if rows in (None, "") else str(rows)
            message = str(step.get("message", "") or "").strip()
            description = f"{status_labels.get(step_status, step_status)} | Zeilen: {rows_text}"
            if message:
                description += f" | {message}"
            receipts = step.get("ocr_file_summaries") or []
            progress = step.get("ocr_progress")
            if include_details and not receipts:
                summary = ocr_progress_summary(progress)
                if summary:
                    description += f" | {summary}"
            add(f"{index:02d}. {step.get('name', '')}", step_terminal_status, description)
            if include_details:
                total = (progress or {}).get("documents_total")
                for file_index, receipt in enumerate(receipts, 1):
                    add("OCR-Datei", "WARN" if receipt.get("warning") else "INFO",
                        ocr_file_summary(receipt, file_index, total or receipt.get("documents_total")))
            for warning in (step.get("warnings", []) or []) if not receipts else ():
                add(f"{index:02d}. {step.get('name', '')}", "WARN", str(warning))

        error = run.get("error") or {}
        if isinstance(error, dict) and str(error.get("message", "")).strip():
            add("Fehler", "ERROR", str(error.get("message", "")))

        all_lines = [str(line) for line in (run.get("log", []) or [])]
        balance_start = next((index for index, line in enumerate(all_lines)
                              if re.fullmatch(r"(?:\d{2}:\d{2}:\d{2}\s+)?(?:\[(?:INFO|WARN|ERROR|OK|RUN)\]\s+)?DATENSATZBILANZ",
                                              line.strip())), len(all_lines))
        for line in all_lines[:balance_start]:
            add_log(line)

        execution_log = str(run.get("execution_log", "") or "").strip()
        error_log = str(run.get("error_log", "") or "").strip()
        if execution_log:
            add("Protokolldatei", "INFO", execution_log)
        if error_log:
            add("Fehlerprotokoll", "ERROR", error_log)
        for line in all_lines[balance_start:]:
            add_log(line, balance=True)

        # The regular terminal stays compact. The history information button
        # additionally shows the task-wise breakdown saved with the run; no
        # workbook needs to be opened or reprocessed to display these lines.
        if include_details:
            for line in (run.get('datensatzbilanz') or {}).get('details', []):
                add_log(str(line), balance=True)
        return entries

    @staticmethod
    def _parse_execution_log(message: str) -> tuple[str, str, str] | None:
        text = str(message or "").rstrip()
        if not text.strip():
            return None
        # RunLoggingMixin prefixes a timestamp and exactly two separators.
        # Preserve the remaining indentation so all numbers in the balance
        # end on the same character position, including nested detail rows.
        match = re.match(r"^(\d{2}:\d{2}:\d{2})  (.*)$", text, re.S)
        clock = ""
        if match:
            clock, text = match.groups()
        else:
            # Accept older log entries that used a different spacing.
            fallback = re.match(r"^(\d{2}:\d{2}:\d{2})\s+(.*)$", text, re.S)
            if fallback:
                clock, text = fallback.groups()
        # New logs carry an explicit level through the existing string callback.
        # Older logs use known message prefixes, never arbitrary names or paths.
        explicit = re.match(r"^\[(INFO|WARN|ERROR|OK|RUN)\] (.*)$", text, re.S)
        if explicit:
            status, text = explicit.groups()
        else:
            lowered = text.strip().casefold()
            if re.match(r"^(?:warnung:|szenario mit warnungen|(?:gesamt)?bilanz: unvollstaendig)", lowered):
                status = "WARN"
            elif re.match(r"^(?:szenario wurde gestoppt\. fehler:|fehlerdetails:|fehlerprotokoll:|(?:gesamt)?bilanz: fehler)", lowered):
                status = "ERROR"
            else:
                status = "INFO"
        area = "Ausführung"
        step_match = re.match(r"^\[(\d+)/(\d+)\]\s*(.*)$", text, re.S)
        if step_match:
            current, total, remainder = step_match.groups()
            area = f"Aufgabe {current}/{total}"
            text = remainder
        if clock:
            text = f"{clock} | {text}"
        return area, status, text

    @Slot(int, int, str)
    def _on_check_started(self, index: int, total: int, name: str) -> None:
        del index, total
        self._append_check_log(name, "RUN", "Prüfschritt")

    @Slot(int, int, str, str, str)
    def _on_check_finished(self, index: int, total: int, name: str, status: str, message: str) -> None:
        del index, total
        self._append_check_log(name, status, message)

    @Slot(str, str, str)
    def _on_detail(self, name: str, status: str, message: str) -> None:
        self._append_check_log(name, status, message)

    @Slot(int, int, int)
    def _on_finished(self, errors: int, warnings: int, info: int) -> None:
        summary = ScenarioCheckSummary(errors, warnings, info, self._check_output_stamp)
        task_count = len(self._scenario.get("steps", []) or [])
        details = f"{task_count} Aufgaben | {errors} Fehler | {warnings} Warnungen"
        if errors:
            status = "ERROR"
            prefix = "Szenario FEHLER"
        elif warnings:
            status = "WARN"
            prefix = "Szenario WARNUNG"
        else:
            status = "OK"
            prefix = "Szenario OK"
        self._append_check_log(APP_NAME, status, f"{prefix}: {details}")
        self._append_check_log(
            "Szenarioprüfung",
            "INFO",
            f"Ende: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}",
        )
        if errors and self._preflight_logs_directory is not None:
            logfile = write_failure_log(
                self._preflight_logs_directory, "Szenariopruefung",
                [f"ReportFlow Szenarioprüfung: {self._scenario.get('name', '')}",
                 *(f"{name}\t{status}\t{message}" for name, status, message in self._check_entries)],
            )
            if logfile is not None:
                self._append_check_log("Szenarioprüfung", "INFO", f"Fehlerprotokoll: {logfile}")
        self.check_completed.emit(copy.deepcopy(self._scenario), summary)

    @Slot()
    def _cleanup_thread(self) -> None:
        if self._thread is not None:
            self._thread.deleteLater()
        self._thread = None
        self._worker = None

    @staticmethod
    def _display_datetime(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return "-"
        try:
            return datetime.fromisoformat(text).strftime("%d.%m.%Y %H:%M:%S")
        except ValueError:
            return text

    @staticmethod
    def _display_duration(value: Any) -> str:
        try:
            seconds = max(0, int(round(float(value))))
        except (TypeError, ValueError):
            return "-"
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"

    @staticmethod
    def _html(value: str) -> str:
        return (
            value.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
