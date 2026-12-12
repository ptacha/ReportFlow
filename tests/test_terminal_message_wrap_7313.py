"""History messages remain readable vertically after live table layout changes."""
from __future__ import annotations

import os
import sys
from math import ceil
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPalette, QTextLayout, QTextOption
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHeaderView, QStyle,
                               QStyleFactory, QStyleOptionViewItem, QTableWidget,
                               QTableWidgetItem)

from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.ui.history_message_wrap import install_history_message_wrap
from app.ui.main_window import MainWindow


MESSAGE_COLUMN = 5
LONG_PATH = r"C:\Daten\Archiv\Verzeichnis" + "OhneLeerzeichen_" * 30 + "Dokument.pdf"
LONG_MESSAGE = (
    "Die Datenquelle für die Konsolidierung konnte nicht gelesen werden. "
    "Der vollständige Dateipfad lautet:\n"
    + LONG_PATH
    + "\nDie Ausführung wurde wegen des Lesefehlers beendet."
)


def settle(app):
    app.processEvents()
    QTest.qWait(45)
    app.processEvents()


def save_run(repository, scenario, run_id, message, *, status="error"):
    record = {
        "id": run_id, "scenario_id": scenario["id"], "status": status,
        "started_at": "2026-10-20T17:00:00+02:00",
        "finished_at": "2026-10-20T17:00:01+02:00", "duration_seconds": 1,
        "error": {"message": message} if status == "error" else None,
        "warnings": [], "result_files": [],
        "steps": [{"step_id": "consolidate", "name": "Konsolidierung",
                   "type": "multi_source_consolidate", "status": status, "message": message}],
    }
    repository.save_run(scenario["id"], record)
    return record


