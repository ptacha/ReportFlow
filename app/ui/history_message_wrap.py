"""Width-aware plain-text messages in the execution history table."""
from __future__ import annotations

from math import ceil

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import QAbstractTextDocumentLayout, QPalette, QTextDocument, QTextOption
from PySide6.QtWidgets import QAbstractItemView, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget


class HistoryMessageDelegate(QStyledItemDelegate):
    horizontal_padding = 4
    vertical_padding = 4

    def __init__(self, table: QTableWidget, message_column: int, minimum_row_height: int) -> None:
        super().__init__(table)
        self.table = table
        self.message_column = message_column
        self.minimum_row_height = minimum_row_height
        self.size_hint_width: int | None = None

    def _document(self, option: QStyleOptionViewItem, index, width: int | None = None) -> QTextDocument:
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(option.font)
        text_option = QTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        text_option.setAlignment(Qt.AlignmentFlag.AlignLeft)
        document.setDefaultTextOption(text_option)
        document.setPlainText(str(index.data(Qt.ItemDataRole.DisplayRole) or ""))
        if width is None:
            width = self.table.columnWidth(self.message_column)
        document.setTextWidth(max(1, width - 1 - 2 * self.horizontal_padding))
        return document

    def sizeHint(self, option, index):
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        document = self._document(styled, index, self.size_hint_width)
        height = ceil(document.size().height()) + 2 * self.vertical_padding + 1
        return QSize(self.table.columnWidth(self.message_column), max(self.minimum_row_height, height))

    def paint(self, painter, option, index) -> None:
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        document = self._document(styled, index)
        styled.text = ""
        style = styled.widget.style() if styled.widget is not None else self.table.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, styled.widget)
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette = styled.palette
        if styled.state & QStyle.StateFlag.State_Selected:
            context.palette.setColor(QPalette.ColorRole.Text, styled.palette.color(QPalette.ColorRole.HighlightedText))
        painter.save()
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        painter.translate(option.rect.left() + self.horizontal_padding, option.rect.top() + self.vertical_padding)
        context.clip = QRectF(0, 0, max(1, option.rect.width() - 2 * self.horizontal_padding),
                             max(1, option.rect.height() - 2 * self.vertical_padding))
        document.documentLayout().draw(painter, context)
        painter.restore()


