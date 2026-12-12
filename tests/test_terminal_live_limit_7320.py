"""The terminal bounds live rendering while preserving the complete run history."""
from __future__ import annotations

import os
import re
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QTextTable
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QCheckBox, QToolButton

from app.paths import AppPaths
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.storage import ScenarioRepository
from app.ui.main_window import MainWindow, TABLE_ACTION_ICON_PROPERTY
from app.ui.terminal_tab import ScenarioTerminal


STATUS_LABELS = {"running": "Wird ausgeführt", "success": "Erfolgreich", "error": "Fehler"}
START = "2026-11-10T09:00:00+01:00"
FINISH = "2026-11-10T09:30:00+01:00"
BALANCE_SUMMARY = [
    "09:29:56  [INFO] DATENSATZBILANZ",
    "09:29:57  [INFO] Ursprungsdatensätze:  6.000",
    "09:29:58  [INFO] Gesamtbilanz: OK",
]
BALANCE_DETAILS = ["DATENSATZBILANZ - DETAILS", "Schlüssel: SYNTHETIC_BALANCE_KEY"]
WARN_CONTINUATION = "WARN_CONTINUATION_7320"
TRACE = re.compile(r"TRACE_(\d{5})_END")


@pytest.fixture(scope="module")
def application():
    app = QApplication.instance() or QApplication(["terminal-live-limit"])
    font_id = -1
    if not QFontInfo(QFont("Consolas", 10)).family():
        # Windows' offscreen plugin may have no native fonts until one is loaded.
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/consola.ttf"
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
    yield app
    if font_id >= 0:
        QFontDatabase.removeApplicationFont(font_id)


@pytest.fixture
def terminal(application):
    app = application
    widget = ScenarioTerminal()
    widget.resize(1000, 360)
    try:
        with capture_qt_callback_exceptions() as errors:
            widget.show()
            settle(app)
            yield app, widget
        assert not errors
    finally:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def settle(app):
    app.processEvents()
    QTest.qWait(100)
    app.processEvents()


def test_cancelled_ocr_receipt_is_visible_only_in_manual_history_details(terminal):
    app, widget = terminal
    widget.append_execution_start("Prüfung", "cancelled-ocr", START)
    widget.show_live_session()
    run = {
        "id": "cancelled-ocr", "scenario_name": "Prüfung", "status": "cancelled",
        "started_at": START, "finished_at": FINISH, "steps": [
            {"name": "Textsuche", "status": "cancelled", "ocr_progress": {
                "documents_completed": 24, "documents_total": 187, "last_document": "Beleg-024.pdf",
            }, "ocr_file_summaries": [
                {"name": "Beleg-001.pdf", "pages": 3, "pdf_pages": 2, "ocr_pages": 1, "hits": 5,
                 "txt_pages": 3, "seconds": 1.4},
            ]},
            {"name": "Excel", "status": "skipped"},
        ],
    }
    statuses = {**STATUS_LABELS, "cancelled": "Gestoppt", "skipped": "Übersprungen"}

    widget.append_execution_result(run)
    settle(app)
    assert "Beleg-001.pdf" not in widget.log.toPlainText()

    widget.show_run_details(run, statuses)
    settle(app)
    details = widget.log.toPlainText()
    assert details.count("Beleg-001.pdf") == 1
    assert "1/187" in details and "TXT 3" in details
    assert "Übersprungen" in details


def test_running_ocr_file_summary_is_a_manual_snapshot(terminal):
    app, widget = terminal
    run = {"id": "active-ocr", "status": "running", "steps": [
        {"name": "Textsuche", "status": "running", "ocr_file_summaries": [
            {"name": "Aktuell.pdf", "pages": 2, "pdf_pages": 2, "documents_total": 6},
        ]},
    ]}
    widget.append_execution_start("Prüfung", "active-ocr", START)
    widget.show_live_session()
    widget.show_run_details(run, STATUS_LABELS)
    settle(app)
    details = widget.log.toPlainText()
    assert details.count("Aktuell.pdf") == 1 and "1/6" in details
    widget.append_execution_log("09:16:00  [INFO] Neuer Eintrag")
    settle(app)
    assert widget.log.toPlainText() == details
    widget.show_live_session()
    settle(app)
    assert "Neuer Eintrag" in widget.log.toPlainText()
    assert "Aktuell.pdf" not in widget.log.toPlainText()


def trace(index, level="INFO"):
    return f"09:12:34  [{level}] [1/2] TRACE_{index:05d}_END"


def trace_indices(widget):
    return [int(number) for number in TRACE.findall(widget.log.toPlainText())]