@pytest.fixture
def history(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(["terminal-message-wrap"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Lesbare Meldungen")
    save_run(repository, scenario, "run_message", LONG_MESSAGE)
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: errors.append(args))
    window = MainWindow(repository, paths)
    window.current_scenario = scenario
    window.tabs.setCurrentWidget(window.history_tab)
    window.resize(1500, 900)
    window.show()
    window.refresh_history()
    settle(app)
    yield app, window, repository, scenario
    window.close()
    window.deleteLater()
    settle(app)
    assert not errors


def message_index(table, row=0):
    return table.model().index(row, MESSAGE_COLUMN)


def test_worker_history_refresh_is_deferred_and_coalesced(history, monkeypatch):
    app, window, repository, scenario = history
    scenario_id = scenario["id"]
    refresh_history = window.refresh_history
    refreshes = []

    def track_history_refresh():
        refreshes.append(scenario_id)
        refresh_history()

    monkeypatch.setattr(window, "refresh_history", track_history_refresh)
    window.tabs.setCurrentWidget(window.constructor_tab)
    completed_run = save_run(repository, scenario, "run_new", "Extraktion abgeschlossen", status="success")
    window.execution_states[scenario_id] = {
        "mode": "run",
        "run_id": completed_run["id"],
        "snapshot": {**scenario, "steps": [{"id": "extract", "name": "Extraktion von Teiltexten"}]},
    }
    window._step_status_changed(scenario_id, 0, "running")
    settle(app)
    assert refreshes == []
    assert window.history_table.rowCount() == 1

    window.tabs.setCurrentWidget(window.history_tab)
    assert refreshes == [scenario_id]
    assert window.history_table.rowCount() == 2

    window._step_status_changed(scenario_id, 0, "success")
    window._worker_completed(scenario_id, completed_run)
    window._worker_finished(scenario_id)
    assert refreshes == [scenario_id]
    settle(app)
    assert refreshes == [scenario_id, scenario_id]

    row = window.history_table
    assert row.item(0, 0).data(Qt.ItemDataRole.UserRole)["id"] == completed_run["id"]
    assert row.item(0, MESSAGE_COLUMN).text() == ""
    assert row.item(0, MESSAGE_COLUMN).data(Qt.ItemDataRole.UserRole) is None


@pytest.mark.parametrize("status,completed,reason", [
    ("cancelled", 0, "Ausführung wurde vom Benutzer gestoppt"),
    ("error", 1, "Excel-Datei konnte nicht gespeichert werden"),
])
@pytest.mark.parametrize("task_type", ["ocr_text_search", "pdf_analysis"])
def test_interrupted_history_shows_only_errors_and_keeps_warnings_in_details(
    history, status, completed, reason, task_type
):
    _app, window, repository, scenario = history
    warning = "Passwortgeschützte Quelle"
    repository.save_run(scenario["id"], {
        "id": "run_interrupted", "scenario_id": scenario["id"], "status": status,
        "started_at": "2026-10-21T17:00:00+02:00",
        "error": {"message": reason} if status == "error" else {}, "stop_reason": reason,
        "warnings": [warning],
        "steps": [
            {"name": "PDF prüfen", "type": task_type, "status": "success" if completed else "cancelled",
             "warnings": [warning]},
            {"name": "Excel", "status": "error" if completed else "skipped"},
        ],
    })

    window.refresh_history()

    assert window.history_table.item(0, 1).text() == ("Fehler" if status == "error" else "Gestoppt")
    assert window.history_table.item(0, 3).text() == f"{completed} / 2"
    assert window.history_table.item(0, MESSAGE_COLUMN).text() == (reason if status == "error" else "")
    window.history_table.setCurrentCell(0, 0)
    window.show_run_details()
    assert warning in window.terminal_tab.log.toPlainText()


@pytest.mark.parametrize("ordinary_step_warning", [[], ["Eine Spalte wurde beim Export übersprungen"]])
@pytest.mark.parametrize("task_type", ["ocr_text_search", "pdf_analysis"])
def test_completed_history_keeps_warnings_in_details(history, ordinary_step_warning, task_type):
    _app, window, repository, scenario = history
    pdf_warning = "Beleg.pdf: Passwortgeschützte Quelle"
    repository.save_run(scenario["id"], {
        "id": "run_warning", "scenario_id": scenario["id"], "status": "warning",
        "started_at": "2026-10-21T17:00:00+02:00",
        "warnings": [pdf_warning, *ordinary_step_warning],
        "steps": [
            {"name": "PDF prüfen", "type": task_type, "status": "warning", "warnings": [pdf_warning]},
            {"name": "Excel", "type": "excel_export", "status": "warning" if ordinary_step_warning else "success",
             "warnings": ordinary_step_warning},
        ],
    })

    window.refresh_history()

    assert window.history_table.item(0, 1).text() == "Warnung"
    assert window.history_table.item(0, MESSAGE_COLUMN).text() == ""
    window.history_table.setCurrentCell(0, 0)
    window.show_run_details()
    details = window.terminal_tab.log.toPlainText()
    assert pdf_warning in details
    for warning in ordinary_step_warning:
        assert warning in details


@pytest.mark.parametrize("running_step_index", [0, 1])
@pytest.mark.parametrize("task_type", ["ocr_text_search", "pdf_analysis"])
def test_running_history_keeps_meldung_empty_through_progress_and_warnings(
    history, monkeypatch, running_step_index, task_type
):
    _app, window, repository, scenario = history
    scenario_id = scenario["id"]
    steps = [
        {"id": "pdf", "name": "PDF prüfen", "type": task_type},
        {"id": "export", "name": "Excel", "type": "excel_export"},
    ]
    statuses = {"pdf": "running", "export": "pending"} if running_step_index == 0 else {
        "pdf": "warning", "export": "running",
    }
    run = {
        "id": "run_live", "scenario_id": scenario_id, "status": "running",
        "started_at": "2026-10-21T17:00:00+02:00",
        "steps": [
            {**step, "step_id": step["id"], "status": statuses[step["id"]]}
            for step in steps
        ],
    }
    repository.save_run(scenario_id, run)
    state = {
        "run_id": run["id"], "mode": "run", "snapshot": {**scenario, "steps": steps},
        "current_step_index": running_step_index, "progress_step_count": 2,
        "history_has_ocr": task_type == "ocr_text_search",
        "step_statuses": statuses, "status_text": f"Aufgabe {running_step_index + 1}/2 wird ausgeführt",
    }
    window.execution_states[scenario_id] = state
    worker = SimpleNamespace(isFinished=lambda: False)
    monkeypatch.setattr(window, "_scenario_worker", lambda _scenario_id: worker)
    window.refresh_history()
    history_table = window.history_table
    history_table.setCurrentCell(1, 0)
    message_item = history_table.item(0, MESSAGE_COLUMN)
    assert message_item.text() == ""

    message_changes = []

    def track_message_changes(first, last, _roles):
        if first.column() <= MESSAGE_COLUMN <= last.column():
            message_changes.append((first.row(), last.row()))

    history_table.model().dataChanged.connect(track_message_changes)
    lines = ["17:00:01  [INFO] Dynamische Worker: 3/9"] + [
        f"17:00:02  [WARN] Warnung: Dokument {index}.pdf konnte nicht vollständig gelesen werden"
        for index in range(1, 13)
    ]
    for number, line in enumerate(lines, 1):
        window._task_progress_changed(scenario_id, running_step_index, number, 187,
                                      f"{number}/187 Dokumente bearbeitet")
        window._append_log(scenario_id, line)
        window._refresh_running_eta_labels()

    assert history_table.item(0, MESSAGE_COLUMN) is message_item
    assert message_item.text() == ""
    assert message_changes == []
    assert history_table.item(1, MESSAGE_COLUMN).text() == LONG_MESSAGE
    assert history_table.currentRow() == 1
    assert state["log"] == lines
    assert window._run_with_live_state(run)["log"] == lines

    repository.save_run(scenario_id, {**run, "warnings": ["Warnung aus einem bereits beendeten Schritt"]})
    window.refresh_history()
    assert history_table.item(0, MESSAGE_COLUMN).text() == ""
    history_table.setCurrentCell(0, 0)
    window.show_run_details()
    details = window.terminal_tab.log.toPlainText()
    assert "Dynamische Worker: 3/9" in details
    assert "Dokument 12.pdf konnte nicht vollständig gelesen werden" in details


def required_text_height(table, row=0):
    """Independently lay out every character, including an unbroken path."""
    # Four pixels of padding on either side and one table-grid pixel.
    width = max(1, table.columnWidth(MESSAGE_COLUMN) - 9)
    total = 0.0
    for paragraph in table.item(row, MESSAGE_COLUMN).text().split("\n"):
        layout = QTextLayout(paragraph, table.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        y = bottom = 0.0
        characters = 0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setLeadingIncluded(True)
            line.setPosition(QPointF(0.0, y))
            bottom = max(bottom, line.naturalTextRect().bottom())
            characters = line.textStart() + line.textLength()
            # Some fonts have negative leading: adjacent line boxes overlap.
            # Summing their heights overstates the actual laid-out bounds.
            y += line.height() + min(0.0, line.leading())
        layout.endLayout()
        assert characters == len(paragraph.encode("utf-16-le")) // 2
        total += bottom
    return total


def assert_message_fits(table, row=0):
    required = required_text_height(table, row)
    assert table.rowHeight(row) >= ceil(required) + 8, {
        "font": table.font().toString(), "column_width": table.columnWidth(MESSAGE_COLUMN),
        "row_height": table.rowHeight(row), "text_height": required,
    }
    assert table.rowHeight(row) >= 41


def assert_rendered_message_fits(table, row=0):
    """Compare the real row with a taller, unclipped reference rendering."""
    import numpy as np

    width = table.columnWidth(MESSAGE_COLUMN)
    height = table.rowHeight(row)
    reference_height = max(height + 100, ceil(required_text_height(table, row)) + 100)

    def render(render_height):
        image = QImage(width, render_height, QImage.Format.Format_RGB32)
        image.fill(QColor("white"))
        option = QStyleOptionViewItem()
        option.initFrom(table)
        option.state = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Active
        option.font = table.font()
        option.palette.setColor(QPalette.ColorRole.Text, QColor("black"))
        option.palette.setColor(QPalette.ColorRole.Base, QColor("white"))
        option.rect = QRect(0, 0, width, render_height)
        painter = QPainter(image)
        try:
            table.itemDelegateForColumn(MESSAGE_COLUMN).paint(painter, option, message_index(table, row))
        finally:
            painter.end()
        return image

    reference = render(reference_height)
    pixels = np.frombuffer(reference.constBits(), dtype=np.uint8).reshape(reference_height, width, 4)
    ink_rows = np.flatnonzero(np.any(pixels[:, :, :3] != 255, axis=(1, 2)))
    assert ink_rows.size, "Reference must contain the full error text"
    assert int(ink_rows[-1]) < height - 4, {
        "font": table.font().toString(), "row_height": height,
        "last_painted_pixel": int(ink_rows[-1]), "column_width": width,
    }
    assert render(height) == reference.copy(0, 0, width, height)


def test_history_wraps_full_error_and_unbroken_path_without_widening_the_table(history):
    _app, window, _repository, _scenario = history
    table = window.history_table
    assert table.horizontalHeaderItem(MESSAGE_COLUMN).text() == "Meldung"
    assert table.item(0, MESSAGE_COLUMN).text() == LONG_MESSAGE
    assert "..." not in table.item(0, MESSAGE_COLUMN).text()
    assert "\u2026" not in table.item(0, MESSAGE_COLUMN).text()
    assert_message_fits(table)
    assert table.rowHeight(0) > 3 * table.fontMetrics().lineSpacing()
    assert table.columnWidth(MESSAGE_COLUMN) < table.fontMetrics().horizontalAdvance(LONG_PATH)
    assert table.horizontalScrollBar().maximum() == 0
    assert table.cellWidget(0, 6) is not None
    assert table.columnWidth(MESSAGE_COLUMN) <= table.viewport().width()


def test_message_reflows_after_window_resize_without_refreshing_the_history(history):
    app, window, _repository, _scenario = history
    table = window.history_table
    wide_width = table.columnWidth(MESSAGE_COLUMN)
    wide_height = table.rowHeight(0)
    window.resize(960, 900)
    settle(app)
    assert table.columnWidth(MESSAGE_COLUMN) < wide_width
    assert table.columnWidth(MESSAGE_COLUMN) >= 200
    assert table.horizontalScrollBar().maximum() == 0
    assert table.rowHeight(0) > wide_height
    assert_message_fits(table)
    assert table.item(0, MESSAGE_COLUMN).text() == LONG_MESSAGE
    window.resize(1500, 900)
    settle(app)
    assert table.columnWidth(MESSAGE_COLUMN) >= wide_width - 2
    assert table.rowHeight(0) <= wide_height + 2
    assert_message_fits(table)


@pytest.mark.parametrize("style_name", ["Fusion", "Windows"])
@pytest.mark.parametrize("font_points", [9, 11, 14])
def test_history_reserves_message_width_with_larger_platform_fonts(history, style_name, font_points):
    app, window, _repository, _scenario = history
    if style_name.casefold() not in {name.casefold() for name in QStyleFactory.keys()}:
        pytest.skip(f"Qt style {style_name} is not available")
    original_style = app.style().objectName()
    try:
        app.setStyle(style_name)
        table = window.history_table
        font = QFont(table.font())
        font.setPointSize(font_points)
        table.setFont(font)
        table.horizontalHeader().setFont(font)
        window.resize(1500, 900)
        settle(app)
        wide_width = table.columnWidth(MESSAGE_COLUMN)
        wide_height = table.rowHeight(0)
        wide_viewport = table.viewport().width()
        assert_message_fits(table)
        assert_rendered_message_fits(table)
        window.resize(960, 900)
        settle(app)
        narrow_width = table.columnWidth(MESSAGE_COLUMN)
        narrow_height = table.rowHeight(0)
        geometry = (
            f"style={style_name}; font={font.toString()}; "
            f"wide: viewport={wide_viewport}, message={wide_width}, row={wide_height}; "
            f"narrow: window={window.width()}, viewport={table.viewport().width()}, "
            f"message={narrow_width}, row={narrow_height}, "
            f"columns={[table.columnWidth(column) for column in range(table.columnCount())]}, "
            f"horizontal_scroll_max={table.horizontalScrollBar().maximum()}"
        )
        assert narrow_width >= 200, geometry
        assert table.horizontalScrollBar().maximum() == 0, geometry
        # Both layouts may already reserve the same minimum message width:
        # extra space then goes to the other columns. Equal width/height is
        # valid; shrinking the window must not widen or truncate the message.
        assert narrow_width <= wide_width, geometry
        assert narrow_height >= wide_height, geometry
        assert_message_fits(table)
        assert_rendered_message_fits(table)
        assert table.item(0, MESSAGE_COLUMN).text() == LONG_MESSAGE
        assert table.cellWidget(0, 6) is not None
        window.resize(1500, 900)
        settle(app)
        assert table.columnWidth(MESSAGE_COLUMN) >= narrow_width, geometry
        assert table.rowHeight(0) <= narrow_height, geometry
        restored = (f"{geometry}; restored: message={table.columnWidth(MESSAGE_COLUMN)}, "
                    f"row={table.rowHeight(0)}, "
                    f"viewport={table.viewport().width()}x{table.viewport().height()}, "
                    f"vertical_scroll_visible={table.verticalScrollBar().isVisible()}, "
                    f"vertical_scroll_range={table.verticalScrollBar().minimum()}"
                    f"..{table.verticalScrollBar().maximum()}")
        assert abs(table.columnWidth(MESSAGE_COLUMN) - wide_width) <= 2, restored
        assert abs(table.rowHeight(0) - wide_height) <= 2, restored
        assert table.horizontalScrollBar().maximum() == 0, restored
        assert_message_fits(table)
        assert_rendered_message_fits(table)
    finally:
        app.setStyle(original_style)
        settle(app)


@pytest.mark.parametrize("style_name", ["Fusion", "Windows"])
def test_history_restores_layout_after_scrollbar_threshold_resize(style_name):
    app = QApplication.instance() or QApplication(["terminal-message-scrollbar-threshold"])
    if style_name.casefold() not in {name.casefold() for name in QStyleFactory.keys()}:
        pytest.skip(f"Qt style {style_name} is not available")
    original_style = app.style().objectName()
    app.setStyle(style_name)
    table = QTableWidget(1, 7)
    table.setHorizontalHeaderLabels(["A", "B", "C", "D", "E", "Meldung", "Aktionen"])
    header = table.horizontalHeader()
    for column in range(MESSAGE_COLUMN):
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(column, 65)
        table.setItem(0, column, QTableWidgetItem("1"))
    header.setSectionResizeMode(MESSAGE_COLUMN, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
    table.setColumnWidth(6, 65)
    controller = install_history_message_wrap(table)
    wide_window_width = 1000
    table.resize(wide_window_width, 600)
    table.show()
    try:
        # Measure the platform's own font and scrollbar rather than assuming
        # a Windows scrollbar width or a particular text line height.
        for length in (2048, 4096, 8192):
            table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            table.setItem(0, MESSAGE_COLUMN, QTableWidgetItem("M" * length))
            settle(app)
            width_without_scrollbar = table.columnWidth(MESSAGE_COLUMN)
            height_without_scrollbar = table.rowHeight(0)
            table_chrome_height = table.height() - table.viewport().height()
            table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            settle(app)
            width_with_scrollbar = table.columnWidth(MESSAGE_COLUMN)
            height_with_scrollbar = table.rowHeight(0)
            if height_with_scrollbar > height_without_scrollbar + 4:
                break
        assert width_with_scrollbar < width_without_scrollbar
        assert height_with_scrollbar > height_without_scrollbar + 4

        # At this height, wide text fits only if the unnecessary scrollbar
        # disappears. Keeping it would make the extra wrapped lines sustain it.
        viewport_height = (height_without_scrollbar + height_with_scrollbar) // 2
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        table.setFixedHeight(table_chrome_height + viewport_height)
        settle(app)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        settle(app)
        reference_width = table.columnWidth(MESSAGE_COLUMN)
        reference_height = table.rowHeight(0)
        reference_viewport_width = table.viewport().width()
        assert not table.verticalScrollBar().isVisible()
        assert table.verticalScrollBar().maximum() == 0
        assert reference_height <= table.viewport().height()

        table.resize(650, table.height())
        settle(app)
        assert table.verticalScrollBar().isVisible()
        assert table.verticalScrollBar().maximum() > 0
        assert table.rowHeight(0) > table.viewport().height()
        assert table.columnWidth(MESSAGE_COLUMN) < reference_width
        assert table.horizontalScrollBar().maximum() == 0
        scrollbar = table.verticalScrollBar()
        scroll_position = max(1, scrollbar.maximum() // 2)
        scrollbar.setValue(scroll_position)
        controller.reflow()
        settle(app)
        assert scrollbar.value() == scroll_position
        assert not controller._timer.isActive()
        assert_message_fits(table)

        table.resize(wide_window_width, table.height())
        settle(app)
        restored = {
            "reference_message": reference_width,
            "restored_message": table.columnWidth(MESSAGE_COLUMN),
            "reference_row": reference_height,
            "restored_row": table.rowHeight(0),
            "reference_viewport": reference_viewport_width,
            "restored_viewport": table.viewport().width(),
            "viewport_height": table.viewport().height(),
            "vertical_scroll_visible": table.verticalScrollBar().isVisible(),
            "vertical_scroll_max": table.verticalScrollBar().maximum(),
        }
        assert not table.verticalScrollBar().isVisible(), restored
        assert table.verticalScrollBar().maximum() == 0, restored
        assert table.viewport().width() == reference_viewport_width, restored
        assert abs(table.columnWidth(MESSAGE_COLUMN) - reference_width) <= 2, restored
        assert abs(table.rowHeight(0) - reference_height) <= 2, restored
        assert table.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
        assert table.horizontalScrollBar().maximum() == 0, restored
        assert_message_fits(table)
    finally:
        table.close()
        table.deleteLater()
        app.setStyle(original_style)
        settle(app)


@pytest.mark.parametrize("style_name", ["Fusion", "Windows"])
def test_message_stays_readable_when_both_windows_reserve_the_same_message_width(history, style_name):
    app, window, _repository, _scenario = history
    if style_name.casefold() not in {name.casefold() for name in QStyleFactory.keys()}:
        pytest.skip(f"Qt style {style_name} is not available")
    original_style = app.style().objectName()
    try:
        app.setStyle(style_name)
        table = window.history_table
        font = QFont(table.font())
        font.setPointSize(14)
        table.setFont(font)
        table.horizontalHeader().setFont(font)
        # A user can prefer a large task column. The controller preserves as
        # much of it as possible while reserving readable message space.
        table.setColumnWidth(4, 3000)
        window.resize(1500, 900)
        settle(app)
        wide_viewport = table.viewport().width()
        wide_message = table.columnWidth(MESSAGE_COLUMN)
        wide_task = table.columnWidth(4)
        assert_message_fits(table)
        assert_rendered_message_fits(table)

        window.resize(960, 900)
        settle(app)
        assert table.viewport().width() < wide_viewport
        assert table.columnWidth(4) < wide_task
        assert table.columnWidth(MESSAGE_COLUMN) == wide_message
        assert table.columnWidth(MESSAGE_COLUMN) >= 200
        assert table.horizontalScrollBar().maximum() == 0
        assert_message_fits(table)
        assert_rendered_message_fits(table)
        assert table.item(0, MESSAGE_COLUMN).text() == LONG_MESSAGE

        window.resize(1500, 900)
        settle(app)
        assert table.columnWidth(MESSAGE_COLUMN) == wide_message
        assert table.columnWidth(4) >= wide_task - 2
        assert table.horizontalScrollBar().maximum() == 0
        assert_message_fits(table)
        assert_rendered_message_fits(table)
    finally:
        app.setStyle(original_style)
        settle(app)


@pytest.mark.parametrize("style_name", ["Fusion", "Windows"])
@pytest.mark.parametrize("font_family", [None, "Nimbus Sans Narrow", "Bitstream Charter"],
                         ids=["platform-default", "negative-leading-narrow", "negative-leading-charter"])
def test_large_font_message_is_fully_painted_and_clipping_is_detected(history, style_name, font_family):
    app, window, _repository, _scenario = history
    if style_name.casefold() not in {name.casefold() for name in QStyleFactory.keys()}:
        pytest.skip(f"Qt style {style_name} is not available")
    resolved_family = next((family for family in QFontDatabase.families()
                            if family.split(" [", 1)[0] == font_family), None)
    if font_family is not None and resolved_family is None:
        pytest.skip(f"Regression font {font_family} is not installed")
    original_style = app.style().objectName()
    try:
        app.setStyle(style_name)
        table = window.history_table
        font = QFont(table.font())
        if resolved_family is not None:
            font.setFamily(resolved_family)
        font.setPointSize(14)
        table.setFont(font)
        table.horizontalHeader().setFont(font)
        window.resize(960, 900)
        settle(app)
        assert_message_fits(table)
        assert_rendered_message_fits(table)

        # A deliberately truncated row must fail the pixel check, proving that
        # the reference comparison detects clipping rather than only layout size.
        height = table.rowHeight(0)
        try:
            table.setRowHeight(0, height // 2)
            with pytest.raises(AssertionError, match="last_painted_pixel"):
                assert_rendered_message_fits(table)
        finally:
            table.setRowHeight(0, height)
    finally:
        app.setStyle(original_style)
        settle(app)


def test_manual_column_resize_and_new_message_rows_recalculate_readable_height(history):
    app, window, repository, scenario = history
    table = window.history_table
    original_width = table.columnWidth(MESSAGE_COLUMN)
    original_height = table.rowHeight(0)
    table.setColumnWidth(4, table.columnWidth(4) + 100)
    settle(app)
    assert table.columnWidth(MESSAGE_COLUMN) < original_width
    assert table.rowHeight(0) >= original_height
    assert_message_fits(table)
    table.item(0, MESSAGE_COLUMN).setText("Lesefehler")
    settle(app)
    assert table.rowHeight(0) < original_height
    assert table.rowHeight(0) >= 41
    tall_message = "X" * 3200 + "\nENDE_DER_MELDUNG"
    save_run(repository, scenario, "run_added", tall_message)
    window.refresh_history()
    settle(app)
    assert table.rowCount() == 2
    for row in range(table.rowCount()):
        assert_message_fits(table, row)
    assert {table.item(row, MESSAGE_COLUMN).text() for row in range(2)} == {LONG_MESSAGE, tall_message}
    tall_row = next(row for row in range(2) if table.item(row, MESSAGE_COLUMN).text() == tall_message)
    assert table.rowHeight(tall_row) > table.viewport().height()
    assert table.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerPixel
    bar = table.verticalScrollBar()
    bar.setValue(0)
    step = max(1, bar.singleStep())
    bar.setValue(step)
    assert 0 < bar.value() < table.rowHeight(tall_row)
    table.scrollTo(message_index(table, tall_row), QAbstractItemView.ScrollHint.PositionAtBottom)
    settle(app)
    assert table.visualRect(message_index(table, tall_row)).bottom() <= table.viewport().rect().bottom() + 2
    assert table.item(tall_row, MESSAGE_COLUMN).text().endswith("ENDE_DER_MELDUNG")


def test_message_painting_never_draws_into_neighbouring_cells(history):
    _app, window, _repository, _scenario = history
    table = window.history_table
    image = QImage(360, 180, QImage.Format.Format_ARGB32)
    image.fill(QColor("magenta"))
    untouched = image.copy()
    option = QStyleOptionViewItem()
    option.initFrom(table)
    option.font = table.font()
    option.rect = QRect(30, 30, 170, 80)
    painter = QPainter(image)
    try:
        table.itemDelegateForColumn(MESSAGE_COLUMN).paint(painter, option, message_index(table))
    finally:
        painter.end()
    assert image.copy(0, 0, 29, 180) == untouched.copy(0, 0, 29, 180)
    assert image.copy(201, 0, 159, 180) == untouched.copy(201, 0, 159, 180)
    assert image.copy(0, 111, 360, 69) == untouched.copy(0, 111, 360, 69)
    assert image != untouched
