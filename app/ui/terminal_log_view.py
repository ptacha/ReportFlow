"""Width-bounded terminal rows with shared columns and plain-text messages."""
from __future__ import annotations

from collections import deque
import re

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QTextBlockFormat, QTextCharFormat,
    QTextCursor, QTextLength, QTextOption, QTextTable, QTextTableFormat,
)
from PySide6.QtWidgets import QTextEdit

from .check_window import CHECK_ERROR, CHECK_OK, CHECK_TEXT, CHECK_WARNING


class TerminalLogView(QTextEdit):
    """Small tables share one responsive grid and keep long logs responsive."""

    _ROWS_PER_TABLE = 100

    def __init__(self, parent=None):
        self._table = None
        self._critical_table = None
        self._tables = []
        self._live_limit: int | None = None
        self._ordinary_tables: deque[QTextTable] = deque()
        self._table_ordinary_rows: dict[QTextTable, list[bool]] = {}
        self._last_follow_position: int | None = None
        self._column_widths = ()
        self._updating_columns = False
        self._number_sample = "000000"
        self._balance_labels: set[str] = set()
        super().__init__(parent)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self._follow_timer = QTimer(self)
        self._follow_timer.setSingleShot(True)
        self._follow_timer.timeout.connect(self._scroll_to_end)

    def clear(self) -> None:
        self._table = None
        self._critical_table = None
        self._tables = []
        self._ordinary_tables.clear()
        self._table_ordinary_rows.clear()
        self._last_follow_position = None
        self._column_widths = ()
        self._number_sample = "000000"
        self._balance_labels.clear()
        if hasattr(self, "_follow_timer"):
            self._follow_timer.stop()
        super().clear()
        self.document().setLayoutEnabled(True)

    def set_live_limit(self, limit: int | None) -> None:
        """Limit ordinary rows and keep live warnings and errors above them."""
        if limit is not None and limit < 0:
            raise ValueError("The live terminal row limit must be nonnegative")
        self._live_limit = limit
        if limit is None or len(self._ordinary_tables) <= limit:
            return
        document = self.document()
        document.setLayoutEnabled(False)
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        try:
            self._trim_live_rows()
        finally:
            cursor.endEditBlock()
            self._schedule_follow_end()

    def _trim_live_rows(self) -> None:
        if self._live_limit is None:
            return
        while len(self._ordinary_tables) > self._live_limit:
            table = self._ordinary_tables.popleft()
            ordinary_rows = self._table_ordinary_rows[table]
            row = ordinary_rows.index(True)
            ordinary_rows.pop(row)
            if not ordinary_rows:
                del self._table_ordinary_rows[table]
                self._tables.remove(table)
                if table is self._table:
                    self._table = None
            table.removeRows(row, 1)

    def _scroll_to_end(self) -> None:
        # Resolve layout once per event batch, not for each incoming log line.
        document = self.document()
        document.setLayoutEnabled(True)
        layout = document.documentLayout()
        # Resolve the last block to get the final document height. The
        # scrollbar can still hold a larger range from an earlier estimate.
        layout.blockBoundingRect(document.lastBlock())
        bottom = max(0, layout.documentSize().toSize().height() - self.viewport().height())
        bar = self.verticalScrollBar()
        self._last_follow_position = min(bottom, bar.maximum())
        bar.setValue(self._last_follow_position)

    def _schedule_follow_end(self) -> None:
        if hasattr(self, "_follow_timer") and not self._follow_timer.isActive():
            self._follow_timer.start(0)

    def _update_columns(self, new_table=None) -> None:
        if not self._tables or self._updating_columns:
            return
        self._updating_columns = True
        document = self.document()
        layout_enabled = document.isLayoutEnabled()
        changed = False
        try:
            # Leave two pixels for Qt's table-frame rounding at large fonts.
            width = max(1.0, self.viewport().width() - 2 * document.documentMargin() - 2)
            metrics = QFontMetricsF(self.font())
            gap = metrics.horizontalAdvance("  ")
            name = min(metrics.horizontalAdvance("Ausführungsdetails") + gap, width * 0.18) * 2.5
            status = min(metrics.horizontalAdvance("WARNUNG") + gap, width * 0.12)
            clock = min(metrics.horizontalAdvance("88:88:88 |") + gap, width * 0.18)
            number = min(metrics.horizontalAdvance(self._number_sample) + gap, width * 0.28)
            message_minimum = min(metrics.horizontalAdvance("MMMM"), width * 0.20)
            metadata = status + clock + number
            metadata_available = max(0.0, width - name - message_minimum)
            if metadata > metadata_available:
                scale = metadata_available / metadata
                status, clock, number = status * scale, clock * scale, number * scale
            label_width = max((metrics.horizontalAdvance(label) for label in self._balance_labels), default=0.0)
            balance_label = min(label_width + gap, max(0.0, width - name - status - clock - number))
            widths = tuple(round(value, 2) for value in (width, name, status, clock, balance_label, number))
            if widths == self._column_widths:
                tables = [new_table] if new_table is not None else []
            else:
                self._column_widths = widths
                changed = True
                tables = self._tables
            if not tables:
                return
            if changed:
                document.setLayoutEnabled(False)
            # Only balance metrics split this area into label and number.
            # The trailing column absorbs spare width after their compact block.
            constraints = [
                QTextLength(QTextLength.Type.FixedLength, name),
                QTextLength(QTextLength.Type.FixedLength, status),
                QTextLength(QTextLength.Type.FixedLength, clock),
                QTextLength(QTextLength.Type.FixedLength, balance_label),
                QTextLength(QTextLength.Type.FixedLength, number),
                QTextLength(QTextLength.Type.VariableLength, 1),
            ]
            for table in tables:
                table_format = table.format()
                table_format.setWidth(QTextLength(QTextLength.Type.FixedLength, width))
                table_format.setColumnWidthConstraints(constraints)
                table.setFormat(table_format)
        finally:
            document.setLayoutEnabled(layout_enabled)
            if changed and layout_enabled:
                # Qt can retain a stale horizontal scroll range after shrinking tables.
                document.markContentsDirty(0, document.characterCount())
            self._updating_columns = False

    @staticmethod
    def _collapse_separator(cursor) -> None:
        # QTextDocument requires a paragraph outside each table frame.
        block = QTextBlockFormat()
        block.setTopMargin(0)
        block.setBottomMargin(0)
        block.setLineHeight(0.1, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cursor.setBlockFormat(block)

    def resizeEvent(self, event) -> None:
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() or bar.value() == self._last_follow_position
        super().resizeEvent(event)
        self._update_columns()
        if at_end:
            self._schedule_follow_end()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.document().setDefaultFont(self.font())
            self._column_widths = ()
            self._update_columns()

    @staticmethod
    def _write_cell(cell, text: str, color: str, *, bold=False, right=False) -> None:
        cell_format = cell.format().toTableCellFormat()
        cell_format.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignTop)
        cell.setFormat(cell_format)
        cursor = cell.firstCursorPosition()
        block = QTextBlockFormat()
        block.setTopMargin(0)
        block.setBottomMargin(0)
        block.setAlignment(Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignLeft)
        cursor.setBlockFormat(block)
        char = QTextCharFormat()
        char.setForeground(QColor(color))
        char.setFontWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        # insertText preserves user characters and indentation without HTML parsing.
        cursor.insertText(text, char)

    def append_entry(self, name: str, status: str, message: str) -> None:
        clock = ""
        body = message
        match = re.match(r"^(\d{2}:\d{2}:\d{2}) \| (.*)$", message, re.S)
        if match:
            clock, body = match.groups()
            clock += " |"
        number = ""
        if name == "Bilanz":
            metric = re.fullmatch(r"(\s*[^\n]+?:) {2,}([+-]?\d[\d.]*)", body)
            if metric:
                body, number = metric.groups()
                self._balance_labels.add(body)
                if len(number) > len(self._number_sample):
                    self._number_sample = number
        labels = {"OK": "OK", "ERROR": "FEHLER", "WARN": "WARNUNG", "INFO": "INFO", "RUN": "…"}
        colors = {"OK": CHECK_OK, "ERROR": CHECK_ERROR, "WARN": CHECK_WARNING}
        ordinary = status not in {"WARN", "ERROR"}
        pinned = not ordinary and self._live_limit is not None
        table = self._critical_table if pinned else self._table
        will_trim = (ordinary and self._live_limit is not None
                     and len(self._ordinary_tables) >= self._live_limit)
        document = self.document()
        # Coalesce bursts and the insertion and removal of a live row.
        if table is None or pinned or self._follow_timer.isActive() or will_trim:
            document.setLayoutEnabled(False)
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        try:
            new_table = None
            if table is None or table.rows() >= self._ROWS_PER_TABLE:
                if pinned:
                    # Insert after the previous warning/error table, outside its frame.
                    cursor.setPosition(table.lastPosition() + 1 if table is not None else 0)
                else:
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                self._collapse_separator(cursor)
                table_format = QTextTableFormat()
                table_format.setBorder(0)
                table_format.setCellSpacing(0)
                table_format.setCellPadding(0)
                table = cursor.insertTable(1, 6, table_format)
                if pinned:
                    self._critical_table = table
                else:
                    self._table = table
                self._tables.append(table)
                self._table_ordinary_rows[table] = []
                new_table = table
                separator = QTextCursor(document)
                separator.setPosition(table.lastPosition() + 1)
                self._collapse_separator(separator)
                row = 0
            else:
                row = table.rows()
                table.appendRows(1)
            self._table_ordinary_rows[table].append(ordinary)
            if ordinary:
                self._ordinary_tables.append(table)
            if not number:
                # Ordinary messages retain the entire remaining line width.
                table.mergeCells(row, 3, 1, 3)
            self._write_cell(table.cellAt(row, 0), name, CHECK_TEXT)
            self._write_cell(table.cellAt(row, 1), labels.get(status, status), colors.get(status, CHECK_TEXT), bold=True)
            self._write_cell(table.cellAt(row, 2), clock, CHECK_TEXT)
            self._write_cell(table.cellAt(row, 3), body, CHECK_TEXT)
            if number:
                self._write_cell(table.cellAt(row, 4), number, CHECK_TEXT, right=True)
            self._update_columns(new_table)
            self._trim_live_rows()
        finally:
            cursor.endEditBlock()
            self._schedule_follow_end()