class HistoryMessageWrapController(QObject):
    def __init__(self, table: QTableWidget, message_column: int = 5, minimum_row_height: int = 41) -> None:
        super().__init__(table)
        self.table = table
        self.message_column = message_column
        self.minimum_row_height = minimum_row_height
        self.delegate = HistoryMessageDelegate(table, message_column, minimum_row_height)
        table.setItemDelegateForColumn(message_column, self.delegate)
        table.setWordWrap(True)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.reflow)
        self._reflowing = False
        self._fitting_columns = False
        self._preferred_widths = {column: table.columnWidth(column) for column in range(message_column)}
        table.horizontalHeader().sectionResized.connect(self._section_resized)
        model = table.model()
        for signal in (model.dataChanged, model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(self.schedule_reflow)
        table.installEventFilter(self)
        table.viewport().installEventFilter(self)
        self.schedule_reflow()

    def schedule_reflow(self, *_args) -> None:
        if not self._reflowing:
            self._timer.start(0)

    def _section_resized(self, column: int, _old: int, width: int) -> None:
        if not self._fitting_columns and column in self._preferred_widths:
            self._preferred_widths[column] = width
        self.schedule_reflow()

    def _fit_columns(self, viewport_width: int | None = None) -> None:
        header = self.table.horizontalHeader()
        minimums = {}
        for column in self._preferred_widths:
            if self.table.isColumnHidden(column):
                continue
            title = self.table.horizontalHeaderItem(column)
            header_width = header.fontMetrics().horizontalAdvance(title.text() if title else "") + 20
            content_width = self.table.sizeHintForColumn(column) + 8 if column < 4 else 140
            minimums[column] = max(header.minimumSectionSize(), header_width, content_width)
        widths = {column: max(minimum, self._preferred_widths[column])
                  for column, minimum in minimums.items()}
        fixed = sum(self.table.columnWidth(column) for column in range(self.table.columnCount())
                    if column != self.message_column and column not in widths and not self.table.isColumnHidden(column))
        # Leave one grid pixel while reserving readable space for the message.
        # Full metadata text is a preference: at larger system fonts it can
        # wrap vertically instead of consuming the message's remaining width.
        if viewport_width is None:
            viewport_width = self.table.viewport().width()
        deficit = max(0, sum(widths.values()) + fixed + 220 + 1 - viewport_width)
        # First remove optional padding while retaining full metadata text.
        for column in widths:
            reduction = min(deficit, widths[column] - minimums[column])
            widths[column] -= reduction
            deficit -= reduction
        # Prefer wrapping the date/time and task before the shorter fields,
        # sharing the reduction so neither priority column collapses first.
        hard_minimum = header.minimumSectionSize()
        groups = ((0, 4), tuple(column for column in widths if column not in (0, 4)))
        for group in groups:
            capacities = {column: widths[column] - hard_minimum for column in group
                          if column in widths and widths[column] > hard_minimum}
            capacity_left = sum(capacities.values())
            group_reduction = min(deficit, capacity_left)
            reduction_left = group_reduction
            if not group_reduction:
                continue
            for column, capacity in capacities.items():
                reduction = (reduction_left * capacity + capacity_left - 1) // capacity_left
                widths[column] -= reduction
                reduction_left -= reduction
                capacity_left -= capacity
            deficit -= group_reduction
        self._fitting_columns = True
        try:
            for column, width in widths.items():
                if self.table.columnWidth(column) != width:
                    self.table.setColumnWidth(column, width)
        finally:
            self._fitting_columns = False

    def _resize_rows(self, message_width: int | None = None) -> None:
        self.delegate.size_hint_width = message_width
        try:
            self.table.resizeRowsToContents()
            for row in range(self.table.rowCount()):
                height = max(self.minimum_row_height, self.table.rowHeight(row))
                self.table.setRowHeight(row, height if height % 2 else height + 1)
        finally:
            self.delegate.size_hint_width = None

    def reflow(self) -> None:
        if self._reflowing:
            return
        self._timer.stop()
        self._reflowing = True
        scrollbar = self.table.verticalScrollBar()
        scroll_value = scrollbar.value()
        try:
            maximum_width = self.table.maximumViewportSize().width()
            if (self.table.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
                    and maximum_width > self.table.viewport().width()):
                # An existing scrollbar can sustain itself: its narrower message
                # column needs extra lines even after the window grows. First
                # measure whether the rows fit without that scrollbar. Painting
                # always uses the real column width, and the policy stays intact.
                self._fit_columns(maximum_width)
                other_width = sum(self.table.columnWidth(column)
                                  for column in range(self.table.columnCount())
                                  if column != self.message_column and not self.table.isColumnHidden(column))
                message_width = max(self.table.horizontalHeader().minimumSectionSize(),
                                    maximum_width - other_width)
                self._resize_rows(message_width)
                self.table.updateGeometries()
                if scrollbar.maximum() == 0 and self.table.viewport().width() < maximum_width:
                    # Qt hides an AsNeeded scrollbar through a queued layout.
                    # Keep these fitting heights until the ensuing viewport
                    # resize schedules the final pass at its expanded width.
                    return

            # A row-height change may introduce a scrollbar. Finish measuring
            # against the resulting viewport before returning to the event loop.
            for _ in range(3):
                viewport_width = self.table.viewport().width()
                self._fit_columns()
                self._resize_rows()
                self.table.updateGeometries()
                if self.table.viewport().width() == viewport_width:
                    break
            scrollbar.setValue(min(scroll_value, scrollbar.maximum()))
        finally:
            self._reflowing = False

    def eventFilter(self, watched, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.FontChange,
                            QEvent.Type.StyleChange, QEvent.Type.LayoutDirectionChange):
            self.schedule_reflow()
        return False


def install_history_message_wrap(table: QTableWidget, message_column: int = 5,
                                 minimum_row_height: int = 41) -> HistoryMessageWrapController:
    return HistoryMessageWrapController(table, message_column, minimum_row_height)
