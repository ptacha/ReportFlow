"""Real QTextEdit geometry for responsive terminal rows and balance columns."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QFontMetricsF, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QStyleFactory, QVBoxLayout

from app.core.record_balance import RecordBalanceMixin
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui.terminal_tab import ScenarioTerminal

LONG_PATH = "C:\\Daten\\Archiv\\" + "SehrLangesVerzeichnisOhneLeerzeichen_" * 28 + "Enddatei.xlsx"
RAW_ERROR = 'Zugriff verweigert: <XML> & "Anführungszeichen".\n' + LONG_PATH + '\nENDE_Ω_7313'
NORMAL = "NORMAL_MESSAGE_7313"
BALANCE = "BALANCE_MESSAGE_7313"
DETAIL = "ONLY_HISTORY_DETAILS_7313"
NUMBERS = ("1.234.567", "89.012")


def settle(app):
    app.processEvents()
    QTest.qWait(45)
    app.processEvents()


@pytest.fixture(scope="module")
def application():
    app = QApplication.instance() or QApplication(["terminal-viewport-layout"])
    font_id = -1
    # Qt's Windows offscreen backend may start without its native font database.
    # Use the real terminal font so geometry checks measure visible glyphs.
    if not QFontInfo(QFont("Consolas", 10)).family():
        font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/consola.ttf"
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
    if not QFontInfo(QFont("Consolas", 10)).family():
        pytest.skip("No font engine for the terminal's native Consolas metrics")
    yield app
    if font_id >= 0:
        QFontDatabase.removeApplicationFont(font_id)


@pytest.fixture
def terminal(application):
    app = application
    original_style = app.style().objectName()
    dialog = QDialog()
    dialog.resize(1280, 700)
    layout = QVBoxLayout(dialog)
    widget = ScenarioTerminal()
    layout.addWidget(widget)
    try:
        with capture_qt_callback_exceptions() as errors:
            dialog.show()
            settle(app)
            yield app, dialog, widget
        assert not errors
    finally:
        dialog.close()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        app.setStyle(original_style)


def find(edit, text, after=0):
    cursor = edit.document().find(text, after)
    assert not cursor.isNull(), {"missing": text, "plain": edit.toPlainText()}
    return cursor


def origin(edit, cursor):
    cursor = QTextCursor(cursor)
    cursor.setPosition(cursor.selectionStart())
    return edit.cursorRect(cursor)


def end_x(edit, text):
    cursor = find(edit, text)
    cursor.setPosition(cursor.selectionEnd())
    return edit.cursorRect(cursor).x()


def metric_end_x(edit, label):
    cursor = find(edit, label + ":")
    table = cursor.currentTable()
    label_cell = table.cellAt(cursor)
    number_cell = table.cellAt(label_cell.row(), label_cell.column() + 1)
    return edit.cursorRect(number_cell.lastCursorPosition()).x()


def assert_visual_fit(widget, *, require_wrap=False):
    edit = widget.log
    context = {"font": edit.font().toString(), "viewport": (edit.viewport().width(), edit.viewport().height())}
    assert edit.horizontalScrollBar().maximum() == 0, context
    assert widget.horizontal_scrollbar.maximum() == 0, context
    edit.document().documentLayout().documentSize()
    block = edit.document().begin()
    lines = wraps = 0
    while block.isValid():
        if not block.text():
            block = block.next()
            continue
        # Resolve the block through the view before borrowing its QTextLayout.
        cursor = QTextCursor(edit.document())
        cursor.setPosition(block.position())
        block_cursor_x = edit.cursorRect(cursor).x()
        layout = block.layout()
        if layout is not None and layout.lineCount():
            wraps += layout.lineCount() > 1
            first_x = layout.lineAt(0).cursorToX(0)
            if isinstance(first_x, tuple):
                first_x = first_x[0]
            offset = block_cursor_x - first_x
            for index in range(layout.lineCount()):
                line = layout.lineAt(index)
                if not line.isValid() or not line.textLength():
                    continue
                bounds = line.naturalTextRect()
                left, right = offset + bounds.left(), offset + bounds.right()
                assert left >= -2 and right <= edit.viewport().width() + 2, {
                    **context, "block": block.text(), "line": index, "bounds": (left, right),
                }
                lines += 1
        block = block.next()
    assert lines
    if require_wrap:
        assert wraps, context


def assert_error_preserved(widget):
    plain = widget.log.toPlainText()
    for token in (LONG_PATH, "<XML>", "&", '"Anführungszeichen"', "ENDE_Ω_7313"):
        assert token in plain
    assert_visual_fit(widget, require_wrap=True)


def run_data(run_id):
    return dict(id=run_id, scenario_name="Layout & <Prüfung>", status="error",
                started_at="2026-10-21T12:34:49+02:00", finished_at="2026-10-21T12:34:59+02:00",
                duration_seconds=10, steps=[], error={"message": RAW_ERROR},
                log=[f"12:34:50  [INFO] [1/2] {NORMAL}", f"12:34:52  [ERROR] {RAW_ERROR}",
                     "12:34:53  [INFO] DATENSATZBILANZ", f"12:34:54  [INFO] {BALANCE}",
                     "12:34:57  [WARN] Gesamtbilanz: UNVOLLSTAENDIG"],
                datensatzbilanz={"status": "UNVOLLSTAENDIG", "details": [f"{DETAIL}: {LONG_PATH}"]})


@pytest.mark.parametrize("style_name,font_points", [("Windowsvista", 9), ("Windows", 10), ("Fusion", 12)])
def test_full_error_wraps_at_three_widths_and_platform_fonts(terminal, style_name, font_points):
    app, dialog, widget = terminal
    styles = {name.casefold(): name for name in QStyleFactory.keys()}
    if style_name.casefold() not in styles:
        pytest.skip(f"Qt style {style_name} unavailable")
    app.setStyle(styles[style_name.casefold()])
    widget.log.setFont(QFont("Consolas", font_points))
    widget.append_log("01. Lange Fehlerquelle", "ERROR", RAW_ERROR)
    for width in (960, 1280, 1600, 960):
        dialog.resize(width, 700)
        settle(app)
        assert_error_preserved(widget)


def test_shared_columns_and_real_numeric_cells_across_hundred_row_boundary(terminal):
    app, dialog, widget = terminal
    widget.append_log("Normalquelle", "INFO", f"12:34:50 | {NORMAL}")
    for index in range(98):
        widget.append_log("Ausführung", "INFO", f"Füllzeile {index}")
    widget.append_log("Bilanz", "INFO", RecordBalanceMixin._balance_metric("Ursprungsdatensätze", 1234567))
    widget.append_log("Bilanz", "INFO", RecordBalanceMixin._balance_metric("Im Endergebnis berücksichtigt", 89012))
    widget.append_log("Bilanz", "INFO", f"12:34:51 | {BALANCE}")
    for points, width in ((10, 960), (12, 1280), (9, 1600), (10, 960)):
        widget.log.setFont(QFont("Consolas", points))
        dialog.resize(width, 700)
        settle(app)
        edit = widget.log
        normal_name = find(edit, "Normalquelle")
        normal_status = find(edit, "INFO", normal_name.selectionEnd())
        balance_message = find(edit, BALANCE)
        balance_table = balance_message.currentTable()
        balance_row = balance_table.cellAt(balance_message).row()
        balance_name = balance_table.cellAt(balance_row, 0).firstCursorPosition()
        balance_status = balance_table.cellAt(balance_row, 1).firstCursorPosition()
        pairs = [(normal_name, balance_name), (normal_status, balance_status),
                 (find(edit, "12:34:50"), find(edit, "12:34:51")),
                 (find(edit, NORMAL), find(edit, BALANCE))]
        normal_tops, balance_tops = [], []
        for normal_cursor, balance_cursor in pairs:
            a, b = origin(edit, normal_cursor), origin(edit, balance_cursor)
            assert abs(a.x() - b.x()) <= 2, (a.getRect(), b.getRect())
            normal_tops.append(a.top())
            balance_tops.append(b.top())
        assert max(normal_tops) - min(normal_tops) <= 2
        assert max(balance_tops) - min(balance_tops) <= 2
        assert abs(end_x(edit, NUMBERS[0]) - end_x(edit, NUMBERS[1])) <= 2
        for number in NUMBERS:
            cursor = find(edit, number)
            assert cursor.currentTable().cellAt(cursor).columnSpan() == 1
        assert_visual_fit(widget)


@pytest.mark.parametrize("font_points", [9, 10, 12])
def test_balance_numbers_stay_near_labels_in_one_column_on_wide_terminal(terminal, font_points):
    app, dialog, widget = terminal
    widget.log.setFont(QFont("Consolas", font_points))
    dialog.resize(1920, 700)
    metrics = [
        ("Ursprungsdatensätze", 2400),
        ("Eingabedatensätze", 2400),
        ("Nach Regeln ausgeschlossene Datensätze", 1234567),
        ("Exportierte Datensätze", 2397),
        ("Ungeklärte Datensätze", 0),
    ]
    for label, value in metrics:
        widget.append_log("Bilanz", "INFO", RecordBalanceMixin._balance_metric(label, value))
    settle(app)
    edit = widget.log
    font_metrics = QFontMetricsF(edit.font())
    label_cursor = find(edit, "Nach Regeln ausgeschlossene Datensätze:")
    label_cursor.setPosition(label_cursor.selectionEnd())
    label_end = edit.cursorRect(label_cursor).x()
    largest = find(edit, "1.234.567")
    number_start = origin(edit, largest).x()
    assert 0 < number_start - label_end <= font_metrics.horizontalAdvance("      ") + 8, {
        "label_end": label_end, "number_start": number_start, "font": edit.font().toString(),
    }
    right_edges = [metric_end_x(edit, label) for label, _value in metrics]
    assert max(right_edges) - min(right_edges) <= 2
    # A wide terminal should leave unused space after the compact balance,
    # rather than stretching the labels until the numbers hit its right edge.
    assert max(right_edges) < edit.viewport().width() * 0.75
    assert_visual_fit(widget)


def test_only_balance_metrics_use_compact_cells_and_other_messages_keep_full_width(terminal):
    app, dialog, widget = terminal
    widget.log.setFont(QFont("Consolas", 10))
    dialog.resize(1920, 700)
    ordinary = "Ausführungsnachricht mit vollem Platz: " + "langer Nachrichtentext " * 75
    lookalike = RecordBalanceMixin._balance_metric("Kopierte Datensätze", 7654321)
    explanation = "Ursprung: ursprüngliche Zeilen; Eingabe: Zeilen der aktuellen Stufe"
    widget.append_log("Ausführung", "INFO", ordinary)
    widget.append_log("Ausführung", "INFO", lookalike)
    widget.append_log("Bilanz", "INFO", explanation)
    settle(app)
    edit = widget.log
    before = find(edit, ordinary)
    before_width = before.block().layout().lineAt(0).width()
    before_x = origin(edit, before).x()
    before_lines = before.block().layout().lineCount()
    widget.append_log("Bilanz", "INFO", RecordBalanceMixin._balance_metric(
        "Nach Regeln ausgeschlossene Datensätze", 1234567,
    ))
    settle(app)
    after = find(edit, ordinary)
    assert abs(after.block().layout().lineAt(0).width() - before_width) <= 2
    assert abs(origin(edit, after).x() - before_x) <= 2
    assert after.block().layout().lineCount() == before_lines
    assert before_width > edit.viewport().width() * 0.5
    for text in (ordinary, lookalike, explanation):
        cursor = find(edit, text)
        table = cursor.currentTable()
        cell = table.cellAt(cursor)
        assert cell.column() == 3
        assert cell.columnSpan() == table.columns() - 3
    metric = find(edit, "1.234.567")
    assert metric.currentTable().cellAt(metric).columnSpan() == 1
    assert_visual_fit(widget, require_wrap=True)


def test_compact_balance_wraps_long_labels_and_restores_after_resize_and_font_change(terminal):
    app, dialog, widget = terminal
    label = "Nach Regeln ausgeschlossene Datensätze und zusätzliche Kontrollwerte"
    widget.append_log("Bilanz", "INFO", RecordBalanceMixin._balance_metric(label, 987654321))
    widget.append_log("Bilanz", "INFO", RecordBalanceMixin._balance_metric("Ungeklärte Datensätze", 0))
    edit = widget.log
    for points, width in ((10, 1920), (12, 960), (9, 640), (10, 1920)):
        edit.setFont(QFont("Consolas", points))
        dialog.resize(width, 700)
        settle(app)
        assert label + ":" in edit.toPlainText()
        assert "987.654.321" in edit.toPlainText()
        assert abs(metric_end_x(edit, label) - metric_end_x(edit, "Ungeklärte Datensätze")) <= 2
        if width == 640:
            assert find(edit, label + ":").block().layout().lineCount() > 1
        if width == 1920:
            assert find(edit, label + ":").block().layout().lineCount() == 1
            assert end_x(edit, "987.654.321") < edit.viewport().width() * 0.85
        assert_visual_fit(widget)


def test_history_current_and_live_restore_keep_full_wrapped_error(terminal):
    app, dialog, widget = terminal
    dialog.resize(960, 700)
    live = run_data("live-layout")
    widget.append_execution_start(live["scenario_name"], live["id"], live["started_at"])
    widget.auto_refresh.setChecked(True)
    for line in live["log"]:
        widget.append_execution_log(line)
    widget.append_execution_result(live)
    settle(app)
    assert_error_preserved(widget)
    original = widget.log.toPlainText()
    history = run_data("history-layout")
    for current in (False, True):
        widget.show_run_details(copy.deepcopy(history), {"error": "Fehler"}, current_scenario=current)
        settle(app)
        assert (DETAIL in widget.log.toPlainText()) is (not current)
        assert_error_preserved(widget)
        assert "Gesamtbilanz: UNVOLLSTAENDIG" in widget.log.toPlainText()
    widget.show_live_session()
    settle(app)
    assert widget.log.toPlainText() == original
    assert_error_preserved(widget)
    widget.show_run_details(copy.deepcopy(live), {"error": "Fehler"})
    settle(app)
    assert DETAIL in widget.log.toPlainText()
    assert_error_preserved(widget)
    widget.show_live_session()
    settle(app)
    assert widget.log.toPlainText() == original


def test_pending_append_resize_and_font_change_resolve_current_viewport(terminal):
    app, dialog, widget = terminal
    dialog.resize(1600, 700)
    for index in range(15):
        widget.append_log(f"Quelle {index}", "ERROR", RAW_ERROR)
    dialog.resize(960, 700)
    widget.log.setFont(QFont("Consolas", 12))
    settle(app)
    assert widget.log.document().isLayoutEnabled()
    assert_error_preserved(widget)


def test_clear_discards_pending_batch_without_old_rows_reappearing(terminal):
    app, _dialog, widget = terminal
    for index in range(120):
        widget.append_log("OLD_PENDING_BATCH_7313", "INFO", str(index))
    widget.clear_display()
    widget.append_log("NEW_SESSION_7313", "INFO", RAW_ERROR)
    settle(app)
    assert "OLD_PENDING_BATCH_7313" not in widget.log.toPlainText()
    assert "NEW_SESSION_7313" in widget.log.toPlainText()
    assert widget.log.document().isLayoutEnabled()
    assert_error_preserved(widget)


def test_copy_preserves_all_user_characters_without_changing_display(terminal):
    app, _dialog, widget = terminal
    widget.append_log("Kopierquelle", "ERROR", RAW_ERROR)
    settle(app)
    original = widget.log.toPlainText()
    widget.log.selectAll()
    copied = widget.log.createMimeDataFromSelection().text()
    for token in ("Kopierquelle", "FEHLER", LONG_PATH, "<XML>", '"Anführungszeichen"', "ENDE_Ω_7313"):
        assert token in copied
    assert widget.log.toPlainText() == original
    assert_error_preserved(widget)


def test_single_incoming_rows_render_across_table_boundary(terminal):
    app, _dialog, widget = terminal
    for index in range(102):
        widget.append_log("Quelle", "INFO", f"Einzelne Nachricht {index:03d}")
        app.processEvents()
        app.processEvents()
        cursor = find(widget.log, f"Einzelne Nachricht {index:03d}")
        cursor.setPosition(cursor.selectionStart())
        assert widget.log.cursorRect(cursor).isValid()
    assert "Einzelne Nachricht 000" in widget.log.toPlainText()
    assert "Einzelne Nachricht 101" in widget.log.toPlainText()
    assert_visual_fit(widget)