def expected_live_indices(indices, critical, *, ordinary_limit=150):
    priority = [index for index in indices if index in critical]
    ordinary = [index for index in indices if index not in critical]
    return priority + ordinary[-ordinary_limit:]


def assert_trace_indices(widget, expected):
    actual = trace_indices(widget)
    assert len(actual) == len(expected), (len(actual), len(expected), actual[:4], actual[-4:])
    assert actual == expected


def visible_history_state(widget):
    page = widget.history_page
    scroll = widget.vertical_scrollbar
    return widget.log.toPlainText(), page.value(), page.maximum(), scroll.value(), scroll.maximum()


def assert_centered_history_footer(widget):
    footer, previous, page, following = (widget.history_footer, widget.history_previous,
                                         widget.history_page, widget.history_next)
    assert footer.isVisible() and all(control.isVisible() for control in (previous, page, following))
    assert previous.text() == "‹" and following.text() == "›"
    assert page.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.NoButtons
    assert not page.lineEdit().isReadOnly()
    vertical = widget.vertical_scrollbar.geometry()
    assert footer.width() == widget.log.width()
    assert footer.geometry().right() + 1 == vertical.left()
    assert vertical.top() == widget.log.geometry().top()
    assert vertical.bottom() == footer.geometry().bottom()
    assert widget.log.geometry().bottom() < footer.geometry().top()
    assert footer.geometry().bottom() < widget.horizontal_scrollbar.geometry().top()
    previous_left = previous.mapTo(footer, QPoint()).x()
    page_left = page.mapTo(footer, QPoint()).x()
    next_left = following.mapTo(footer, QPoint()).x()
    assert previous_left + previous.width() <= page_left
    assert page_left + page.width() <= next_left
    assert abs(previous_left + next_left + following.width() - footer.width()) <= 2
    if widget.auto_refresh.isVisible():
        checkbox_right = widget.auto_refresh.mapTo(footer, QPoint(widget.auto_refresh.width(), 0)).x()
        assert checkbox_right <= footer.width()
    background = footer.grab().toImage().pixelColor(3, footer.height() // 2)
    assert background.isValid() and max(background.red(), background.green(), background.blue()) <= 16


def run_record(lines, *, run_id="terminal-150", status="success", with_balance=False):
    return {
        "id": run_id,
        "scenario_name": "Synthetisches Terminalprotokoll",
        "started_at": START,
        "finished_at": FINISH if status != "running" else "",
        "duration_seconds": 1800 if status != "running" else 0,
        "status": status,
        "steps": [],
        "log": list(lines),
        "datensatzbilanz": {"details": list(BALANCE_DETAILS)} if with_balance else {},
    }


def test_6000_rows_pause_resume_and_remain_complete_in_history(terminal):
    app, widget = terminal
    critical = {3: "WARN", 1750: "ERROR", 3001: "WARN", 5998: "ERROR"}
    lines = [trace(index, critical.get(index, "RUN" if index % 11 == 0 else "OK" if index % 7 == 0 else "INFO"))
             for index in range(6000)]
    lines[3] += "\n" + WARN_CONTINUATION
    running = run_record(lines, status="running")
    widget.append_execution_start(running["scenario_name"], running["id"], START)
    auto_refresh = widget.auto_refresh
    assert isinstance(auto_refresh, QCheckBox)
    assert auto_refresh.objectName() == "scenario_terminal_auto_refresh"
    assert auto_refresh.text() == "Automatische Aktualisierung"
    assert auto_refresh.isVisible() and not auto_refresh.isChecked()
    assert not widget.history_pager.isVisible()
    settle(app)
    at_start = visible_history_state(widget)
    assert "Ausführungs-ID: terminal-150" in at_start[0]
    widget.append_execution_log(lines[0])
    settle(app)
    assert visible_history_state(widget) == at_start

    auto_refresh.click()
    settle(app)
    assert auto_refresh.isChecked()
    assert_trace_indices(widget, [0])
    # Deliver the log in several event batches, as the worker does during a run.
    delivered = 1
    for stop in range(2000, 6001, 2000):
        for line in lines[delivered:stop]:
            widget.append_execution_log(line)
        delivered = stop
        settle(app)
        assert_trace_indices(widget, expected_live_indices(range(stop), critical))
    assert "Ausführungs-ID: terminal-150" not in widget.log.toPlainText()

    assert widget.log.toPlainText().count(WARN_CONTINUATION) == 1
    widget.show_run_details(running, STATUS_LABELS)
    settle(app)
    page = widget.history_page
    assert auto_refresh.isVisible() and not auto_refresh.isChecked()
    assert widget.history_pager.isVisible() and page.value() == page.maximum() == 41
    assert_centered_history_footer(widget)
    assert trace_indices(widget)[-1] == 5999

    page.setValue(1)
    settle(app)
    assert trace_indices(widget)[:4] == [0, 1, 2, 3]
    assert WARN_CONTINUATION in widget.log.toPlainText()

    scroll = widget.vertical_scrollbar
    assert scroll.maximum() > 0
    scroll.setValue(scroll.maximum() // 2)
    assert 0 < scroll.value() < scroll.maximum()
    frozen_page = visible_history_state(widget)
    # Enough arrivals for another page, including all three severity classes.
    critical.update({6001: "WARN", 6002: "ERROR"})
    new_lines = [trace(index, critical.get(index, "INFO")) for index in range(6000, 6153)]
    lines.extend(new_lines)
    for line in new_lines:
        widget.append_execution_log(line)
    settle(app)
    assert visible_history_state(widget) == frozen_page

    auto_refresh.click()
    settle(app)
    assert auto_refresh.isVisible() and auto_refresh.isChecked()
    assert not widget.history_pager.isVisible()
    assert_trace_indices(widget, expected_live_indices(range(len(lines)), critical))
    assert scroll.value() == scroll.maximum() == widget.log.verticalScrollBar().value()

    auto_refresh.click()
    settle(app)
    assert not auto_refresh.isChecked() and widget.history_pager.isVisible()
    assert page.value() == page.maximum() == 42 and trace_indices(widget)[-1] == len(lines) - 1
    frozen_at_finish = visible_history_state(widget)
    for line in BALANCE_SUMMARY:
        widget.append_execution_log(line)
    # A saved line can predate opening this terminal. History uses the saved log.
    completed_lines = lines + [trace(len(lines))] + BALANCE_SUMMARY
    completed = run_record(completed_lines, with_balance=True)
    widget.append_execution_result(completed)
    settle(app)
    assert auto_refresh.isVisible() and auto_refresh.isEnabled() and not auto_refresh.isChecked()
    assert visible_history_state(widget) == frozen_at_finish

    auto_refresh.click()
    settle(app)
    compact = widget.log.toPlainText()
    assert 0 <= compact.index("Ausführung erfolgreich abgeschlossen") < compact.index("DATENSATZBILANZ")
    assert compact.index("DATENSATZBILANZ") < compact.index("Gesamtbilanz: OK")
    assert "SYNTHETIC_BALANCE_KEY" not in compact
    compact_indices = trace_indices(widget)
    # Completion and the three ordinary balance entries share the 150 slots.
    assert_trace_indices(widget, expected_live_indices(range(len(lines)), critical, ordinary_limit=146))
    assert not widget.history_footer.isVisible()

    started = perf_counter()
    widget.show_run_details(completed, STATUS_LABELS)
    app.processEvents()
    print(f"Opening completed history with {len(completed_lines)} saved entries took {perf_counter() - started:.3f} s")
    settle(app)
    assert page.minimum() == 1 and page.value() == page.maximum() == 42
    assert_centered_history_footer(widget)
    widget.resize(720, 420)
    settle(app)
    assert_centered_history_footer(widget)
    assert trace_indices(widget)[-1] == len(lines)
    assert "SYNTHETIC_BALANCE_KEY" in widget.log.toPlainText()

    all_history_indices = []
    history_texts = []
    for number in range(1, page.maximum() + 1):
        page.setValue(number)
        settle(app)
        rows = sum(frame.rows() for frame in widget.log.document().rootFrame().childFrames()
                   if isinstance(frame, QTextTable))
        assert 1 <= rows <= 150
        if number < page.maximum():
            assert rows == 150
        all_history_indices.extend(trace_indices(widget))
        history_texts.append(widget.log.toPlainText())
    assert all_history_indices == list(range(len(lines) + 1))
    assert sum(text.count(WARN_CONTINUATION) for text in history_texts) == 1
    assert sum(text.count("DATENSATZBILANZ - DETAILS") for text in history_texts) == 1
    assert sum(text.count("SYNTHETIC_BALANCE_KEY") for text in history_texts) == 1
    assert completed["log"] == completed_lines

    widget.show_live_session()
    settle(app)
    assert not widget.history_footer.isVisible()
    assert_trace_indices(widget, compact_indices)
    assert "Gesamtbilanz: OK" in widget.log.toPlainText()
    assert "SYNTHETIC_BALANCE_KEY" not in widget.log.toPlainText()


def test_critical_entries_do_not_use_up_the_ordinary_limit(terminal):
    app, widget = terminal
    widget.append_execution_start("Warnungen und Fehler", "many-critical", START)
    widget.auto_refresh.click()
    critical = {index: "ERROR" if index % 17 == 0 else "WARN" for index in range(0, 550, 2)}
    for index in range(550):
        widget.append_execution_log(trace(index, critical.get(index, "INFO")))
    settle(app)
    assert len(critical) > 150
    assert_trace_indices(widget, expected_live_indices(range(550), critical))


def test_saved_run_default_terminal_uses_bounded_log_and_summary(terminal):
    app, widget = terminal
    critical = {1: "WARN", 77: "ERROR", 287: "WARN"}
    lines = [trace(index, critical.get(index, "INFO")) for index in range(430)]
    completed = run_record(lines + BALANCE_SUMMARY, with_balance=True)
    widget.show_run_details(completed, STATUS_LABELS, current_scenario=True)
    settle(app)
    assert_trace_indices(widget, expected_live_indices(range(430), critical, ordinary_limit=147))
    text = widget.log.toPlainText()
    assert "DATENSATZBILANZ" in text and "Gesamtbilanz: OK" in text
    assert "SYNTHETIC_BALANCE_KEY" not in text


def test_another_run_resets_auto_refresh_and_keeps_its_own_warnings(terminal):
    app, widget = terminal
    widget.append_execution_start("Erster Lauf", "first", START)
    widget.auto_refresh.click()
    widget.append_execution_log(trace(7000, "WARN"))
    second = run_record([trace(8000, "ERROR"), trace(8001)], run_id="second", status="running")
    widget.show_run_details(second, STATUS_LABELS, current_scenario=True)
    settle(app)
    assert widget.auto_refresh.isVisible() and not widget.auto_refresh.isChecked()
    assert_trace_indices(widget, [8000, 8001])
    frozen = visible_history_state(widget)
    late = trace(8002, "WARN")
    widget.append_execution_log(late)
    second["log"].append(late)
    widget.show_run_details(second, STATUS_LABELS, current_scenario=True)
    settle(app)
    assert visible_history_state(widget) == frozen
    assert not widget.auto_refresh.isChecked()
    widget.show_run_details(second, STATUS_LABELS)
    settle(app)
    assert_trace_indices(widget, [8000, 8001, 8002])
    assert not widget.auto_refresh.isChecked()

    widget.auto_refresh.click()
    widget.show_run_details(second, STATUS_LABELS, current_scenario=True)
    settle(app)
    assert widget.auto_refresh.isChecked()
    assert_trace_indices(widget, [8000, 8002, 8001])
    assert not widget.history_pager.isVisible()

    widget.append_execution_start("Dritter Lauf", "third", START)
    settle(app)
    assert widget.auto_refresh.isVisible() and not widget.auto_refresh.isChecked()
    assert not widget.history_pager.isVisible()
    assert not trace_indices(widget)
    assert "Ausführungs-ID: third" in widget.log.toPlainText()


def test_preflight_failure_log_stays_complete_after_selecting_an_active_run(terminal, tmp_path):
    app, widget = terminal
    # Deliver the same callbacks as the check worker, with a deterministic
    # scenario switch between its early messages and the failure callback.
    widget._scenario = {"id": "check-b", "name": "Prüfung B", "steps": [{"id": "synthetic-source"}]}
    widget._preflight_logs_directory = tmp_path / "check-b" / "logs"
    widget._view_mode = "check"
    completed = []
    widget.check_completed.connect(lambda scenario, summary: completed.append((scenario, summary)))
    preflight_count = 261
    widget._on_check_started(0, 1, "Prüfung B")
    for index in range(preflight_count):
        widget._on_detail("Prüfung B", "INFO", f"PREFLIGHT_B_{index:03d}")
    settle(app)
    assert "PREFLIGHT_B_260" in widget.log.toPlainText()
    assert "PREFLIGHT_B_000" not in widget.log.toPlainText()

    active = run_record([trace(8100, "WARN"), trace(8101)], run_id="active-a", status="running")
    widget.show_run_details(active, STATUS_LABELS, current_scenario=True)
    widget.auto_refresh.click()
    widget.append_execution_log(trace(8102))
    settle(app)
    assert_trace_indices(widget, [8100, 8101, 8102])
    active_text = widget.log.toPlainText()
    assert "PREFLIGHT_B_" not in active_text

    widget._on_detail("Prüfung B", "WARN", "PREFLIGHT_B_LATE")
    widget._on_check_finished(0, 1, "Prüfung B", "ERROR", "PREFLIGHT_B_FAILED")
    widget._on_finished(1, 1, preflight_count)
    settle(app)
    assert len(completed) == 1 and completed[0][0]["id"] == "check-b"
    assert not completed[0][1].runnable
    assert widget.log.toPlainText() == active_text
    logs = list(widget._preflight_logs_directory.glob("Szenariopruefung_*_error.log"))
    assert len(logs) == 1
    failure_text = logs[0].read_text(encoding="utf-8")
    assert re.findall(r"PREFLIGHT_B_(\d{3})", failure_text) == [f"{index:03d}" for index in range(preflight_count)]
    assert "PREFLIGHT_B_LATE" in failure_text and "PREFLIGHT_B_FAILED" in failure_text
    assert not TRACE.search(failure_text)


def test_main_window_info_pauses_active_run_and_opens_completed_pages(application, tmp_path):
    app = application
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Terminal Info")
    scenario_id = scenario["id"]
    lines = [trace(index, "WARN" if index == 3 else "INFO") for index in range(530)]
    running = run_record([], run_id="info-run", status="running")
    running["scenario_id"] = scenario_id
    repository.save_run(scenario_id, running)
    window = MainWindow(repository, paths)
    # Exercise the real history action and live-state merge without running tasks.
    window.workers[scenario_id] = SimpleNamespace(isFinished=lambda: False, isRunning=lambda: True)
    window.execution_states[scenario_id] = {"mode": "run", "run_id": running["id"], "snapshot": scenario,
                                           "started_at": START, "log": list(lines)}
    window.resize(1250, 850)

    def click_info():
        action_cell = window.history_table.cellWidget(0, 6)
        info = next(button for button in action_cell.findChildren(QToolButton)
                    if button.property(TABLE_ACTION_ICON_PROPERTY) == "info")
        assert info.isVisible() and info.isEnabled()
        QTest.mouseClick(info, Qt.MouseButton.LeftButton)
        settle(app)

    try:
        with capture_qt_callback_exceptions() as errors:
            window.show()
            window._select_scenario_by_id(scenario_id)
            window.tabs.setCurrentWidget(window.history_tab)
            settle(app)
            widget = window.terminal_tab
            assert widget.auto_refresh.isVisible() and not widget.auto_refresh.isChecked()
            assert widget.history_pager.isVisible() and trace_indices(widget)[-1] == 529
            widget.auto_refresh.click()
            settle(app)
            assert trace_indices(widget)[0] == 3
            assert widget.auto_refresh.isVisible() and widget.auto_refresh.isChecked()
            assert not widget.history_pager.isVisible()

            click_info()
            assert widget.history_pager.isVisible() and not widget.auto_refresh.isChecked()
            frozen = visible_history_state(widget)
            late = trace(530, "WARN")
            window._append_log(scenario_id, late)
            settle(app)
            assert visible_history_state(widget) == frozen
            assert window.execution_states[scenario_id]["log"][-1] == late
            click_info()
            assert not widget.auto_refresh.isChecked() and trace_indices(widget)[-1] == 530

            completed_lines = lines + [late]
            completed = run_record(completed_lines, run_id=running["id"])
            completed["scenario_id"] = scenario_id
            repository.save_run(scenario_id, completed)
            window.workers.clear()
            window.execution_states.clear()
            widget.append_execution_result(completed)
            window.refresh_history()
            click_info()
            page = widget.history_page
            assert page.isVisible() and page.value() == page.maximum() == 4
            assert trace_indices(widget)[-1] == 530
            assert page.prefix() == "Seite " and page.suffix() == " / 4"
            assert widget.history_previous.isEnabled() and not widget.history_next.isEnabled()
            QTest.mouseClick(widget.history_previous, Qt.MouseButton.LeftButton)
            settle(app)
            assert page.value() == 3 and widget.history_next.isEnabled()
            QTest.mouseClick(widget.history_next, Qt.MouseButton.LeftButton)
            settle(app)
            assert page.value() == 4 and not widget.history_next.isEnabled()
            page.setFocus()
            page.selectAll()
            QTest.keyClicks(page.lineEdit(), "1")
            assert page.value() == 4
            QTest.keyClick(page.lineEdit(), Qt.Key.Key_Return)
            settle(app)
            assert page.value() == 1 and trace_indices(widget)[0] == 0
            assert not widget.history_previous.isEnabled() and widget.history_next.isEnabled()
            assert repository.latest_run(scenario_id)["log"] == completed_lines
            widget.show_run_details(run_record([trace(9000)], run_id="short-history"), STATUS_LABELS)
            settle(app)
            assert not widget.history_footer.isVisible()
            assert_trace_indices(widget, [9000])
        assert not errors
    finally:
        window.workers.clear()
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
