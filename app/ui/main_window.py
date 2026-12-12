from __future__ import annotations

import copy
from html import escape
from math import ceil, cos, pi, sin
import os
import subprocess
import sys
import time
from datetime import datetime
from uuid import uuid4
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, QTimer, Qt, Signal, Slot
from PySide6.QtGui import (
    QBrush, QColor, QCloseEvent, QFont, QIcon, QMouseEvent, QPainter, QPen, QPalette, QPixmap, QPolygonF,
    QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QSplitterHandle,
    QStackedLayout,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.branding import (
    APP_COPYRIGHT,
    APP_VERSION,
    APP_WINDOW_TITLE,
)
from app.barcode_progress import barcode_eta_sample_size
from app.pdf_barcode_options import BARCODE_PAGE_LIMIT_DEFAULT_KB, DAMAGED_BARCODE_LABEL
from app.provenance import visible_columns
from app.models import SCENARIO_NAME_MAX_LENGTH, new_id, step_processing_configuration, unique_scenario_name, unique_task_name
from app.paths import AppPaths
from app.scenario_deletion import ScenarioDeletionBlocked
from app.runner import DEFAULT_PREVIEW_FILES, DEFAULT_PREVIEW_ROWS, TYPE_CATEGORIES, TYPE_LABELS, ScenarioRunner
from app.disk_table import RunTableStore
from app.core.step_rename_columns import update_after_step_rename
from app.core.data_audit import AUDIT_RESULT_COLUMN_DEFAULT
from app.core.diagnostics import log_ignored_exception
from app.core.formatting import format_duration_hms
from app.core.filter_metadata import declared_filter_metadata
from app.core.parallel_workers import WORKER_OPTIONS, normalise_parallel_workers
from app.core.run_finalization import final_run_status, reconcile_final_run, TERMINAL_RUN_STATUSES
from app.document_outputs import document_outputs
from app.excel_outputs import excel_passthrough_specs
from app.excel_output_names import unique_excel_output_name
from app.core.output_directories import (
    CSV_DEFAULT_SUBDIRECTORY, unique_csv_subdirectory_name,
)
from app.conversion_errors import conversion_error_output
from app.source_exclusions import EXCLUDED_SCHEMA, excluded_output
from app.xml_outputs import XML_REJECTED_SCHEMA, xml_rejected_output
from app.excel_snapshot import read_excel_snapshot
from app.dependencies import dependent_step_names, move_step_to_index, preview_dependency_steps, step_order_is_dependency_safe
from app.preview_data import MAX_PREVIEW_ROWS, prepare_preview_frame, preview_cell_text
from app.schema import output_schemas_for_step, recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.json_store import JsonStore
from app.workers import ScenarioWorker
from .source_preview import SourcePreviewController
from app.core.source_preview import source_preview_checkpoint
from .dialogs import FORM_CONTROL_HEIGHT, NameDialog, StepDialog, TaskPositionDialog
from .copyright_dialog import CopyrightDialog
from .storage_dialog import STORAGE_TITLE, CloseReserveDialog, StorageDialog, automatic_reserve_enabled
from .step_chain import StepChainWidget
from .terminal_tab import ScenarioTerminal
from .history_message_wrap import install_history_message_wrap
from .segmented_progress import SegmentedProgressBar
from .theme import INTERACTION_STYLE
from .task_visuals import (
    PreviewIconWidget,
    action_icon,
    configure_action_tool_button,
    configure_round_add_button,
    configure_table_actions_column,
    configure_preview_table_layout,
    refresh_table_action_icons,
    TABLE_ACTION_ICON_PROPERTY,
    install_first_row_top_border,
    process_count_icon,
)


STATUS_LABELS = {
    "pending": "Wartet",
    "running": "Wird ausgeführt",
    "success": "Erfolgreich",
    "warning": "Warnung",
    "error": "Fehler",
    "cancelled": "Gestoppt",
    "skipped": "Nicht ausgeführt",
}

SCENARIO_CARD_WIDTH = 350
SCENARIO_CARD_HEIGHT = 228

SCENARIO_CORE_ACCENTS: dict[int, str] = {
    3: "#0F6CBD",
    6: "#F57C00",
    9: "#111111",
}

def scenario_core_accent(workers: int) -> QColor:
    value = normalise_parallel_workers(workers)
    return QColor(SCENARIO_CORE_ACCENTS[value])
SCENARIO_CARD_NAME_LIMIT = SCENARIO_NAME_MAX_LENGTH
SCENARIO_GRID_SPACING = 10
SCENARIO_READY_UNSEEN_BACKGROUND = "#D8EBD3"
SCENARIO_RUNNING_BACKGROUND = "#FFF2C7"
MAIN_TAB_HEIGHT = 31
TASK_PROGRESS_UI_INTERVAL = 0.2

PROGRAM_ELEMENT_STYLE = INTERACTION_STYLE


class ExecutionSplitterHandle(QSplitterHandle):

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        painter = QPainter(self)
        pen = QPen(self.palette().color(self.foregroundRole()))
        pen.setWidth(1)
        painter.setPen(pen)
        center = self.height() // 2
        width = min(54, max(18, self.width() // 6))
        left = (self.width() - width) // 2
        painter.drawLine(left, center - 2, left + width, center - 2)
        painter.drawLine(left, center + 1, left + width, center + 1)


class ExecutionSplitter(QSplitter):

    def createHandle(self) -> QSplitterHandle:  # type: ignore[override]
        return ExecutionSplitterHandle(self.orientation(), self)


class LockedScenarioWatermark(QWidget):

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._text = "SZENARIO GESPERRT"
        self.hide()

    def setText(self, text: str) -> None:
        value = str(text or "").strip()
        if value != self._text:
            self._text = value
            self.update()

    def paintEvent(self, event) -> None:
        del event
        if self.width() <= 0 or self.height() <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = self.palette().color(QPalette.ColorRole.Text)
        color.setAlpha(50)
        painter.setPen(color)
        font = QFont(self.font())
        font.setBold(True)
        font.setPointSize(max(42, min(100, int(self.width() / 15))))
        painter.setFont(font)
        painter.translate(self.rect().center())
        painter.rotate(-24)
        draw_rect = QRectF(-self.width() * 0.65, -self.height() * 0.20, self.width() * 1.30, self.height() * 0.40)
        painter.drawText(draw_rect, Qt.AlignmentFlag.AlignCenter, self._text)
        painter.end()


class MainTabBar(QTabBar):

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setExpanding(True)
        self.setUsesScrollButtons(False)
        self.setDrawBase(False)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(MAIN_TAB_HEIGHT)
        self._accent_color = scenario_core_accent(1)

    def setAccentColor(self, color: QColor | str) -> None:
        accent = QColor(color)
        if not accent.isValid():
            accent = scenario_core_accent(1)
        if accent == self._accent_color:
            return
        self._accent_color = accent
        self.update()

    def _equal_tab_width(self) -> int:
        count = max(1, self.count())
        return max(1, self.width() // count)

    def tabSizeHint(self, index: int) -> QSize:
        hint = super().tabSizeHint(index)
        hint.setWidth(self._equal_tab_width())
        hint.setHeight(MAIN_TAB_HEIGHT)
        return hint

    def minimumTabSizeHint(self, index: int) -> QSize:
        hint = super().minimumTabSizeHint(index)
        hint.setWidth(self._equal_tab_width())
        hint.setHeight(MAIN_TAB_HEIGHT)
        return hint

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        palette = self.palette()
        current = self.currentIndex()
        painter.fillRect(self.rect(), palette.color(QPalette.ColorRole.Window))

        for index in range(self.count()):
            rect = QRectF(self.tabRect(index))
            if rect.isEmpty():
                continue
            selected = index == current
            enabled = self.isTabEnabled(index)
            painter.fillRect(rect, palette.color(QPalette.ColorRole.Window))

            if selected:
                painter.fillRect(
                    QRectF(rect.left() + 8, rect.bottom() - 2, max(0.0, rect.width() - 16), 2),
                    self._accent_color,
                )

            font = QFont(self.font())
            font.setBold(selected)
            painter.setFont(font)
            role = QPalette.ColorRole.Text if enabled else QPalette.ColorRole.Mid
            painter.setPen(palette.color(role))
            text_rect = rect.adjusted(14, 0, -14, 0)
            text = painter.fontMetrics().elidedText(self.tabText(index), Qt.TextElideMode.ElideRight, int(text_rect.width()))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, text)

        separator = QColor(palette.color(QPalette.ColorRole.Mid))
        separator.setAlpha(150)
        painter.setPen(QPen(separator, 1.0))
        for index in range(self.count() - 1):
            rect = QRectF(self.tabRect(index))
            x = rect.right()
            painter.drawLine(QPointF(x, rect.top() + 5.0), QPointF(x, rect.bottom() - 5.0))
        painter.end()


class MainTabWidget(QTabWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTabBar(MainTabBar(self))
        self.setDocumentMode(True)


class ScenarioFavoritesDivider(QFrame):
    """Inset the painted line without constraining the resizable card grid."""

    def __init__(self, right_inset: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._right_inset = max(0, int(right_inset))
        self._card_span = 0

    def set_card_span(self, width: int) -> None:
        self._card_span = max(0, int(width))
        self.update()

    def paintEvent(self, event) -> None:
        width = min(self.width(), max(self._card_span, self.width() - self._right_inset))
        painter = QPainter(self)
        painter.fillRect(0, 0, width, self.height(), QColor("#000000"))
        painter.end()


class PreviewPanel(QWidget):

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.heading = PreviewIconWidget(90)
        self.heading.setContentsMargins(8, 4, 8, 0)
        layout.addWidget(self.heading)

        self.ocr_sample_notice = QLabel("")
        self.ocr_sample_notice.setWordWrap(True)
        self.ocr_sample_notice.setContentsMargins(8, 0, 8, 0)
        layout.addWidget(self.ocr_sample_notice)

        self.table = QTableWidget(0, 0)
        install_first_row_top_border(self.table)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setAlternatingRowColors(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)

        self.value = QLabel("")
        self.value.setWordWrap(True)
        self.value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.value.setContentsMargins(10, 10, 10, 10)
        layout.addWidget(self.value, 1)

        self.clear()

    def clear(self, _message: str = "") -> None:
        self.heading.setVisible(True)
        self.ocr_sample_notice.clear()
        self.ocr_sample_notice.hide()
        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self.table.setVisible(False)
        self.value.clear()
        self.value.setVisible(False)

    def show_result(self, result: dict[str, Any]) -> None:
        ocr_limit = result.get("ocr_preview_page_limit")
        self.ocr_sample_notice.setText(
            f"OCR-Stichprobe: höchstens {ocr_limit} ausgewählte Seiten je OCR-Aufgabe." if ocr_limit else ""
        )
        self.ocr_sample_notice.setVisible(bool(ocr_limit))
        frame = result.get("preview_frame")
        if frame is not None:
            self.heading.setVisible(False)
            self.value.clear()
            self.value.setVisible(False)
            self.table.clear()
            self.table.setColumnCount(len(frame.columns))
            self.table.setRowCount(len(frame.index))
            self.table.setHorizontalHeaderLabels([str(column) for column in frame.columns])
            audit = result.get("audit_highlight") or {}
            audit_column = str(audit.get("column", ""))
            audit_index = list(frame.columns).index(audit_column) if audit_column in frame.columns else -1
            for row_index, row in enumerate(frame.itertuples(index=False, name=None)):
                background = None
                if audit_index >= 0:
                    raw_problems = row[audit_index]
                    has_problems = bool(preview_cell_text(raw_problems).strip())
                    if has_problems and audit.get("errors", True):
                        background = QBrush(QColor("#FFE3E3"))
                    elif not has_problems and audit.get("success", False):
                        background = QBrush(QColor("#E4F5E4"))
                for column_index, cell_value in enumerate(row):
                    item = QTableWidgetItem(preview_cell_text(cell_value))
                    if background is not None:
                        item.setBackground(background)
                    self.table.setItem(row_index, column_index, item)
            configure_preview_table_layout(self.table)
            self.table.setVisible(True)
            return

        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self.table.setVisible(False)
        value = str(result.get("result_file") or result.get("value") or "").strip()
        self.value.setText(value)
        self.value.setVisible(bool(value))
        self.heading.setVisible(not bool(value))



def scenario_favorite_icon(favorite: bool, size: int = 22) -> QIcon:
    """Draw a clear outline / yellow filled star without relying on font glyphs."""
    pixels = max(16, int(size))
    pixmap = QPixmap(pixels, pixels)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    radius = (pixels - 3.5) / 2.0
    center = pixels / 2.0
    corners = QPolygonF([
        QPointF(
            center + (radius if point % 2 == 0 else radius * 0.46) * cos(-pi / 2 + point * pi / 5),
            center + (radius if point % 2 == 0 else radius * 0.46) * sin(-pi / 2 + point * pi / 5),
        )
        for point in range(10)
    ])
    painter.setPen(QPen(QColor("#B48100" if favorite else "#6B7280"), 1.4))
    painter.setBrush(QBrush(QColor("#FFD33D")) if favorite else QBrush(Qt.BrushStyle.NoBrush))
    painter.drawPolygon(corners)
    painter.end()
    return QIcon(pixmap)


def scenario_archive_icon(archived: bool, size: int = 22) -> QIcon:
    """Draw an archive box in the same compact style as the favorite star."""
    pixels = max(16, int(size))
    pixmap = QPixmap(pixels, pixels)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(pixels / 22.0, pixels / 22.0)
    painter.setPen(QPen(QColor("#45627A" if archived else "#6B7280"), 1.4))
    painter.setBrush(QBrush(QColor("#D7E3EC")) if archived else QBrush(Qt.BrushStyle.NoBrush))
    painter.drawRoundedRect(QRectF(3.5, 7.5, 15.0, 11.0), 1.0, 1.0)
    painter.setBrush(QBrush(QColor("#A9BDCE")) if archived else QBrush(Qt.BrushStyle.NoBrush))
    painter.drawRoundedRect(QRectF(2.5, 3.5, 17.0, 4.0), 0.8, 0.8)
    painter.drawLine(QPointF(8.0, 11.0), QPointF(14.0, 11.0))
    painter.end()
    return QIcon(pixmap)


class ScenarioNameLabel(QLabel):
    _MAX_LINES = 4

    def setText(self, text: str) -> None:  # type: ignore[override]
        if text != self.text():
            super().setText(text)
            self._resize_to_title()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._resize_to_title()

    def _resize_to_title(self) -> None:
        width = self.contentsRect().width()
        if width <= 0:
            return
        layout, _ = self._title_layout(width)
        minimum = self.fontMetrics().lineSpacing() * 2 + 2
        self.setFixedHeight(max(36, minimum, ceil(layout.boundingRect().height()) + 2))

    def _title_layout(self, width: int) -> tuple[QTextLayout, str | None]:
        # Add a break opportunity after underscores without changing the displayed characters.
        text = self.text().replace("_", "_\u200b")
        layout = QTextLayout(text, self.font(), self)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)

        layout.beginLayout()
        height = 0.0
        for _ in range(self._MAX_LINES):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()

        if layout.lineCount() == self._MAX_LINES:
            last_line = layout.lineAt(self._MAX_LINES - 1)
            # Qt line offsets count UTF-16 units, including both halves of an emoji.
            encoded = text.encode("utf-16-le", "surrogatepass")
            end = last_line.textStart() + last_line.textLength()
            if 2 * end < len(encoded):
                tail = encoded[2 * last_line.textStart():].decode("utf-16-le", "surrogatepass")
                elided = self.fontMetrics().elidedText(tail.replace("\u200b", ""), Qt.TextElideMode.ElideRight, width)
                return layout, elided
        return layout, None

    def paintEvent(self, event) -> None:  # type: ignore[override]
        bounds = self.contentsRect()
        if bounds.isEmpty():
            return
        layout, elided = self._title_layout(bounds.width())
        painter = QPainter(self)
        painter.setClipRect(bounds)
        painter.setPen(self.palette().color(self.foregroundRole()))
        origin = QPointF(bounds.topLeft())
        if elided is None:
            layout.draw(painter, origin)
        else:
            for index in range(layout.lineCount() - 1):
                layout.lineAt(index).draw(painter, origin)
            last_line = layout.lineAt(layout.lineCount() - 1)
            painter.setFont(self.font())
            painter.drawText(origin + QPointF(0, last_line.y() + last_line.ascent()), elided)
        painter.end()


class ScenarioCard(QFrame):
    selected = Signal(str)
    start_requested = Signal(str)
    stop_requested = Signal(str)
    open_requested = Signal(str)
    copy_requested = Signal(str)
    edit_requested = Signal(str)
    delete_requested = Signal(str)
    lock_requested = Signal(str)
    parallel_workers_changed = Signal(str, int)
    favorite_requested = Signal(str)
    archive_requested = Signal(str)

    def __init__(
        self,
        scenario_id: str,
        name: str,
        last_run: str,
        status: str,
        *,
        editable: bool,
        locked: bool,
        can_start: bool,
        can_stop: bool,
        parallel_workers: int = 3,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.scenario_id = scenario_id
        self.setObjectName("scenarioCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Plain)
        self.setLineWidth(1)
        self.setFixedHeight(SCENARIO_CARD_HEIGHT)
        self.setFixedWidth(SCENARIO_CARD_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        outer_layout = QVBoxLayout(self)
        outer_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        content = QWidget(self)
        content.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 8, 8, 6)
        layout.setSpacing(6)
        outer_layout.addWidget(content, 1)

        actions = QHBoxLayout()
        actions.setSpacing(2)
        self.parallel_button_group = QButtonGroup(self)
        self.parallel_button_group.setExclusive(True)
        self.parallel_buttons: dict[int, QToolButton] = {}
        for workers in WORKER_OPTIONS:
            button = QToolButton(self)
            button.setCheckable(True)
            button.setAccessibleName(f"x{workers} Worker")
            button.setAutoRaise(False)
            button.setFixedSize(28, 28)
            button.setIconSize(QSize(24, 24))
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.clicked.connect(lambda checked=False, value=workers: self._parallel_workers_selected(value))
            self.parallel_button_group.addButton(button)
            self.parallel_buttons[workers] = button
            actions.addWidget(button)
        actions.addStretch(1)

        self.start_button = self._action_button("play", color="#107C10")
        self.stop_button = self._action_button("stop", color="#D83B01")
        self.open_button = self._action_button("folder")
        self.copy_button = self._action_button("copy")
        self.edit_button = self._action_button("edit")
        self.delete_button = self._action_button("delete")
        self.lock_button = self._action_button("lock" if not locked else "unlock")
        for button in (
            self.start_button,
            self.stop_button,
            self.lock_button,
            self.open_button,
            self.copy_button,
            self.edit_button,
            self.delete_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)

        self.top_title_separator = QFrame(self)
        self.top_title_separator.setFrameShape(QFrame.Shape.HLine)
        self.top_title_separator.setFrameShadow(QFrame.Shadow.Plain)
        self.top_title_separator.setLineWidth(1)
        self.top_title_separator.setStyleSheet("QFrame { color: palette(midlight); }")
        layout.addWidget(self.top_title_separator)

        self.name_label = ScenarioNameLabel()
        name_font = self.name_label.font()
        name_font.setBold(True)
        name_font.setPointSizeF(11.0)
        self.name_label.setFont(name_font)
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.name_label.setMinimumWidth(0)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.name_label)

        self.bottom_title_separator = QFrame(self)
        self.bottom_title_separator.setFrameShape(QFrame.Shape.HLine)
        self.bottom_title_separator.setFrameShadow(QFrame.Shadow.Plain)
        self.bottom_title_separator.setLineWidth(1)
        self.bottom_title_separator.setStyleSheet("QFrame { color: palette(midlight); }")
        layout.addWidget(self.bottom_title_separator)

        self.last_run_label = QLabel()
        self.last_run_label.setMinimumWidth(0)
        self.last_run_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.last_run_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.status_label = QLabel()
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status_font = self.status_label.font()
        status_font.setBold(True)
        self.status_label.setFont(status_font)
        self.status_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.last_run_label)

        # Both organization controls are independent of locking and execution.
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(4)
        status_row.addWidget(self.status_label, 1)
        self.favorite_button = QToolButton(content)
        self.favorite_button.setObjectName("scenarioFavoriteStar")
        self.favorite_button.setAutoRaise(True)
        self.favorite_button.setCheckable(True)
        self.favorite_button.setFixedSize(26, 26)
        self.favorite_button.setIconSize(QSize(22, 22))
        self.favorite_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.favorite_button.setStyleSheet(
            "QToolButton#scenarioFavoriteStar { background: transparent; border: none; padding: 0px; }"
            "QToolButton#scenarioFavoriteStar:hover { background-color: #F4F5F6; }"
        )
        status_row.addWidget(self.favorite_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.archive_button = QToolButton(content)
        self.archive_button.setObjectName("scenarioArchiveBox")
        self.archive_button.setAutoRaise(True)
        self.archive_button.setCheckable(True)
        self.archive_button.setFixedSize(26, 26)
        self.archive_button.setIconSize(QSize(22, 22))
        self.archive_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.archive_button.setStyleSheet(
            "QToolButton#scenarioArchiveBox { background: transparent; border: none; padding: 0px; }"
            "QToolButton#scenarioArchiveBox:hover { background-color: #F4F5F6; }"
        )
        status_row.addWidget(self.archive_button, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(status_row)

        self.progress_container = QWidget(self)
        self.progress_container.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        progress_layout = QVBoxLayout(self.progress_container)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(2)
        self.overall_progress_bar = SegmentedProgressBar("#0F6CBD", self.progress_container)
        self.task_progress_bar = SegmentedProgressBar("#038387", self.progress_container)
        progress_layout.addWidget(self.overall_progress_bar)
        progress_layout.addWidget(self.task_progress_bar)
        self.progress_container.setVisible(True)
        outer_layout.addWidget(self.progress_container)

        self.start_button.clicked.connect(lambda: self.start_requested.emit(self.scenario_id))
        self.stop_button.clicked.connect(lambda: self.stop_requested.emit(self.scenario_id))
        self.open_button.clicked.connect(lambda: self.open_requested.emit(self.scenario_id))
        self.copy_button.clicked.connect(lambda: self.copy_requested.emit(self.scenario_id))
        self.edit_button.clicked.connect(lambda: self.edit_requested.emit(self.scenario_id))
        self.delete_button.clicked.connect(lambda: self.delete_requested.emit(self.scenario_id))
        self.lock_button.clicked.connect(lambda: self.lock_requested.emit(self.scenario_id))
        self.favorite_button.clicked.connect(lambda _checked: self.favorite_requested.emit(self.scenario_id))
        self.archive_button.clicked.connect(lambda _checked: self.archive_requested.emit(self.scenario_id))
        self._parallel_workers = normalise_parallel_workers(parallel_workers)
        self.search_name = str(name or "")
        self._selected = False
        self._ready_unseen = False
        self._running = False
        self._favorite = False
        self._archived = False
        self.set_organization("regular")
        self._sync_parallel_worker_buttons()
        self.update_content(
            name,
            last_run,
            status,
            editable=editable,
            locked=locked,
            can_start=can_start,
            can_stop=can_stop,
        )
        self.set_selected(False)

    @staticmethod
    def _action_button(icon_name: str, color: str | None = None) -> QToolButton:
        button = QToolButton()
        configure_action_tool_button(button, icon_name, color=color or "#5F6368")
        return button

    def _parallel_workers_selected(self, workers: int) -> None:
        value = normalise_parallel_workers(workers)
        if value == self._parallel_workers:
            self._sync_parallel_worker_buttons()
            return
        self._parallel_workers = value
        self._sync_parallel_worker_buttons()
        self._refresh_accent_frame()
        self.parallel_workers_changed.emit(self.scenario_id, value)

    def _sync_parallel_worker_buttons(self, *, enabled: bool | None = None) -> None:
        if enabled is None:
            enabled = True
        for workers, button in self.parallel_buttons.items():
            active = workers == self._parallel_workers
            button.blockSignals(True)
            button.setChecked(active)
            button.blockSignals(False)
            accent = scenario_core_accent(workers)
            button.setIcon(process_count_icon(workers, 24, accent))
            if active:
                # A subtle accent outline marks the selected mode without
                # obscuring the colored chip on the palette(highlight) background.
                button.setStyleSheet(
                    "QToolButton {"
                    f" background-color: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 28);"
                    f" border: 1px solid {accent.name()}; padding: 0;"
                    " }"
                )
            else:
                button.setStyleSheet(
                    "QToolButton { background: transparent; border: 1px solid transparent; padding: 0; }"
                    "QToolButton:hover { background: palette(midlight); }"
                )
            button.setEnabled(bool(enabled))

    def set_parallel_workers(self, workers: int, *, enabled: bool) -> None:
        self._parallel_workers = normalise_parallel_workers(workers)
        self._sync_parallel_worker_buttons(enabled=enabled)
        self._refresh_accent_frame()

    def update_content(
        self,
        name: str,
        last_run: str,
        status: str,
        *,
        editable: bool,
        locked: bool,
        can_start: bool,
        can_stop: bool,
    ) -> None:
        self.search_name = str(name or "")
        display_name = (name or "Ohne Namen")[:SCENARIO_CARD_NAME_LIMIT]
        self.name_label.setText(display_name)
        self.setToolTip(f"<span>{escape(self.search_name or display_name)}</span>")
        self.last_run_label.setText(f"Letzte Ausführung: {last_run}")
        self.status_label.setText(f"Status: {status}")
        running = status == STATUS_LABELS["running"]
        if running != self._running:
            self._running = running
            self._refresh_accent_frame()
        self.start_button.setEnabled(can_start)
        self.stop_button.setEnabled(can_stop)
        mutation_enabled = editable and not locked
        self.open_button.setEnabled(not locked)
        self.copy_button.setEnabled(mutation_enabled)
        self.edit_button.setEnabled(mutation_enabled)
        self.delete_button.setEnabled(mutation_enabled)
        self.lock_button.setEnabled(not can_stop)
        self.lock_button.setIcon(action_icon("unlock" if locked else "lock", 18))
        self._sync_parallel_worker_buttons(enabled=editable and not can_stop)

    def update_execution_progress(self, state: dict[str, Any] | None, *, running: bool) -> None:
        active = bool(running and state and state.get("mode") == "run")
        if not active:
            self.overall_progress_bar.setRange(0, 1000)
            self.overall_progress_bar.setValue(0)
            self.task_progress_bar.setRange(0, 1000)
            self.task_progress_bar.setValue(0)
            return

        maximum = max(1, int(state.get("progress_max", 1000) or 1000))
        value = max(0, min(maximum, int(state.get("progress_value", 0) or 0)))
        self.overall_progress_bar.setRange(0, maximum)
        self.overall_progress_bar.setValue(value)

        if state.get("task_progress_indeterminate", False):
            self.task_progress_bar.setRange(0, 0)
            self.task_progress_bar.setValue(0)
        else:
            task_maximum = max(1, int(state.get("task_progress_max", 1000) or 1000))
            task_value = max(0, min(task_maximum, int(state.get("task_progress_value", 0) or 0)))
            self.task_progress_bar.setRange(0, task_maximum)
            self.task_progress_bar.setValue(task_value)

    def _refresh_accent_frame(self) -> None:
        accent = scenario_core_accent(self._parallel_workers)
        alpha = 235 if self._selected else 175
        width = 2 if self._selected else 1
        background = SCENARIO_READY_UNSEEN_BACKGROUND if self._ready_unseen else "palette(base)"
        if self._running:
            background = SCENARIO_RUNNING_BACKGROUND
        self.setLineWidth(width)
        self.setFrameShadow(QFrame.Shadow.Sunken if self._selected else QFrame.Shadow.Plain)
        self.setStyleSheet(
            "QFrame#scenarioCard {"
            f" background-color: {background};"
            f" border: {width}px solid rgba({accent.red()}, {accent.green()}, {accent.blue()}, {alpha});"
            " border-radius: 0px;"
            "}"
        )
        separator_role = "dark" if self._selected else "midlight"
        for separator in (self.top_title_separator, self.bottom_title_separator):
            separator.setStyleSheet(f"QFrame {{ color: palette({separator_role}); }}")

    def set_ready_unseen(self, unseen: bool) -> None:
        unseen = bool(unseen)
        if unseen == self._ready_unseen:
            return
        self._ready_unseen = unseen
        self._refresh_accent_frame()

    @property
    def is_favorite(self) -> bool:
        return self._favorite

    def set_favorite(self, favorite: bool) -> None:
        if favorite:
            self.set_organization("favorite")
        elif self._favorite:
            self.set_organization("regular")

    @property
    def is_archived(self) -> bool:
        return self._archived

    def set_archived(self, archived: bool) -> None:
        if archived:
            self.set_organization("archive")
        elif self._archived:
            self.set_organization("regular")

    def set_organization(self, organization: str) -> None:
        if organization not in {"favorite", "regular", "archive"}:
            raise ValueError(f"Ungültige Szenariozuordnung: {organization}")
        self._favorite = organization == "favorite"
        self._archived = organization == "archive"
        self.favorite_button.blockSignals(True)
        self.favorite_button.setChecked(self._favorite)
        self.favorite_button.blockSignals(False)
        self.favorite_button.setIcon(scenario_favorite_icon(self._favorite))
        self.favorite_button.setAccessibleName(
            "Aus Favoriten entfernen" if self._favorite else "Zu Favoriten hinzufügen"
        )
        self.archive_button.blockSignals(True)
        self.archive_button.setChecked(self._archived)
        self.archive_button.blockSignals(False)
        self.archive_button.setIcon(scenario_archive_icon(self._archived))
        self.archive_button.setAccessibleName(
            "Aus Archiv entfernen" if self._archived else "Zum Archiv hinzufügen"
        )

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self._refresh_accent_frame()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.selected.emit(self.scenario_id)
        super().mousePressEvent(event)


CONSTRUCTOR_WORKSPACE_MIN_SCREEN_RATIO = 0.50


class MainWindow(QMainWindow):

    def __init__(self, repository: ScenarioRepository, paths: AppPaths) -> None:
        super().__init__()
        self.setStyleSheet(PROGRAM_ELEMENT_STYLE)
        self.repository = repository
        self.paths = paths
        self.current_scenario: dict[str, Any] | None = None
        self.workers: dict[str, ScenarioWorker] = {}
        self._editor_source_preview_token = ""
        self._editor_source_preview_reference = ""
        self._source_preview_controller = SourcePreviewController(repository, paths, self)
        self._source_preview_controller.completed.connect(self._editor_source_preview_completed)
        self._source_preview_controller.idle.connect(self._editor_source_preview_idle)
        self.execution_states: dict[str, dict[str, Any]] = {}
        self._preview_results: dict[tuple[str, str], dict[str, Any]] = {}
        self._close_after_stop = False
        self._suppress_completion_messages = False
        self._step_dialog_opening = False
        self._step_editor_active = False
        self._step_editor: StepDialog | None = None
        self._step_editor_row = -1
        self._step_editor_is_new = False
        self._step_editor_scroll_snapshot: tuple[str, int, int | None] | None = None
        self._copyright_dialog: CopyrightDialog | None = None
        self._storage_dialog: StorageDialog | None = None
        self._reserving_on_close = False
        self._terminal_manual_scenario_id = ""
        self._terminal_manual_run_id = ""

        self.setWindowTitle(APP_WINDOW_TITLE)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, True)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, True)
        self.setMinimumSize(960, 600)
        self.setMenuWidget(None)

        self._history_refresh_timer = QTimer(self)
        self._history_refresh_timer.setSingleShot(True)
        self._history_refresh_timer.timeout.connect(self._refresh_visible_history)
        self._build_ui()
        self.refresh_scenarios()

        self._eta_timer = QTimer(self)
        self._eta_timer.setInterval(1000)
        self._eta_timer.timeout.connect(self._refresh_running_eta_labels)
        self._eta_timer.start()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(8, 8, 8, 8)

        self.tabs = MainTabWidget()
        tab_font = QFont(self.tabs.tabBar().font())
        tab_font.setPointSizeF(11.0)
        self.tabs.tabBar().setFont(tab_font)
        self.scenarios_tab = self._create_scenarios_tab()
        self.constructor_tab = self._create_constructor_tab()
        self.history_tab = self._create_history_tab()
        self.tabs.addTab(self.scenarios_tab, "Szenarien")
        self.tabs.addTab(self.constructor_tab, "Szenario")
        self.tabs.addTab(self.history_tab, "Terminal / Verlauf")
        self.tabs.currentChanged.connect(self._main_tab_changed)
        self.tabs.setCurrentWidget(self.scenarios_tab)
        outer.addWidget(self.tabs, 1)

        footer_line = QFrame()
        footer_line.setFrameShape(QFrame.Shape.HLine)
        footer_line.setFrameShadow(QFrame.Shadow.Sunken)
        outer.addWidget(footer_line)

        footer = QWidget()
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(4, 0, 4, 0)
        footer_layout.setSpacing(1)

        copyright_label = QLabel()
        copyright_label.setObjectName("copyrightLink")
        copyright_label.setTextFormat(Qt.TextFormat.RichText)
        copyright_label.setText(
            f'<a href="reportflow-copyright" style="color: #000000; text-decoration: underline">{escape(APP_COPYRIGHT)}</a>'
        )
        copyright_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        copyright_label.setWordWrap(True)
        copyright_label.setOpenExternalLinks(False)
        copyright_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        copyright_label.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        copyright_label.setCursor(Qt.CursorShape.PointingHandCursor)
        copyright_label.setAccessibleName("Copyright und Lizenzen")
        copyright_label.setAccessibleDescription(APP_COPYRIGHT)
        copyright_label.linkActivated.connect(self._open_copyright_dialog)
        self.copyright_label = copyright_label
        footer_layout.addWidget(copyright_label)
        outer.addWidget(footer)

        self.setStatusBar(None)
        self._set_scenario_controls(False)

    def _open_copyright_dialog(self, link: str = "reportflow-copyright") -> None:
        if link != "reportflow-copyright":
            return
        if self._copyright_dialog is None:
            self._copyright_dialog = CopyrightDialog(self.paths.app_dir, self)
        dialog = self._copyright_dialog
        dialog.exec()

    def _main_tab_changed(self, _index: int = -1) -> None:
        self._refresh_visible_history()

    def _refresh_visible_history(self) -> None:
        if self.tabs.currentWidget() is self.history_tab:
            self.refresh_history()

    def _queue_history_refresh(self) -> None:
        if self.tabs.currentWidget() is self.history_tab and not self._history_refresh_timer.isActive():
            self._history_refresh_timer.start(0)

    @Slot()
    def _open_storage_dialog(self) -> None:
        if self._storage_dialog is not None or self._reserving_on_close:
            return
        if (
            self.workers
            or self.terminal_tab.is_checking
            or self._step_editor_active
            or self._source_preview_controller.is_running()
            or self._close_after_stop
        ):
            QMessageBox.information(
                self, STORAGE_TITLE, "Die Speicherbelegung ist nach Abschluss der laufenden Vorgänge verfügbar",
            )
            return
        protected_caches = tuple(
            Path(result["pipeline_database"])
            for result in self._preview_results.values()
            if result.get("pipeline_database")
        )
        dialog = StorageDialog(self.paths.data_dir, protected_caches, self)
        self._storage_dialog = dialog
        try:
            dialog.exec()
        finally:
            self._storage_dialog = None
            dialog.deleteLater()

    def _create_scenarios_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(8)

        self.scenario_search = QLineEdit(tab)
        self.scenario_search.setPlaceholderText("Szenario suchen…")
        self.scenario_search.setClearButtonEnabled(True)
        self.scenario_search.setFixedHeight(FORM_CONTROL_HEIGHT)
        self.scenario_search.textChanged.connect(self._apply_scenario_search)
        search_row = QHBoxLayout()
        search_row.addWidget(self.scenario_search, 1)
        storage_button = QToolButton(tab)
        storage_button.setObjectName("storageUsageButton")
        configure_action_tool_button(storage_button, "database", button_size=FORM_CONTROL_HEIGHT, icon_pixels=24)
        storage_button.setStyleSheet(
            "QToolButton#storageUsageButton {"
            " border: 1px solid palette(mid); background: palette(base); padding: 0px;"
            "}"
            "QToolButton#storageUsageButton:hover { background: palette(midlight); }"
            "QToolButton#storageUsageButton:pressed { background: palette(mid); }"
            "QToolButton#storageUsageButton:focus { border-color: palette(highlight); }"
        )
        storage_button.setAccessibleName(STORAGE_TITLE)
        storage_button.clicked.connect(self._open_storage_dialog)
        search_row.addWidget(storage_button)
        layout.addLayout(search_row)

        self.scenario_scroll = QScrollArea()
        self.scenario_scroll.setWidgetResizable(True)
        self.scenario_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scenario_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.scenario_grid_host = QWidget()
        self.scenario_grid = QGridLayout(self.scenario_grid_host)
        self.scenario_grid.setContentsMargins(4, 4, 4, 4)
        self.scenario_grid.setHorizontalSpacing(SCENARIO_GRID_SPACING)
        self.scenario_grid.setVerticalSpacing(SCENARIO_GRID_SPACING)
        # Fill the viewport without stretching the fixed-size cards.
        self.scenario_grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scenario_scroll.setWidget(self.scenario_grid_host)
        layout.addWidget(self.scenario_scroll, 1)

        self._scenario_cards: dict[str, ScenarioCard] = {}
        self._scenario_add_buttons: list[QToolButton] = []
        self._scenario_tiles: list[QWidget] = []
        self._favorites_separator = ScenarioFavoritesDivider(
            layout.contentsMargins().left(), self.scenario_grid_host,
        )
        self._favorites_separator.setObjectName("scenarioFavoritesDivider")
        self._favorites_separator.setFixedHeight(2)
        self._favorites_separator.hide()
        self._archive_separator = ScenarioFavoritesDivider(
            layout.contentsMargins().left(), self.scenario_grid_host,
        )
        self._archive_separator.setObjectName("scenarioArchiveDivider")
        self._archive_separator.setFixedHeight(2)
        self._archive_separator.hide()
        self._scenario_grid_columns = 1
        return tab

    def _create_constructor_tab(self) -> QWidget:
        tab = QWidget()
        tab_stack = QStackedLayout(tab)
        tab_stack.setContentsMargins(0, 0, 0, 0)
        tab_stack.setStackingMode(QStackedLayout.StackingMode.StackAll)

        content_host = QWidget(tab)
        layout = QVBoxLayout(content_host)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        self.last_run_label = QLabel("")
        self.last_run_label.setVisible(False)

        content = QSplitter(Qt.Orientation.Horizontal)
        content.setChildrenCollapsible(False)
        self.constructor_splitter = content
        self.step_chain = StepChainWidget()
        self.right_workspace_stack = QStackedWidget()
        self.right_workspace_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.preview_panel = PreviewPanel()
        self.step_editor_host = QWidget()
        self.step_editor_host_layout = QVBoxLayout(self.step_editor_host)
        self.step_editor_host_layout.setContentsMargins(0, 0, 0, 0)
        self.step_editor_host_layout.setSpacing(0)
        self.right_workspace_stack.addWidget(self.preview_panel)
        self.right_workspace_stack.addWidget(self.step_editor_host)
        self.right_workspace_stack.setCurrentWidget(self.preview_panel)
        content.addWidget(self.step_chain)
        content.addWidget(self.right_workspace_stack)
        content.setStretchFactor(0, 0)
        content.setStretchFactor(1, 1)
        content.setSizes([700, 1000])
        self._update_constructor_workspace_minimum_width()
        layout.addWidget(content, 1)

        self.step_chain.add_requested.connect(self.add_step)
        self.step_chain.insert_after_requested.connect(self.add_step_after_id)
        self.step_chain.edit_requested.connect(self.edit_step_by_id)
        self.step_chain.preview_requested.connect(self.preview_step_by_id)
        self.step_chain.duplicate_requested.connect(self.duplicate_step_by_id)
        self.step_chain.delete_requested.connect(self.delete_step_by_id)
        self.step_chain.move_requested.connect(self.move_step_by_id)
        self.step_chain.move_to_position_requested.connect(self.move_step_to_position_by_id)
        self.step_chain.selection_changed.connect(self._step_selected)
        self.step_chain.minimum_width_changed.connect(self._constructor_step_chain_minimum_changed)
        self.preview_panel.clear()

        self.constructor_lock_watermark = LockedScenarioWatermark(tab)
        tab_stack.addWidget(content_host)
        tab_stack.addWidget(self.constructor_lock_watermark)
        self.constructor_lock_watermark.raise_()
        return tab

    def _create_history_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(0)

        splitter = ExecutionSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(9)
        self.execution_splitter = splitter

        self.terminal_tab = ScenarioTerminal()
        self.terminal_tab.setMinimumHeight(150)
        self.terminal_tab.check_completed.connect(self._scenario_preflight_completed)
        splitter.addWidget(self.terminal_tab)

        self.history_table = QTableWidget(0, 7)
        self.history_table.setHorizontalHeaderLabels(
            [
                "Start",
                "Status",
                "Dauer",
                "Aufgaben",
                "Betroffene Aufgabe",
                "Meldung",
                "Aktionen",
            ]
        )
        install_first_row_top_border(self.history_table)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.setAlternatingRowColors(False)
        self.history_table.doubleClicked.connect(self.show_run_details)
        header = self.history_table.horizontalHeader()
        for column in (0, 1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.history_table.setColumnWidth(4, 220)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        configure_table_actions_column(self.history_table, 6, 4, button_size=28, spacing=2, icon_pixels=18)
        self._history_message_wrap = install_history_message_wrap(self.history_table)
        self._resize_history_leading_columns()
        self.history_table.setMinimumHeight(150)
        splitter.addWidget(self.history_table)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 420])
        layout.addWidget(splitter, 1)
        return tab

    def _resize_history_leading_columns(self) -> None:
        table = getattr(self, "history_table", None)
        if table is None:
            return
        for column in range(4):
            table.resizeColumnToContents(column)
            table.setColumnWidth(column, table.columnWidth(column) + 45)

    def prepare_workspace(self) -> None:
        """Prepare the monitor and layouts without showing the workspace."""
        if getattr(self, "_initial_workspace_prepared", False):
            return
        self._apply_initial_workspace_geometry()
        self.ensurePolished()
        self.layout().activate()
        self._apply_initial_constructor_splitter_size()
        self._initial_workspace_prepared = True

    def open_workspace(self) -> None:
        """Show the prepared workspace maximized from its first visible frame."""
        self.prepare_workspace()
        # Qt applies the native maximized client size before the first paint.
        # Keep the normal window frame and taskbar, without a visible normal-size step.
        self.showMaximized()
        self.layout().activate()
        self._apply_initial_constructor_splitter_size()
        self.raise_()
        self.activateWindow()

    def _constructor_workspace_minimum_width(self) -> int:
        """Minimum width shared by preview and task settings: half the current screen."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            screen_width = max(1, screen.availableGeometry().width())
        else:
            screen_width = max(1, self.width())
        return max(1, round(screen_width * CONSTRUCTOR_WORKSPACE_MIN_SCREEN_RATIO))

    def _update_constructor_workspace_minimum_width(self) -> None:
        workspace = getattr(self, "right_workspace_stack", None)
        if workspace is None:
            return
        workspace.setMinimumWidth(self._constructor_workspace_minimum_width())

    def _constructor_step_chain_minimum_changed(self, _minimum_width: int) -> None:
        # Dense dependency graphs can grow the routing rail up to fifteen
        # tracks. Re-apply splitter geometry after Qt has processed the new
        # child minimum so the complete right border of every task card stays
        # inside the visible left pane without enabling horizontal scrolling.
        QTimer.singleShot(0, self._apply_initial_constructor_splitter_size)

    def _apply_initial_constructor_splitter_size(self) -> None:
        splitter = getattr(self, "constructor_splitter", None)
        if splitter is None:
            return
        self._update_constructor_workspace_minimum_width()
        available = max(1, splitter.width() - splitter.handleWidth())
        left_minimum = max(1, self.step_chain.minimumWidth())
        right_minimum = max(1, self.right_workspace_stack.minimumWidth())
        left = max(left_minimum, available - max(right_minimum, available - left_minimum))
        right = max(right_minimum, available - left)
        splitter.setSizes([left, right])

    def _apply_initial_workspace_geometry(self) -> None:
        # Resolve the actual native monitor before the decorative window is shown.
        # Creating the hidden native handle does not show the scenarios.
        self.winId()
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        self.setScreen(screen)
        area = screen.availableGeometry()
        margin = max(24, round(screen.logicalDotsPerInch() / 2.54))
        width = max(self.minimumWidth(), area.width() - margin * 2)
        height = max(self.minimumHeight(), area.height() - margin * 2)
        # Screen geometry and QWidget sizes both use Qt logical coordinates.
        # The normal starting size remains the minimum after maximization.
        self.setMinimumSize(width, height)
        self.setGeometry(QRect(area.x() + margin, area.y() + margin, width, height))

    @staticmethod
    def _format_run_time(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return "Noch nie"
        try:
            parsed = datetime.fromisoformat(text)
            return parsed.strftime("%d.%m.%Y %H:%M:%S")
        except ValueError:
            return text

    def _selected_scenario_id(self) -> str:
        if not self.current_scenario:
            return ""
        return str(self.current_scenario.get("id", ""))

    def _selected_scenario_workers(self) -> int:
        scenario = self.current_scenario or {}
        options = scenario.get("options", {}) if isinstance(scenario, dict) else {}
        return normalise_parallel_workers((options or {}).get("parallel_workers", 1))

    def _update_tab_accent(self) -> None:
        if not hasattr(self, "tabs"):
            return
        bar = self.tabs.tabBar()
        if isinstance(bar, MainTabBar):
            bar.setAccentColor(scenario_core_accent(self._selected_scenario_workers()))

    def _scenario_worker(self, scenario_id: str) -> ScenarioWorker | None:
        return self.workers.get(scenario_id)

    def _execution_state(self, scenario_id: str) -> dict[str, Any] | None:
        return self.execution_states.get(scenario_id)

    def _set_execution_status(self, scenario_id: str, text: str) -> None:
        state = self.execution_states.setdefault(scenario_id, {})
        state["status_text"] = text
        self._update_scenario_card(scenario_id)

    @staticmethod
    def _median_duration(values: list[float]) -> float | None:
        cleaned = sorted(float(value) for value in values if float(value) > 0)
        if not cleaned:
            return None
        middle = len(cleaned) // 2
        if len(cleaned) % 2:
            return cleaned[middle]
        return (cleaned[middle - 1] + cleaned[middle]) / 2.0

    def _eta_history(self, scenario_id: str) -> tuple[dict[str, float], dict[str, float]]:
        by_step: dict[str, list[float]] = {}
        by_type: dict[str, list[float]] = {}
        for run in self.repository.list_runs(scenario_id, limit=12):
            if str(run.get("status", "")) not in {"success", "warning"}:
                continue
            for record in run.get("steps", []) or []:
                try:
                    duration = float(record.get("duration_seconds") or 0)
                except (TypeError, ValueError):
                    continue
                if duration <= 0:
                    continue
                step_id = str(record.get("step_id", ""))
                step_type = str(record.get("type", ""))
                if step_id:
                    by_step.setdefault(step_id, []).append(duration)
                if step_type:
                    by_type.setdefault(step_type, []).append(duration)

        step_estimates = {
            key: value
            for key, samples in by_step.items()
            if (value := self._median_duration(samples)) is not None
        }
        type_estimates = {
            key: value
            for key, samples in by_type.items()
            if (value := self._median_duration(samples)) is not None
        }
        return step_estimates, type_estimates

    @staticmethod
    def _format_eta(seconds: float | None) -> str:
        if seconds is None:
            return "Restzeit: wird ermittelt…"
        value = max(5, int(round(float(seconds) / 5.0) * 5))
        hours, remainder = divmod(value, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"Restzeit: ca. {hours} Std. {minutes} Min."
        if minutes:
            return f"Restzeit: ca. {minutes} Min. {secs} Sek."
        return f"Restzeit: ca. {secs} Sek."

    def _estimate_remaining_seconds(self, state: dict[str, Any]) -> float | None:
        if state.get("mode") != "run" or bool(state.get("completed")):
            return None
        snapshot = state.get("snapshot", {}) or {}
        steps = list(snapshot.get("steps", []) or [])
        if not steps:
            return None
        try:
            current_index = int(state.get("current_step_index", -1))
        except (TypeError, ValueError):
            current_index = -1
        if current_index < 0 or current_index >= len(steps):
            return None

        now_mono = time.monotonic()
        step_started = state.get("eta_current_step_started_monotonic")
        step_elapsed = max(0.0, now_mono - float(step_started)) if step_started is not None else 0.0
        step_estimates = state.get("eta_step_estimates", {}) or {}
        type_estimates = state.get("eta_type_estimates", {}) or {}
        actual_durations = state.get("eta_actual_durations", {}) or {}

        def historical_for(index: int) -> float | None:
            step = steps[index]
            step_id = str(step.get("id", ""))
            step_type = str(step.get("type", ""))
            value = step_estimates.get(step_id)
            if value is None:
                value = type_estimates.get(step_type)
            try:
                return float(value) if value is not None and float(value) > 0 else None
            except (TypeError, ValueError):
                return None

        current = max(0, int(state.get("eta_task_current", 0) or 0))
        total = max(0, int(state.get("eta_task_total", 0) or 0))
        step = steps[current_index]
        step_type = str(step.get("type", ""))
        step_status = str((state.get("step_statuses", {}) or {}).get(str(step.get("id", "")), ""))
        current_done = step_status in {"success", "warning"}
        if not current_done and (
            step_status in {"error", "cancelled"}
            or (total > 0 and current >= total)
            or bool(state.get("eta_progress_unquantified", False))
        ):
            # A file counter covers its current phase, not the remaining task.
            # Finalizing a table can continue after the last source was read.
            state["eta_smoothed_seconds"] = None
            return None
        if (
            not current_done
            and step_type == "pdf_barcode_scan"
            and total > 0
            and current < barcode_eta_sample_size(total)
        ):
            # The first few PDF files can be drastically unlike the rest.
            # Show "wird ermittelt" rather than extrapolating 1/993 to 179 h.
            state["eta_smoothed_seconds"] = None
            return None
        phase_started = state.get("eta_progress_phase_started_monotonic")
        phase_elapsed = max(0.0, now_mono - float(phase_started)) if phase_started is not None else step_elapsed
        phase_reset = bool(state.get("eta_progress_phase_reset", False))
        if not current_done and step_type == "ocr_text_search" and current > 0 and phase_started is not None:
            last_completion = state.get("eta_ocr_last_completion_monotonic")
            if last_completion is not None:
                sampled_seconds_per_unit = max(0.0, float(last_completion) - float(phase_started)) / current
                if now_mono - float(last_completion) > max(15.0, 3 * sampled_seconds_per_unit):
                    # A long outlier can invalidate a rate measured on short pages or files.
                    state["eta_smoothed_seconds"] = None
                    return None
        # OCR workloads can differ by pages, engines and selected checks even
        # for the same task. Use the measured progress of the current phase.
        history_remaining = None
        if not current_done and not phase_reset and step_type != "ocr_text_search":
            historical = historical_for(current_index)
            if historical is not None and historical > step_elapsed:
                history_remaining = historical - step_elapsed
        current_remaining: float | None = 0.0 if current_done else None
        if not current_done and total > 0 and current > 0 and phase_elapsed >= 2.0:
            fraction = min(1.0, current / max(1, total))
            if fraction >= 0.005:
                projected_total = phase_elapsed / fraction
                progress_remaining = max(0.0, projected_total - phase_elapsed)
                if history_remaining is not None and fraction < 0.20:
                    progress_weight = max(0.15, min(1.0, fraction / 0.20))
                    current_remaining = (
                        progress_remaining * progress_weight
                        + history_remaining * (1.0 - progress_weight)
                    )
                else:
                    current_remaining = progress_remaining
        if current_remaining is None:
            current_remaining = history_remaining

        reference_values: list[float] = []
        for value in step_estimates.values():
            try:
                if float(value) > 0:
                    reference_values.append(float(value))
            except (TypeError, ValueError):
                pass
        for value in actual_durations.values():
            try:
                if float(value) > 0:
                    reference_values.append(float(value))
            except (TypeError, ValueError):
                pass
        fallback = self._median_duration(reference_values)

        future_remaining = 0.0
        unknown_future = False
        for index in range(current_index + 1, len(steps)):
            estimate = historical_for(index)
            if estimate is None:
                estimate = fallback
            if estimate is None:
                unknown_future = True
                continue
            future_remaining += estimate

        if current_remaining is None or unknown_future:
            state["eta_smoothed_seconds"] = None
            return None
        raw = max(0.0, current_remaining + future_remaining)

        previous = state.get("eta_smoothed_seconds")
        if previous is None:
            smoothed = raw
        else:
            try:
                previous_value = max(0.0, float(previous))
            except (TypeError, ValueError):
                previous_value = raw
            alpha = 0.35 if raw < 120 else 0.22
            smoothed = previous_value * (1.0 - alpha) + raw * alpha
        state["eta_smoothed_seconds"] = smoothed
        return smoothed

    def _eta_text(self, state: dict[str, Any]) -> str:
        return self._format_eta(self._estimate_remaining_seconds(state))

    def _update_card_progress(self, card: ScenarioCard, state: dict[str, Any], *, running: bool) -> None:
        active = running and not bool(state.get("completed"))
        if active and state.get("mode") == "run":
            card.last_run_label.setText(self._eta_text(state))
        card.update_execution_progress(state, running=active)

    def _refresh_running_eta_labels(self) -> None:
        for scenario_id, state in list(self.execution_states.items()):
            if state.get("mode") != "run" or bool(state.get("completed")):
                continue
            worker = self._scenario_worker(scenario_id)
            if worker is None:
                continue
            card = self._scenario_cards.get(scenario_id)
            if card is None:
                continue
            if state.get("_pending_ocr_progress_ui_update"):
                now = time.monotonic()
                if now - float(state.get("_last_task_progress_ui_update", 0.0)) >= TASK_PROGRESS_UI_INTERVAL:
                    state.pop("_pending_ocr_progress_ui_update", None)
                    state["_last_task_progress_ui_update"] = now
                    self._update_card_progress(card, state, running=True)
                    continue
            card.last_run_label.setText(self._eta_text(state))

    def _scenario_status(self, scenario_id: str, latest: dict[str, Any] | None) -> str:
        worker = self._scenario_worker(scenario_id)
        state = self._execution_state(scenario_id) or {}
        if worker is not None and not bool(state.get("completed")) and not worker.isFinished():
            return "Vorschau" if state.get("mode") == "preview" else "Wird ausgeführt"
        # The completion signal is authoritative even if a late exception left
        # the JSON run record on its initial 'running' value.
        completed_status = str(state.get("final_status") or "") if state.get("completed") else ""
        if completed_status in TERMINAL_RUN_STATUSES and state.get("mode") == "run":
            if not latest or str(latest.get("id", "")) == str(state.get("run_id", "")) or str(latest.get("status", "")) == "running":
                return STATUS_LABELS[completed_status]
        if latest:
            persisted_status = str(latest.get("status", "")).strip().lower()
            # A running state in the history without an actual worker is a
            # stale/interrupted run, never a running scenario card.
            if persisted_status == "running":
                return STATUS_LABELS["error"]
            return STATUS_LABELS.get(persisted_status, persisted_status or "Unbekannt")
        return "Noch nicht ausgeführt"

    def _scenario_card_values(
        self,
        scenario: dict[str, Any],
        latest: dict[str, Any] | None,
    ) -> tuple[str, str, str, bool, bool, bool, bool]:
        scenario_id = str(scenario.get("id", ""))
        worker = self._scenario_worker(scenario_id)
        state = self._execution_state(scenario_id) or {}
        is_running = worker is not None
        if is_running and not bool(state.get("completed")) and state.get("mode") == "run" and state.get("started_at"):
            last_run = self._format_run_time(state.get("started_at"))
        else:
            last_run = self._format_run_time((latest or {}).get("started_at"))
        status = self._scenario_status(scenario_id, latest)
        locked = bool(scenario.get("locked", False))
        editable = not is_running and not locked
        # An empty scenario is not a failed run. Keep the Play button disabled
        # until its first task has been added.
        steps = scenario.get("steps", [])
        can_start = not is_running and not (isinstance(steps, list) and not steps)
        can_stop = bool(worker is not None and worker.isRunning())
        return str(scenario.get("name", "Ohne Namen")), last_run, status, editable, locked, can_start, can_stop

    def _scenario_grid_column_count(self) -> int:
        viewport_width = self.scenario_scroll.viewport().width() if hasattr(self, "scenario_scroll") else 0
        margins = self.scenario_grid.contentsMargins()
        usable_width = max(1, viewport_width - margins.left() - margins.right())
        return max(1, (usable_width + SCENARIO_GRID_SPACING) // (SCENARIO_CARD_WIDTH + SCENARIO_GRID_SPACING))

    def _sort_scenario_tiles(self) -> None:
        """Keep favorite, regular and archived cards in three alphabetical groups."""
        cards = sorted(
            self._scenario_cards.values(),
            key=lambda card: (
                0 if card.is_favorite else 2 if card.is_archived else 1,
                card.search_name.casefold(), card.scenario_id,
            ),
        )
        other_tiles = [tile for tile in self._scenario_tiles if not isinstance(tile, ScenarioCard)]
        self._scenario_tiles = [
            *(card for card in cards if not card.is_archived),
            *other_tiles,
            *(card for card in cards if card.is_archived),
        ]

    def _relayout_scenario_grid(self) -> None:
        if not hasattr(self, "_scenario_tiles") or not self._scenario_tiles:
            return
        columns = self._scenario_grid_column_count()
        previous_columns = max(1, int(getattr(self, "_scenario_grid_columns", 1)))
        for tile in self._scenario_tiles:
            self.scenario_grid.removeWidget(tile)
        self.scenario_grid.removeWidget(self._favorites_separator)
        self._favorites_separator.hide()
        self.scenario_grid.removeWidget(self._archive_separator)
        self._archive_separator.hide()
        for column in range(max(previous_columns, columns)):
            # The last card column absorbs unused viewport width while cards
            # remain left-aligned at their fixed width.
            self.scenario_grid.setColumnStretch(column, 1 if column == columns - 1 else 0)
            self.scenario_grid.setColumnMinimumWidth(
                column,
                SCENARIO_CARD_WIDTH if column < columns else 0,
            )

        visible_favorites = [
            tile for tile in self._scenario_tiles
            if isinstance(tile, ScenarioCard) and tile.is_favorite and not tile.isHidden()
        ]
        regular_cards = [
            tile for tile in self._scenario_tiles
            if isinstance(tile, ScenarioCard) and not tile.is_favorite and not tile.is_archived and not tile.isHidden()
        ]
        visible_archived = [
            tile for tile in self._scenario_tiles
            if isinstance(tile, ScenarioCard) and tile.is_archived and not tile.isHidden()
        ]
        other_tiles = [*regular_cards, *[
            tile for tile in self._scenario_tiles
            if not isinstance(tile, ScenarioCard) and not tile.isHidden()
        ]]
        has_regular_cards = bool(regular_cards)
        visible_columns = min(columns, max(len(visible_favorites), len(other_tiles), len(visible_archived)))
        card_span = (visible_columns * SCENARIO_CARD_WIDTH
                     + max(0, visible_columns - 1) * SCENARIO_GRID_SPACING)
        row = 0
        column = 0
        for tile in visible_favorites:
            # Keep fixed-size cards at the left of a stretched column.
            self.scenario_grid.addWidget(tile, row, column, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            column += 1
            if column >= columns:
                row, column = row + 1, 0
        if visible_favorites and has_regular_cards:
            if column:
                row, column = row + 1, 0
            # Leave the same page inset before the scrollbar. At a tight
            # wrap boundary the line must still cover the final card.
            self._favorites_separator.set_card_span(card_span)
            self.scenario_grid.addWidget(self._favorites_separator, row, 0, 1, columns)
            self._favorites_separator.show()
            row += 1
        for tile in other_tiles:
            # Keep fixed-size cards at the left of a stretched column.
            self.scenario_grid.addWidget(tile, row, column, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            column += 1
            if column >= columns:
                row, column = row + 1, 0
        if visible_archived:
            if column:
                row, column = row + 1, 0
            if visible_favorites or has_regular_cards:
                self._archive_separator.set_card_span(card_span)
                self.scenario_grid.addWidget(self._archive_separator, row, 0, 1, columns)
                self._archive_separator.show()
                row += 1
            for tile in visible_archived:
                self.scenario_grid.addWidget(tile, row, column, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                column += 1
                if column >= columns:
                    row, column = row + 1, 0
        self._scenario_grid_columns = columns

    def _apply_scenario_search(self, text: str = "") -> None:
        """Фильтрует карточки сценариев по имени без изменения текущего выбора."""
        query = str(text or "").strip().casefold()
        for card in self._scenario_cards.values():
            name = str(getattr(card, "search_name", "") or "").casefold()
            card.setVisible(not query or query in name)
        # Кнопка создания сценария остаётся доступной независимо от фильтра.
        for tile in self._scenario_tiles:
            if not isinstance(tile, ScenarioCard):
                tile.setVisible(True)
        self._relayout_scenario_grid()

    def _clear_scenario_grid(self) -> None:
        while self.scenario_grid.count():
            item = self.scenario_grid.takeAt(0)
            widget = item.widget()
            if widget is self._favorites_separator or widget is self._archive_separator:
                widget.hide()
            elif widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._favorites_separator.hide()
        self._archive_separator.hide()

        previous_columns = max(1, int(getattr(self, "_scenario_grid_columns", 1)))
        for column in range(previous_columns):
            self.scenario_grid.setColumnStretch(column, 0)
            self.scenario_grid.setColumnMinimumWidth(column, 0)
        self._scenario_grid_columns = 1

        self._scenario_cards.clear()
        self._scenario_add_buttons.clear()
        self._scenario_tiles.clear()

    def _add_empty_create_scenario_button(self) -> None:
        button = QToolButton(self.scenario_grid_host)
        configure_round_add_button(button, 52)
        button.clicked.connect(self.create_scenario)
        self.scenario_grid.addWidget(button, 0, 0, Qt.AlignmentFlag.AlignCenter)
        self._scenario_add_buttons.append(button)

    def _add_create_scenario_tile(self, index: int) -> None:
        wrapper = QFrame(self.scenario_grid_host)
        wrapper.setFrameShape(QFrame.Shape.StyledPanel)
        wrapper.setFixedSize(SCENARIO_CARD_WIDTH, SCENARIO_CARD_HEIGHT)
        wrapper.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        row_layout = QHBoxLayout(wrapper)
        row_layout.setContentsMargins(8, 8, 8, 8)
        row_layout.addStretch(1)
        button = QToolButton(wrapper)
        configure_round_add_button(button)
        button.clicked.connect(self.create_scenario)
        row_layout.addWidget(button)
        row_layout.addStretch(1)
        self._scenario_tiles.append(wrapper)
        self._scenario_add_buttons.append(button)

    def _add_scenario_card(self, scenario: dict[str, Any], latest: dict[str, Any] | None, index: int) -> None:
        scenario_id = str(scenario.get("id", ""))
        name, last_run, status, editable, locked, can_start, can_stop = self._scenario_card_values(scenario, latest)
        card = ScenarioCard(
            scenario_id,
            name,
            last_run,
            status,
            editable=editable,
            locked=locked,
            can_start=can_start,
            can_stop=can_stop,
            parallel_workers=normalise_parallel_workers((scenario.get("options", {}) or {}).get("parallel_workers", 1)),
            parent=self.scenario_grid_host,
        )
        running = self._scenario_worker(scenario_id) is not None
        state = self._execution_state(scenario_id) or {}
        if running and not bool(state.get("completed")) and state.get("mode") == "run":
            card.last_run_label.setText(self._eta_text(state))
        card.update_execution_progress(state, running=running and not bool(state.get("completed")))
        card.set_ready_unseen(self.repository.ready_report_is_unseen(scenario_id, latest))
        card.set_organization(self.repository.scenario_organization(scenario_id))
        card.favorite_requested.connect(self.toggle_scenario_favorite_by_id)
        card.archive_requested.connect(self.toggle_scenario_archive_by_id)
        card.selected.connect(self._select_scenario_by_id)
        card.start_requested.connect(self.run_scenario_by_id)
        card.stop_requested.connect(self.stop_execution_by_id)
        card.open_requested.connect(self.open_scenario_folder_by_id)
        card.copy_requested.connect(self.duplicate_scenario_by_id)
        card.edit_requested.connect(self.edit_scenario_by_id)
        card.delete_requested.connect(self.delete_scenario_by_id)
        card.lock_requested.connect(self.toggle_scenario_lock_by_id)
        card.parallel_workers_changed.connect(self.set_scenario_parallel_workers)
        self._scenario_tiles.append(card)
        self._scenario_cards[scenario_id] = card

    def toggle_scenario_favorite_by_id(self, scenario_id: str) -> None:
        """Reorder the existing cards without resetting previews or running workers."""
        card = self._scenario_cards.get(str(scenario_id or ""))
        if card is None:
            return
        desired = "regular" if card.is_favorite else "favorite"
        previous = "favorite" if card.is_favorite else "archive" if card.is_archived else "regular"
        try:
            self.repository.set_scenario_organization(scenario_id, desired)
        except (OSError, ValueError) as exc:
            try:
                stored = self.repository.scenario_organization(scenario_id)
            except (OSError, ValueError):
                stored = previous
            card.set_organization(stored)
            self._sort_scenario_tiles()
            self._apply_scenario_search(self.scenario_search.text())
            QMessageBox.warning(self, "Favoriten", f"Favorit konnte nicht gespeichert werden: {exc}")
            return
        card.set_organization(desired)
        self._sort_scenario_tiles()
        self._apply_scenario_search(self.scenario_search.text())

    def toggle_scenario_archive_by_id(self, scenario_id: str) -> None:
        """Archive or restore a card without changing the scenario or its execution."""
        card = self._scenario_cards.get(str(scenario_id or ""))
        if card is None:
            return
        desired = "regular" if card.is_archived else "archive"
        previous = "favorite" if card.is_favorite else "archive" if card.is_archived else "regular"
        try:
            self.repository.set_scenario_organization(scenario_id, desired)
        except (OSError, ValueError) as exc:
            try:
                stored = self.repository.scenario_organization(scenario_id)
            except (OSError, ValueError):
                stored = previous
            card.set_organization(stored)
            self._sort_scenario_tiles()
            self._apply_scenario_search(self.scenario_search.text())
            QMessageBox.warning(self, "Archiv", f"Archivzuordnung konnte nicht gespeichert werden: {exc}")
            return
        card.set_organization(desired)
        self._sort_scenario_tiles()
        self._apply_scenario_search(self.scenario_search.text())

    def set_scenario_parallel_workers(self, scenario_id: str, workers: int) -> None:
        scenario_id = str(scenario_id or "")
        if not scenario_id or self._scenario_worker(scenario_id) is not None:
            return
        scenario = self._load_scenario_with_warning(scenario_id)
        if not scenario:
            current = self.current_scenario or {}
            card = self._scenario_cards.get(scenario_id)
            if card is not None and str(current.get("id", "")) == scenario_id:
                card.set_parallel_workers(
                    normalise_parallel_workers((current.get("options", {}) or {}).get("parallel_workers", 3)),
                    enabled=not bool(current.get("locked", False)),
                )
            return
        if bool(scenario.get("locked", False)):
            self._update_scenario_card(scenario_id)
            return
        value = normalise_parallel_workers(workers)
        options = scenario.setdefault("options", {})
        if int(options.get("parallel_workers", 1) or 1) == value:
            return
        options["parallel_workers"] = value
        if not self._save_scenario_with_warning(scenario):
            return
        if self.current_scenario and str(self.current_scenario.get("id", "")) == scenario_id:
            self.current_scenario = scenario
            self._update_tab_accent()
        self._update_scenario_card(scenario_id)

    def _update_constructor_tab_title(self, scenario: dict[str, Any] | None = None) -> None:
        selected = scenario if scenario is not None else self.current_scenario
        title = "Szenario"
        if selected:
            name = str(selected.get("name", "")).strip() or "Ohne Namen"
            title = f"Szenario: {name}"
        if hasattr(self, "tabs") and hasattr(self, "constructor_tab"):
            index = self.tabs.indexOf(self.constructor_tab)
            if index >= 0:
                self.tabs.setTabText(index, title)

    def _select_scenario_by_id(self, scenario_id: str) -> None:
        scenario_id = str(scenario_id or "")
        if not scenario_id:
            return
        scenario = self._load_scenario_with_warning(scenario_id)
        if not scenario:
            return
        try:
            latest = self.repository.latest_run(scenario_id)
            self.repository.mark_ready_report_viewed(scenario_id, latest)
        except (OSError, ValueError) as exc:
            log_ignored_exception("Szenario konnte nicht geöffnet werden", exc)
            QMessageBox.warning(
                self, "Szenario öffnen",
                "Das Szenario konnte nicht geöffnet werden. "
                "Bitte prüfen Sie die Datei und die Zugriffsrechte.\n\n" + str(exc),
            )
            return
        card = self._scenario_cards.get(scenario_id)
        if card is not None:
            card.set_ready_unseen(False)
        self.current_scenario = scenario
        self._update_scenario_card_selection(scenario_id)
        self._update_tab_accent()
        self._display_current_scenario()

    def _update_scenario_card_selection(self, selected_id: str = "") -> None:
        current_id = selected_id or self._selected_scenario_id()
        for scenario_id, card in self._scenario_cards.items():
            card.set_selected(scenario_id == current_id)

    def _update_scenario_card(self, scenario_id: str) -> None:
        if not scenario_id:
            return
        try:
            scenario = self.repository.get_scenario(scenario_id)
        except (OSError, ValueError) as exc:
            log_ignored_exception("Szenariokarte konnte nicht aktualisiert werden", exc)
            card = self._scenario_cards.get(scenario_id)
            if card is not None:
                card.status_label.setText("Status: Datei nicht verfügbar")
            return
        if not scenario:
            return
        latest = self.repository.latest_run(scenario_id)
        card = self._scenario_cards.get(scenario_id)
        if card is not None:
            name, last_run, status, editable, locked, can_start, can_stop = self._scenario_card_values(scenario, latest)
            card.update_content(
                name,
                last_run,
                status,
                editable=editable,
                locked=locked,
                can_start=can_start,
                can_stop=can_stop,
            )
            card.set_parallel_workers(
                normalise_parallel_workers((scenario.get("options", {}) or {}).get("parallel_workers", 1)),
                enabled=editable and not can_stop,
            )
            running = self._scenario_worker(scenario_id) is not None
            state = self._execution_state(scenario_id) or {}
            self._update_card_progress(card, state, running=running)
            card.set_ready_unseen(self.repository.ready_report_is_unseen(scenario_id, latest))
            if hasattr(self, "scenario_search"):
                self._apply_scenario_search(self.scenario_search.text())
        if self.current_scenario and str(self.current_scenario.get("id", "")) == scenario_id:
            self._update_constructor_tab_title(scenario)
            status = self._scenario_status(scenario_id, latest)
            state = self._execution_state(scenario_id) or {}
            if self._scenario_worker(scenario_id) is not None and not bool(state.get("completed")) and state.get("started_at"):
                self.last_run_label.setText(
                    f"Aktuelle Ausführung: {self._format_run_time(state.get('started_at'))} - {status}"
                )
            elif latest:
                self.last_run_label.setText(
                    f"Letzte Ausführung: {self._format_run_time(latest.get('started_at'))} - {status}"
                )
            else:
                self.last_run_label.setText(f"Aktueller Status: {status}")

    def _scenario_scroll_state(self, anchor_id: str = "") -> tuple[int, int | None]:
        """Возвращает положение прокрутки и координату Y нажатой карточки в области просмотра."""
        if not hasattr(self, "scenario_scroll"):
            return 0, None
        scrollbar = self.scenario_scroll.verticalScrollBar()
        scroll_value = int(scrollbar.value())
        card = self._scenario_cards.get(str(anchor_id or ""))
        if card is None or card.isHidden():
            return scroll_value, None
        return scroll_value, int(card.y() - scroll_value)

    def _restore_scenario_scroll_state(
        self,
        anchor_id: str,
        scroll_value: int,
        anchor_viewport_y: int | None,
    ) -> None:
        """Восстанавливает прокрутку после перестроения сетки сценариев.

        Если нажатая карточка всё ещё существует, она остаётся на той же вертикальной
        позиции в области просмотра. Иначе сохраняется прежнее абсолютное значение прокрутки.
        """
        def restore() -> None:
            if not hasattr(self, "scenario_scroll"):
                return
            self.scenario_grid.activate()
            self.scenario_grid_host.adjustSize()
            scrollbar = self.scenario_scroll.verticalScrollBar()
            card = self._scenario_cards.get(str(anchor_id or ""))
            if card is not None and not card.isHidden() and anchor_viewport_y is not None:
                scrollbar.setValue(int(card.y() - anchor_viewport_y))
            else:
                scrollbar.setValue(int(scroll_value))

        # Выполняем восстановление сразу и повторно после того, как Qt применит
        # перестроенную компоновку и пересчитает диапазон полосы прокрутки.
        restore()
        QTimer.singleShot(0, restore)

    def refresh_scenarios(
        self,
        select_id: str | None = None,
        *,
        scroll_anchor_id: str | None = None,
    ) -> None:
        if select_id is None and self.current_scenario:
            select_id = str(self.current_scenario.get("id", ""))
        if scroll_anchor_id is None:
            scroll_anchor_id = str(select_id or self._selected_scenario_id() or "")
        scroll_value, anchor_viewport_y = self._scenario_scroll_state(scroll_anchor_id)
        self._clear_scenario_grid()
        scenarios = sorted(self.repository.list_scenarios(), key=lambda item: (str(item.get("name", "")).casefold(), str(item.get("id", ""))))
        if not scenarios:
            self.current_scenario = None
            self._update_constructor_tab_title(None)
            self.last_run_label.setText("")
            self.step_chain.clear()
            self.preview_panel.clear()
            self.history_table.setRowCount(0)
            self.terminal_tab.clear_display()
            self._terminal_manual_scenario_id = ""
            self._terminal_manual_run_id = ""
            self.scenario_grid.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._add_empty_create_scenario_button()
            self._set_scenario_controls(False)
            return

        self.scenario_grid.setAlignment(Qt.AlignmentFlag.AlignTop)

        target_id = ""
        valid_ids = {str(item.get("id", "")) for item in scenarios}
        if select_id and str(select_id) in valid_ids:
            target_id = str(select_id)
        elif self.current_scenario and str(self.current_scenario.get("id", "")) in valid_ids:
            target_id = str(self.current_scenario.get("id", ""))
        else:
            target_id = str(scenarios[0].get("id", ""))

        for index, scenario in enumerate(scenarios):
            scenario_id = str(scenario.get("id", ""))
            latest = self.repository.latest_run(scenario_id)
            self.repository.ensure_ready_report_view_baseline(scenario_id, latest)
            self._add_scenario_card(scenario, latest, index)
        self._add_create_scenario_tile(len(scenarios))
        self._sort_scenario_tiles()
        self._relayout_scenario_grid()
        self._apply_scenario_search(self.scenario_search.text())

        self.current_scenario = self.repository.get_scenario(target_id)
        self._update_scenario_card_selection(target_id)
        self._update_tab_accent()
        self._display_current_scenario()
        self._restore_scenario_scroll_state(
            scroll_anchor_id,
            scroll_value,
            anchor_viewport_y,
        )

    def _display_current_scenario(self) -> None:
        self._update_tab_accent()
        if not self.current_scenario:
            self._update_constructor_tab_title(None)
            self._update_constructor_lock_watermark()
            self._set_scenario_controls(False)
            return
        scenario_id = str(self.current_scenario.get("id", ""))
        self._update_constructor_tab_title(self.current_scenario)
        latest = self.repository.latest_run(scenario_id)
        status = self._scenario_status(scenario_id, latest)
        if latest:
            self.last_run_label.setText(
                f"Letzte Ausführung: {self._format_run_time(latest.get('started_at'))} - {status}"
            )
        elif self._scenario_worker(scenario_id) is not None:
            self.last_run_label.setText(f"Aktueller Status: {status}")
        else:
            self.last_run_label.setText("Das Szenario wurde noch nicht ausgeführt")
        self._set_scenario_controls(True)
        self.refresh_steps()
        self._refresh_visible_history()
        self._terminal_manual_scenario_id = ""
        self._terminal_manual_run_id = ""
        self._show_current_scenario_terminal()
        self._update_constructor_lock_watermark()

    def _show_current_scenario_terminal(self) -> None:
        if not self.current_scenario:
            self.terminal_tab.clear_display()
            return
        scenario_id = str(self.current_scenario.get("id", ""))
        if not scenario_id:
            self.terminal_tab.clear_display()
            return
        latest = self.repository.latest_run(scenario_id)
        if not latest:
            self.terminal_tab.clear_display()
            return
        run = self._run_with_live_state(latest)
        self.terminal_tab.show_run_details(run, STATUS_LABELS, current_scenario=True)

    def _update_constructor_lock_watermark(self) -> None:
        watermark = getattr(self, "constructor_lock_watermark", None)
        tab = getattr(self, "constructor_tab", None)
        if watermark is None or tab is None:
            return
        watermark.setGeometry(tab.rect())
        locked = bool((self.current_scenario or {}).get("locked", False))
        running = self._current_scenario_is_running()
        if running:
            watermark.setText("SZENARIO WIRD AUSGEFÜHRT")
        else:
            watermark.setText("SZENARIO GESPERRT")
        visible = locked or running
        watermark.setVisible(visible)
        if visible:
            watermark.raise_()
            watermark.update()

    def _current_scenario_is_running(self) -> bool:
        scenario_id = self._selected_scenario_id()
        return bool(scenario_id and self._scenario_worker(scenario_id) is not None)

    def _set_scenario_controls(self, enabled: bool) -> None:
        has_scenario = bool(enabled and self.current_scenario)
        if hasattr(self, "tabs"):
            for widget in (
                getattr(self, "constructor_tab", None),
                getattr(self, "history_tab", None),
            ):
                if widget is not None:
                    index = self.tabs.indexOf(widget)
                    if index >= 0:
                        self.tabs.setTabEnabled(index, has_scenario)
            if not has_scenario and getattr(self, "scenarios_tab", None) is not None:
                self.tabs.setCurrentWidget(self.scenarios_tab)

        for scenario_id in list(getattr(self, "_scenario_cards", {})):
            self._update_scenario_card(scenario_id)
        if hasattr(self, "step_chain"):
            self.refresh_steps()

    def create_scenario(self) -> None:
        if self._step_editor_active:
            return
        dialog = NameDialog("Szenarioerstellung", parent=self)
        if dialog.exec():
            try:
                scenario = self.repository.create_scenario(self._unique_scenario_name(dialog.value()))
            except (OSError, ValueError) as exc:
                self._show_scenario_save_error(exc)
                return
            self.refresh_scenarios(scenario["id"])

    def _unique_scenario_name(self, base: str, exclude_id: str = "") -> str:
        existing_names = [
            str(item.get("name", ""))
            for item in self.repository.list_scenarios()
            if str(item.get("id", "")) != exclude_id
        ]
        return unique_scenario_name(base, existing_names)

    def _scenario_can_be_changed(self, scenario_id: str) -> bool:
        if self._scenario_worker(scenario_id) is not None:
            QMessageBox.information(
                self,
                "Szenarioausführung",
                'Das laufende Szenario kann bis zum Abschluss nicht geändert werden',
            )
            return False
        scenario = self._load_scenario_with_warning(scenario_id)
        if not scenario:
            return False
        if bool(scenario.get("locked", False)):
            QMessageBox.information(
                self,
                "Szenariosperre",
                "Szenario zuerst entsperren, um es zu ändern",
            )
            return False
        return True

    def toggle_scenario_lock_by_id(self, scenario_id: str) -> None:
        if self._scenario_worker(scenario_id) is not None:
            QMessageBox.information(
                self,
                "Szenarioausführung",
                "Die Sperre kann während der Ausführung nicht geändert werden",
            )
            return
        scenario = self._load_scenario_with_warning(scenario_id)
        if not scenario:
            return
        scenario["locked"] = not bool(scenario.get("locked", False))
        if self._save_scenario_with_warning(scenario):
            self.refresh_scenarios(scenario_id)

    def edit_scenario_by_id(self, scenario_id: str) -> None:
        if not self._scenario_can_be_changed(scenario_id):
            return
        scenario = self._load_scenario_with_warning(scenario_id)
        if not scenario:
            return
        dialog = NameDialog("Szenariobearbeitung", scenario.get("name", ""), self)
        if dialog.exec():
            scenario["name"] = self._unique_scenario_name(dialog.value(), scenario_id)
            if self._save_scenario_with_warning(scenario):
                self.refresh_scenarios(scenario_id)

    def duplicate_scenario_by_id(self, scenario_id: str) -> None:
        if not self._scenario_can_be_changed(scenario_id):
            return
        scenario = self._load_scenario_with_warning(scenario_id)
        if not scenario:
            return
        dialog = NameDialog(
            "Szenariokopie",
            f"{scenario.get('name', 'Szenario')} - Kopie",
            self,
        )
        if dialog.exec():
            try:
                duplicate = self.repository.duplicate_scenario(
                    scenario_id,
                    self._unique_scenario_name(dialog.value()),
                )
            except (OSError, ValueError) as exc:
                self._show_scenario_save_error(exc)
                return
            self.refresh_scenarios(duplicate["id"], scroll_anchor_id=scenario_id)

    def delete_scenario_by_id(self, scenario_id: str) -> None:
        if not self._scenario_can_be_changed(scenario_id):
            return
        scenario = self.repository.get_scenario(scenario_id)
        if not scenario:
            return
        answer = QMessageBox.question(
            self,
            "Szenariolöschung",
            f"Szenario '{scenario.get('name', 'Ohne Namen')}' einschließlich Verlauf, Cache und Ergebnissen löschen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            # Release our own preview handles before probing files that Excel
            # or another process may still have open. A sharing violation must
            # not escape a Qt slot and trigger the global emergency shutdown.
            self._clear_preview_results(scenario_id)
            if self.current_scenario and str(self.current_scenario.get("id", "")) == scenario_id:
                self.preview_panel.clear()
            try:
                self.repository.delete_scenario(scenario_id)
            except ScenarioDeletionBlocked as exc:
                QMessageBox.warning(
                    self, "Szenariolöschung",
                    "Das Szenario kann derzeit nicht gelöscht werden, weil eine Datei "
                    "geöffnet oder für das Löschen gesperrt ist.\n\n"
                    "Bitte schließen Sie die betroffenen Excel-Dateien und andere "
                    "geöffnete Dateien. Versuchen Sie anschließend erneut, das "
                    "Szenario zu löschen.\n\n"
                    f"Betroffen: {exc.path}\n\n"
                    "Das Szenario und seine Ergebnisse wurden nicht gelöscht.",
                )
                return
            except OSError as exc:
                QMessageBox.warning(
                    self, "Szenariolöschung",
                    "Das Szenario konnte nicht vollständig gelöscht werden. "
                    "Bitte schließen Sie geöffnete Dateien, prüfen Sie die "
                    "Zugriffsrechte und versuchen Sie es erneut.\n\n"
                    f"Details: {exc}",
                )
                return
            next_select = None
            if self.current_scenario and str(self.current_scenario.get("id", "")) != scenario_id:
                next_select = str(self.current_scenario.get("id", ""))
            self.refresh_scenarios(next_select, scroll_anchor_id=scenario_id)




    def refresh_steps(
        self,
        select_row: int | None = None,
        *,
        scroll_snapshot: tuple[str, int, int | None] | None = None,
    ) -> None:
        steps = self.current_scenario.get("steps", []) if self.current_scenario else []
        scenario_id = self._selected_scenario_id()
        latest = self.repository.latest_run(scenario_id) if scenario_id else None
        latest_by_id = {item.get("step_id"): item for item in (latest or {}).get("steps", [])}
        output_labels: dict[str, str] = {}
        for position, item in enumerate(steps, start=1):
            output = str(item.get("output", "")).strip()
            if output:
                output_labels[output] = f"Schritt {position}: {item.get('name', '-')}"
            settings = item.get("settings", {}) or {}
            if str(item.get("type", "")) == "excel_export":
                for sheet_index, spec in enumerate(excel_passthrough_specs(item), start=1):
                    reference = str(spec.get("output", "")).strip()
                    sheet_name = str(spec.get("sheet_name", "")).strip() or f"Blatt{sheet_index}"
                    if reference:
                        output_labels[reference] = f'Schritt {position}: {item.get("name", "Excel")} - Tabelle "{sheet_name}"'
            if str(item.get("type", "")) == "xml_read":
                rejected = xml_rejected_output(settings)
                if rejected:
                    output_labels[rejected] = f"Schritt {position}: Abgewiesene XML-Dateien"
            for reference, _columns, label in document_outputs(item):
                output_labels[reference] = f"Schritt {position}: {label}"
            if str(item.get("type", "")) == "deduplicate":
                removed = str((settings.get("deduplication", {}) or {}).get("removed_output", "")).strip()
                if removed:
                    output_labels[removed] = f"Schritt {position}: Entfernte Duplikate"
            if str(item.get("type", "")) in {"file_list", "zip_content", "csv_merge"}:
                omitted = excluded_output(settings)
                if omitted:
                    output_labels[omitted] = f"Schritt {position}: Ausgeschlossene Einträge"
            if str(item.get("type", "")) == "convert_data_type":
                rejected = conversion_error_output(settings)
                if rejected:
                    output_labels[rejected] = f"Schritt {position}: Konvertierungsfehler"
            unmatched = str(settings.get("unmatched_output", "")).strip()
            if unmatched:
                output_labels[unmatched] = f"Schritt {position}: Nicht zugeordnete Zeilen"
            right_unmatched = str(settings.get("right_unmatched_output", "")).strip()
            if right_unmatched:
                output_labels[right_unmatched] = f"Schritt {position}: Nicht zugeordnete Zeilen der Hilfstabelle"

        rows_by_id: dict[str, int | None] = {}
        additional_rows_by_id: dict[str, dict[str, int | None]] = {}
        for step in steps:
            step_id = str(step.get("id", ""))
            stored = latest_by_id.get(step_id, {})
            rows_by_id[step_id] = stored.get("rows")
            additional_rows = stored.get("additional_output_rows", {}) or {}
            additional_rows_by_id[step_id] = {
                str(name): value for name, value in additional_rows.items() if str(name).strip()
            }

        selected_id = self.step_chain.selected_step_id()
        if select_row is not None and 0 <= select_row < len(steps):
            selected_id = str(steps[select_row].get("id", ""))
        self.step_chain.set_steps(
            steps,
            rows_by_id=rows_by_id,
            additional_rows_by_id=additional_rows_by_id,
            type_categories=TYPE_CATEGORIES,
            output_labels=output_labels,
            selected_step_id=selected_id,
            scroll_snapshot=scroll_snapshot,
            editable=(
                bool(self.current_scenario)
                and not self._current_scenario_is_running()
                and not bool((self.current_scenario or {}).get("locked", False))
            ),
        )
        if steps:
            self._step_selected(self.step_chain.selected_step_id())
        else:
            self.preview_panel.clear()

    def _available_output_options_before(self, row: int) -> list[dict[str, Any]]:
        if not self.current_scenario:
            return []
        recalculate_scenario_schemas(self.current_scenario)
        options: list[dict[str, Any]] = []
        schema_by_output: dict[str, list[str]] = {}
        scenario_id = str(self.current_scenario.get("id", ""))
        latest = self.repository.latest_run(scenario_id) or {}
        # Legacy scenarios and run records start at revision 1. After an edit,
        # a prerequisite table from a different revision may contain old inputs.
        if str(latest.get("scenario_revision") or 1) != str(self.current_scenario.get("scenario_revision") or 1):
            latest = {}
        checkpoint_database = str(latest.get("pipeline_database", "")).strip()
        records_by_step = {str(item.get("step_id", "")): item for item in latest.get("steps", [])}

        def attach_checkpoint(option: dict[str, Any], step_id: str, output_reference: str, *, primary: bool) -> None:
            record = records_by_step.get(step_id, {}) or {}
            if primary:
                checkpoint_table = str(record.get("checkpoint_table", "")).strip()
            else:
                checkpoint_table = str((record.get("additional_output_checkpoints", {}) or {}).get(output_reference, "")).strip()
            preview = self._cached_preview_result(scenario_id, step_id) or {}
            preview_database = str(preview.get("pipeline_database", "")).strip()
            preview_table = str(preview.get("checkpoint_table", "")).strip() if primary else ""
            # Editor construction must not wait for a network checkpoint. Pass
            # saved references as metadata; the supervised reader probes them.
            if checkpoint_database and checkpoint_table:
                option["checkpoint_database"] = checkpoint_database
                option["checkpoint_table"] = checkpoint_table
                option["checkpoint_limited"] = False
            elif preview_database and preview_table:
                option["checkpoint_database"] = preview_database
                option["checkpoint_table"] = preview_table
                option["checkpoint_limited"] = True
            if not option.get("schema") and option.get("checkpoint_database") and option.get("checkpoint_table"):
                cached_columns = preview.get("columns")
                if not isinstance(cached_columns, (list, tuple)) or not cached_columns:
                    cached_columns = record.get("columns")
                frame = preview.get("preview_frame")
                if (not isinstance(cached_columns, (list, tuple)) or not cached_columns) and frame is not None and hasattr(frame, "columns"):
                    cached_columns = list(frame.columns)
                if isinstance(cached_columns, (list, tuple)):
                    option["schema"] = visible_columns(cached_columns)

        for position, step in enumerate(self.current_scenario.get("steps", [])[:row], start=1):
            step_id = str(step.get("id", ""))
            step_type = str(step.get("type", ""))
            step_name = str(step.get("name", TYPE_LABELS.get(step_type, "Aufgabe")))
            settings = step.get("settings", {}) or {}
            output = str(step.get("output", "")).strip()
            schema = [str(column) for column in step.get("schema", [])]
            step_schemas = output_schemas_for_step(step, schema, schema_by_output)

            if step_type == "excel_export" and output:
                for sheet_index, spec in enumerate(excel_passthrough_specs(step), start=1):
                    output_reference = str(spec.get("output", "")).strip()
                    sheet_name = str(spec.get("sheet_name", "")).strip() or f"Blatt{sheet_index}"
                    option = {
                        "label": f'Aufgabe {position}: {step_name} - Tabelle "{sheet_name}"',
                        "value": output_reference,
                        "schema": list(step_schemas.get(output_reference, [])),
                        "producer_step_id": step_id,
                        "producer_step_type": "excel_export",
                        "output_kind": "excel_sheet",
                        "excel_sheet_name": sheet_name,
                    }
                    attach_checkpoint(option, step_id, output_reference, primary=(sheet_index == 1))
                    options.append(option)
                schema_by_output.update(step_schemas)
                continue

            if output:
                option = {
                    "label": f"Aufgabe {position}: {step_name}",
                    "value": output,
                    "schema": list(step_schemas.get(output, schema)),
                    "producer_step_id": step_id,
                    "producer_step_type": step_type,
                    "output_kind": "primary",
                }
                if step_type == "deduplicate":
                    removed_output = str(((settings.get("deduplication", {}) or {}).get("removed_output", ""))).strip()
                    if removed_output:
                        option["output_group"] = step_id or f"deduplicate_{position}"
                        option["suggested_sheet_name"] = "Bereinigte Daten"
                attach_checkpoint(option, step_id, output, primary=True)
                options.append(option)

            for reference, columns, label in document_outputs(step):
                document_option = {
                    "label": f"Aufgabe {position}: {label}",
                    "value": reference,
                    "schema": list(step_schemas.get(reference, columns)),
                    "producer_step_id": step_id,
                    "producer_step_type": step_type,
                    "output_kind": {
                        "PDF-Anlagen": "pdf_attachments",
                        "Seitenübersicht": "pdf_page_overview",
                        "Seitentext": "ocr_page_text",
                        "Textrand": "ocr_text_margin",
                        "Textausrichtung": "ocr_text_orientation",
                    }[label],
                    "suggested_sheet_name": label,
                }
                attach_checkpoint(document_option, step_id, reference, primary=False)
                options.append(document_option)

            if step_type == "xml_read":
                rejected_xml = xml_rejected_output(settings)
                if rejected_xml:
                    xml_option = {
                        "label": f"Aufgabe {position}: Abgewiesene XML-Dateien",
                        "value": rejected_xml,
                        "schema": list(step_schemas.get(rejected_xml, XML_REJECTED_SCHEMA)),
                        "producer_step_id": step_id,
                        "producer_step_type": "xml_read",
                        "output_kind": "xml_rejected",
                        "suggested_sheet_name": "Abgewiesene XML-Dateien",
                    }
                    attach_checkpoint(xml_option, step_id, rejected_xml, primary=False)
                    options.append(xml_option)

            if step_type == "deduplicate":
                removed = str((settings.get("deduplication", {}) or {}).get("removed_output", "")).strip()
                if removed:
                    removed_option = {
                        "label": f"Aufgabe {position}: Entfernte Duplikate",
                        "value": removed,
                        "schema": list(step_schemas.get(removed, schema)),
                        "producer_step_id": step_id,
                        "producer_step_type": "deduplicate",
                        "output_kind": "removed_duplicates",
                        "output_group": step_id or f"deduplicate_{position}",
                        "suggested_sheet_name": "Entfernte Duplikate",
                    }
                    attach_checkpoint(removed_option, step_id, removed, primary=False)
                    options.append(removed_option)

            omitted = excluded_output(settings) if step_type in {"file_list", "zip_content", "csv_merge"} else ""
            if omitted:
                omitted_option = {
                    "label": f"Aufgabe {position}: Ausgeschlossene Einträge",
                    "value": omitted,
                    "schema": list(step_schemas.get(omitted, EXCLUDED_SCHEMA)),
                    "producer_step_id": step_id,
                    "producer_step_type": step_type,
                    "output_kind": "excluded_entries",
                    "suggested_sheet_name": "Ausgeschlossene Einträge",
                }
                attach_checkpoint(omitted_option, step_id, omitted, primary=False)
                options.append(omitted_option)

            rejected = conversion_error_output(settings) if step_type == "convert_data_type" else ""
            if rejected:
                rejected_option = {
                    "label": f"Aufgabe {position}: Konvertierungsfehler",
                    "value": rejected,
                    "schema": list(step_schemas.get(rejected, [])),
                    "producer_step_id": step_id,
                    "producer_step_type": "convert_data_type",
                    "output_kind": "conversion_errors",
                    "suggested_sheet_name": "Konvertierungsfehler",
                }
                attach_checkpoint(rejected_option, step_id, rejected, primary=False)
                options.append(rejected_option)

            unmatched = str(settings.get("unmatched_output", "")).strip()
            if unmatched:
                unmatched_option = {
                    "label": f"Aufgabe {position}: nicht zugeordnete Zeilen der Haupttabelle",
                    "value": unmatched,
                    "schema": list(step_schemas.get(unmatched, [])),
                    "producer_step_id": step_id,
                    "producer_step_type": "data_join",
                    "output_kind": "unmatched_left",
                }
                attach_checkpoint(unmatched_option, step_id, unmatched, primary=False)
                options.append(unmatched_option)

            right_unmatched = str(settings.get("right_unmatched_output", "")).strip()
            if right_unmatched:
                right_unmatched_option = {
                    "label": f"Aufgabe {position}: nicht zugeordnete Zeilen der Hilfstabelle",
                    "value": right_unmatched,
                    "schema": list(step_schemas.get(right_unmatched, [])),
                    "producer_step_id": step_id,
                    "producer_step_type": "data_join",
                    "output_kind": "unmatched_right",
                }
                attach_checkpoint(right_unmatched_option, step_id, right_unmatched, primary=False)
                options.append(right_unmatched_option)

            schema_by_output.update(step_schemas)
        declared = declared_filter_metadata(self.current_scenario.get("steps", [])[:row])
        for option in options:
            metadata = declared.get(str(option.get("value", "")), {})
            columns = set(option.get("schema", []))
            option["logical_types"] = {
                name: kind for name, kind in metadata.get("logical_types", {}).items() if name in columns
            }
            option["display_formats"] = {
                name: mask for name, mask in metadata.get("display_formats", {}).items() if name in columns
            }
        return options

    def _available_outputs_before(self, row: int) -> list[str]:
        return [str(item["value"]) for item in self._available_output_options_before(row)]

    def _selected_step_row(self) -> int:
        if not self.current_scenario:
            return -1
        selected_id = self.step_chain.selected_step_id()
        for row, step in enumerate(self.current_scenario.get("steps", [])):
            if str(step.get("id", "")) == selected_id:
                return row
        return -1

    def _select_step_id(self, step_id: str) -> None:
        if step_id:
            self.step_chain.select_step(step_id)

    def edit_step_by_id(self, step_id: str) -> None:
        self._select_step_id(step_id)
        self.edit_step()

    def preview_step_by_id(self, step_id: str) -> None:
        self._select_step_id(step_id)
        self.preview_step()

    def duplicate_step_by_id(self, step_id: str) -> None:
        self._select_step_id(step_id)
        self.duplicate_step()

    def delete_step_by_id(self, step_id: str) -> None:
        self._select_step_id(step_id)
        self.delete_step()

    def move_step_by_id(self, step_id: str, direction: int) -> None:
        self._select_step_id(step_id)
        self.move_step(direction)

    def move_step_to_position_by_id(self, step_id: str) -> None:
        """Move the selected task directly to a one-based position via Qt."""
        if self._step_editor_active or not self._can_edit_current_scenario():
            return
        self._select_step_id(step_id)
        row = self._selected_step_row()
        steps = self.current_scenario.get("steps", [])
        if row < 0 or len(steps) < 2:
            return
        position, accepted = TaskPositionDialog(row + 1, len(steps), self).chosen_position()
        if not accepted or position == row + 1:
            return
        target = position - 1
        if not move_step_to_index(steps, row, target):
            QMessageBox.information(
                self,
                "Aufgabenreihenfolge",
                "Eine Aufgabe muss nach allen Aufgaben bleiben, deren Ergebnistabellen sie verwendet.",
            )
            return
        self._save_current_scenario(select_row=target)

    def _step_inputs_text(self, step: dict[str, Any], scenario: dict[str, Any] | None = None) -> str:
        references = [str(value) for value in (step.get("inputs", {}) or {}).values() if str(value).strip()]
        if not references:
            return "Dateisystem"
        scenario_data = scenario or self.current_scenario or {}
        labels: dict[str, str] = {}
        for position, item in enumerate(scenario_data.get("steps", []), start=1):
            output = str(item.get("output", "")).strip()
            if output:
                labels[output] = f"{position}. {item.get('name', 'Aufgabe')}"
        return ", ".join(labels.get(value, value) for value in references)

    def _step_settings_text(self, step: dict[str, Any]) -> str:
        step_type = str(step.get("type", ""))
        settings = step.get("settings", {}) or {}
        parts: list[str] = []
        if step_type in {"file_list", "zip_content", "csv_merge", "xml_read", "pdf_page_count", "pdf_barcode_scan"}:
            directory = str(settings.get("source_directory", "")).strip()
            if directory:
                parts.append(f"Ordner: {directory}")
            if settings.get("recursive"):
                parts.append("mit Unterordnern")
        if step_type in {"csv_load", "excel_load", "mdb_load"}:
            primary = str(settings.get("file", "")).strip()
            if primary:
                parts.append(Path(primary).name)
            if step_type == "csv_load":
                delimiter = "Tabulator" if settings.get("delimiter") in {"\t", "	"} else str(settings.get("delimiter", ";"))
                parts.append(f"Trennzeichen: {delimiter}")
            elif step_type == "excel_load":
                parts.append("Tabellenblätter: alle" if settings.get("all_sheets") else f"Tabellenblatt: {settings.get('sheet') or 'erstes'}")
            elif step_type == "mdb_load":
                parts.append(f"Tabelle: {settings.get('table') or 'nicht ausgewählt'}")
        if step_type == "pdf_barcode_scan":
            enabled = []
            if settings.get("barcode_code39", True): enabled.append("Code 39")
            if settings.get("barcode_code128", True): enabled.append("Code 128")
            if settings.get("barcode_qr", True): enabled.append("QR Code")
            if settings.get("barcode_damaged_code128", False): enabled.append(DAMAGED_BARCODE_LABEL)
            scope = str(settings.get("scan_scope", "first") or "first")
            if scope == "all":
                parts.append("Seiten: alle")
            elif scope == "range":
                start = max(1, int(settings.get("page_start", 1) or 1))
                end = max(start, int(settings.get("page_end", start) or start))
                parts.append(f"Seiten: {start}-{end}")
            else:
                parts.append("Seite: 1")
            parts.append("Codes: " + ", ".join(enabled))
            if settings.get("pdf_limit_page_size", False):
                limit = settings.get("pdf_max_page_kb", BARCODE_PAGE_LIMIT_DEFAULT_KB)
                parts.append(f"Suche auf Seiten bis {limit} KB")
        if step_type == "csv_merge":
            encoding_labels = {
                "utf-8-sig": "UTF-8 mit BOM", "utf-8": "UTF-8",
                "cp1252": "Windows-1252", "cp1251": "Windows-1251", "latin-1": "Latin-1",
                "utf-16": "UTF-16 mit BOM (LE/BE)",
                "utf-16-le": "UTF-16 LE (mit/ohne BOM)",
                "utf-16-be": "UTF-16 BE (mit/ohne BOM)",
            }
            parts.append(f"Kodierung: {encoding_labels.get(str(settings.get('encoding', '')), str(settings.get('encoding', '')))}")
            delimiter = "Tabulator" if settings.get("delimiter") in {"\t", "	"} else str(settings.get("delimiter", ";"))
            parts.append(f"Trennzeichen: {delimiter}")
            structure_mode = str(settings.get("column_structure_mode", "flexible"))
            parts.append("Spaltenstruktur: Flexibel" if structure_mode == "flexible" else "Spaltenstruktur: Streng")
            name_mode = str(settings.get("column_name_comparison", "exact"))
            parts.append(
                "Spaltennamen: exakt"
                if name_mode == "exact"
                else "Spaltennamen: ohne Groß-/Kleinschreibung"
            )
            missing_mode = str(settings.get("missing_value_mode", "empty"))
            missing_labels = {
                "empty": "Fehlende Werte: leer",
                "kein_wert": "Fehlende Werte: kein Wert",
                "unbekannt": "Fehlende Werte: unbekannt",
                "custom": f"Fehlende Werte: {settings.get('missing_value_custom', '')}",
            }
            parts.append(missing_labels.get(missing_mode, "Fehlende Werte: leer"))
        elif step_type == "xml_read":
            parts.append("XML-Felder automatisch: " + str(len(settings.get("discovered_xml_paths", []) or [])))
            parts.append("Strukturprüfung: " + str(settings.get("structure_mode", "strict")))
        elif step_type == "replace_column_values":
            rules = [item for item in (settings.get("rules", []) or []) if isinstance(item, dict)]
            parts.append(f"Ersetzungen: {len(rules)}")
            if rules:
                first = rules[0]
                target = str(first.get("target_column", "")).strip()
                target_text = f" -> Spalte {target}" if target else ""
                mode = "Textstelle" if str(first.get("match_mode", "whole") or "whole") == "substring" else "Gesamter Wert"
                parts.append(f"{mode}: {first.get('column', '')}: {first.get('old_value', '')} -> {first.get('new_value', '')}{target_text}")
        elif step_type == "filter_rows":
            parts.append(f"Bedingungen: {len(settings.get('conditions', []) or [])}")
        elif step_type == "data_join":
            join_labels = {"left": "alle Zeilen der Haupttabelle", "inner": "nur übereinstimmende Zeilen", "right": "alle Zeilen der Hilfstabelle", "outer": "alle Zeilen beider Tabellen"}
            parts.append(f"Verknüpfung: {join_labels.get(str(settings.get('join_type', 'left')), str(settings.get('join_type', 'left')))}")
            parts.append(f"Schlüssel: {len(settings.get('keys', []) or [])}")
        elif step_type == "multi_source_consolidate":
            keys = [item for item in (settings.get("keys", []) or []) if isinstance(item, dict)]
            if keys:
                parts.append(f"Schlüsselzuordnungen: {len(keys)}")
            else:
                parts.append("Schlüssel: nicht festgelegt")
            conflict_labels = {
                "first": "erster nicht leerer Wert",
                "last": "letzter nicht leerer Wert",
                "join_unique": "eindeutige Werte zusammenführen",
                "error": "bei unterschiedlichen Werten stoppen",
            }
            if settings.get("prefix_source_columns", False):
                parts.append("Spalten: nach Datenquelle benannt")
            else:
                parts.append("Mehrfachwerte: " + conflict_labels.get(str(settings.get("value_conflict", "first")), "erster nicht leerer Wert"))
        elif step_type == "append_tables":
            mode = str(settings.get("column_structure_mode", "flexible"))
            parts.append("Spaltenstruktur: Flexibel" if mode == "flexible" else "Spaltenstruktur: Streng")
        elif step_type == "data_audit":
            parts.append(f"Prüfregeln: {len(settings.get('rules', []) or [])}")
            parts.append(f"Audit-Ergebnisspalte: {settings.get('result_column', AUDIT_RESULT_COLUMN_DEFAULT)}")
        elif step_type == "deduplicate":
            dedup = settings.get("deduplication", {}) or {}
            columns = dedup.get("columns", []) or []
            parts.append("Vergleich: gesamte Zeile" if not columns else "Vergleichsspalten: " + ", ".join(map(str, columns[:8])))
        elif step_type == "csv_row_export":
            parts.append("results\\" + str(settings.get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY)))
        elif step_type == "csv_table_export":
            parts.append("results\\" + str(settings.get("output_file_name", "tabelle_{datetime}.csv")))
        elif step_type == "excel_export":
            parts.append(str(settings.get("output_file_name", "")))
            sheets = [item for item in (settings.get("sheets", []) or []) if isinstance(item, dict)]
            if sheets:
                parts.append(f"Tabellen: {len(sheets)}")
                selected_count = sum(len(item.get("selected_columns", []) or []) for item in sheets)
                renamed_count = sum(len(item.get("rename_columns", {}) or {}) for item in sheets)
                if selected_count:
                    parts.append(f"Spaltenauswahl: {selected_count}")
                if renamed_count:
                    parts.append(f"Umbenannt: {renamed_count}")
        return "; ".join(part for part in parts if part)

    def _preview_metadata(
        self,
        step: dict[str, Any],
        record: dict[str, Any] | None = None,
        *,
        scenario: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record = record or {}
        output = str(step.get("output", "")).strip()
        result: dict[str, Any] = {
            "operation": TYPE_LABELS.get(str(step.get("type", "")), str(step.get("type", ""))),
            "inputs_text": self._step_inputs_text(step, scenario),
            "output_text": output or (
                "Ausgabedatei" if step.get("type") in {"excel_export", "csv_table_export"} else
                "CSV-Dateien: results\\" + str(step.get("settings", {}).get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY))
                if step.get("type") == "csv_row_export"
                else "Keine separate Ergebnistabelle"
            ),
            "settings_text": self._step_settings_text(step),
            "status_label": record.get("status", ""),
            "message": record.get("message", ""),
        }
        if record.get("warnings"):
            result["warnings"] = list(record.get("warnings", []) or [])
        return result


    def _disk_checkpoint_preview(
        self,
        latest: dict[str, Any] | None,
        record: dict[str, Any] | None,
        limit: int,
    ) -> tuple[Any, int, list[str]] | None:
        latest = latest or {}
        record = record or {}
        database = str(latest.get("pipeline_database", "")).strip()
        table_name = str(record.get("checkpoint_table", "")).strip()
        if not database or not table_name or not Path(database).exists():
            return None
        try:
            store = RunTableStore(database)
            ref = store.ref(table_name)
            raw_frame = store.head(ref, min(MAX_PREVIEW_ROWS, max(1, int(limit))))
            frame = prepare_preview_frame(raw_frame, limit, display_formats=ref.display_formats)
            return frame, ref.row_count, visible_columns(ref.columns)
        except Exception:
            return None

    def _load_input_previews(
        self,
        step: dict[str, Any],
        latest: dict[str, Any] | None,
        limit: int,
        *,
        scenario: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        scenario_data = scenario or self.current_scenario
        if not scenario_data or not latest:
            return []
        steps = list(scenario_data.get("steps", []))
        records = {str(item.get("step_id", "")): item for item in latest.get("steps", [])}
        output_to_step = {str(item.get("output", "")): item for item in steps if str(item.get("output", "")).strip()}
        previews: list[dict[str, Any]] = []
        for input_name, reference in (step.get("inputs", {}) or {}).items():
            producer = output_to_step.get(str(reference))
            if not producer:
                continue
            record = records.get(str(producer.get("id", "")), {})
            loaded = self._disk_checkpoint_preview(latest, record, limit)
            if loaded is None:
                continue
            frame, total_rows, _columns = loaded
            label = str(producer.get("name", input_name or "Eingabe"))
            previews.append({"label": label, "rows": total_rows, "frame": frame})
        return previews

    def _clear_preview_results(self, scenario_id: str) -> None:
        if not scenario_id:
            return
        self._preview_results = {
            key: value for key, value in self._preview_results.items() if key[0] != scenario_id
        }

    def _remember_preview_result(self, scenario_id: str, step_id: str, result: dict[str, Any]) -> None:
        if not scenario_id or not step_id:
            return
        stored = dict(result)
        stored.pop("_worker_context", None)
        frame = stored.get("preview_frame")
        if hasattr(frame, "copy"):
            try:
                stored["preview_frame"] = prepare_preview_frame(frame, MAX_PREVIEW_ROWS)
            except Exception as exc:
                log_ignored_exception("Vorschauergebnis konnte nicht normalisiert werden", exc)
        self._preview_results[(scenario_id, step_id)] = stored

    def _cached_preview_result(self, scenario_id: str, step_id: str) -> dict[str, Any] | None:
        result = self._preview_results.get((scenario_id, step_id))
        return dict(result) if isinstance(result, dict) else None

    def _ensure_completed_run_record(self, scenario_id: str, result: dict[str, Any]) -> None:
        run_id = str(result.get("id", "")).strip()
        if not scenario_id or not run_id:
            return
        run_path = self.repository.runs_dir(scenario_id) / f"{run_id}.json"
        try:
            existing = JsonStore.read(run_path, default=None)
        except (OSError, ValueError) as exc:
            log_ignored_exception("Vorheriger Ausführungsstatus konnte nicht gelesen werden", exc)
            existing = None
        # ScenarioRunner usually saved the finished record already. But when it
        # fails after its initial save, the file exists with status 'running'.
        # Existence alone is NOT proof that the execution was finalized.
        if isinstance(existing, dict) and not bool(result.get("_force_save_run")):
            if (
                str(existing.get("status", "")) == final_run_status(result.get("status"))
                and str(existing.get("status", "")) in TERMINAL_RUN_STATUSES
                and bool(existing.get("finished_at"))
            ):
                return
        finished = datetime.now().astimezone().isoformat(timespec="seconds")
        record = reconcile_final_run(
            result, existing if isinstance(existing, dict) else None,
            finished_at=finished,
        )
        self.repository.save_run(scenario_id, record)

    def _step_selected(self, step_id: str) -> None:
        if not self.current_scenario or not step_id:
            self.preview_panel.clear()
            return
        scenario_id = str(self.current_scenario.get("id", ""))
        step = next((item for item in self.current_scenario.get("steps", []) if str(item.get("id", "")) == step_id), None)
        if step is None:
            self.preview_panel.clear()
            return
        if self._current_scenario_is_running():
            self.preview_panel.clear(
                f"Aufgabe: {step.get('name', 'Aufgabe')}. Dieses Szenario wird noch ausgeführt. "
                'Die gespeicherte Ergebnistabelle ist nach Abschluss der Aufgabe verfügbar'
            )
            return
        cached_preview = self._cached_preview_result(scenario_id, step_id)
        if cached_preview is not None:
            self.preview_panel.show_result(cached_preview)
            return
        latest = self.repository.latest_run(self.current_scenario["id"])
        record = next((item for item in (latest or {}).get("steps", []) if str(item.get("step_id", "")) == step_id), None)
        limit = min(MAX_PREVIEW_ROWS, DEFAULT_PREVIEW_ROWS)
        loaded = self._disk_checkpoint_preview(latest, record, limit)
        if loaded is not None:
            frame, total_rows, columns = loaded
            preview_result = {
                "step_name": step.get("name", "Aufgabe"),
                "rows": total_rows,
                "columns": columns,
                "preview_frame": frame,
            }
            if (record or {}).get("result_file"):
                preview_result["result_file"] = str((record or {}).get("result_file"))
            preview_result.update(self._preview_metadata(step, record))
            if str(step.get("type", "")) == "data_audit":
                audit_settings = step.get("settings", {}) or {}
                preview_result["audit_highlight"] = {
                    "column": str(audit_settings.get("result_column", AUDIT_RESULT_COLUMN_DEFAULT)),
                    "success": bool(audit_settings.get("highlight_success", False)),
                    "errors": bool(audit_settings.get("highlight_errors", True)),
                }
            preview_result["input_previews"] = self._load_input_previews(step, latest, limit)
            self.preview_panel.show_result(preview_result)
            return
        if str(step.get("type", "")) == "excel_export":
            result_files = list((latest or {}).get("result_files", []))
            result_file = str((record or {}).get("result_file", "")).strip()
            if not result_file and result_files:
                result_file = str(result_files[-1])
            if result_file:
                limit = DEFAULT_PREVIEW_ROWS
                preview_result = {
                    "step_name": step.get("name", "Excel-Export"),
                    "rows": (record or {}).get("rows"),
                    "result_file": result_file,
                }
                try:
                    import pandas as pd

                    excel_path = Path(result_file)
                    if excel_path.exists():
                        frame = read_excel_snapshot(
                            excel_path, sheet_name=0, dtype=object, keep_default_na=False
                        )
                        preview_result["rows"] = len(frame)
                        preview_result["columns"] = [str(column) for column in frame.columns]
                        preview_result["preview_frame"] = frame.head(max(1, limit))
                except Exception as exc:
                    preview_result["message"] = f"Die Datei wurde erstellt, die Vorschautabelle konnte jedoch nicht geöffnet werden: {exc}"
                preview_result.update(self._preview_metadata(step, record))
                preview_result["result_file"] = result_file
                preview_result["input_previews"] = self._load_input_previews(step, latest, limit)
                self.preview_panel.show_result(preview_result)
                return
        self.preview_panel.clear(
            f"Aufgabe: {step.get('name', 'Aufgabe')}. Noch keine Vorschau vorhanden. 'Vorschau' ausführen, um die Ergebnistabelle anzuzeigen"
        )

    def _can_edit_current_scenario(self) -> bool:
        if self._step_editor_active:
            return False
        if not self.current_scenario:
            return False
        if self._current_scenario_is_running():
            QMessageBox.information(
                self,
                "Szenarioausführung",
                "Das laufende Szenario verwendet einen gespeicherten Stand der Einstellungen. "
                'Bis zum Abschluss kann es nicht geändert werden; andere Szenarien können erstellt, ausgewählt und bearbeitet werden',
            )
            return False
        if bool(self.current_scenario.get("locked", False)):
            QMessageBox.information(
                self,
                "Szenariosperre",
                "Szenario zuerst entsperren, um Aufgaben zu ändern",
            )
            return False
        return True

    def _set_step_editor_mode(self, active: bool) -> None:
        self._step_editor_active = bool(active)
        if hasattr(self, "scenario_scroll"):
            self.scenario_scroll.setEnabled(not active)
        if hasattr(self, "tabs"):
            if active and getattr(self, "constructor_tab", None) is not None:
                self.tabs.setCurrentWidget(self.constructor_tab)
            self.tabs.tabBar().setEnabled(not active)
        if hasattr(self, "step_chain"):
            self.step_chain.setEnabled(not active)

    def _clear_step_editor(self) -> None:
        editor = self._step_editor
        self._cancel_editor_source_preview()
        self._step_editor = None
        self._step_editor_row = -1
        self._step_editor_is_new = False
        if editor is not None:
            editor.shutdown_background_readers()
            editor._source_preview_timer.stop()
            editor._source_preview_ref = ""
            editor.hide()
            self.step_editor_host_layout.removeWidget(editor)
            editor.setParent(None)
            editor.deleteLater()
        if hasattr(self, "right_workspace_stack"):
            self.right_workspace_stack.setCurrentWidget(self.preview_panel)
        self._set_step_editor_mode(False)
        self._step_dialog_opening = False
        selected_step_id = self.step_chain.selected_step_id() if hasattr(self, "step_chain") else ""
        self._step_selected(selected_step_id)

    def _cancel_step_editor(self) -> None:
        snapshot = getattr(self, "_step_editor_scroll_snapshot", None)
        self._step_editor_scroll_snapshot = None
        self._clear_step_editor()
        if snapshot is not None:
            self.step_chain.restore_scroll_snapshot(snapshot)

    def _save_step_editor(self) -> None:
        if not self._step_editor_active or self._step_editor is None or not self.current_scenario:
            return
        row = self._step_editor_row
        value = self._step_editor.value()
        steps = self.current_scenario.setdefault("steps", [])
        processing_changed = True
        if self._step_editor_is_new:
            if row < 0 or row > len(steps):
                row = len(steps)
            steps.insert(row, value)
        elif 0 <= row < len(steps):
            processing_changed = step_processing_configuration(steps[row]) != step_processing_configuration(value)
            renamed = steps[row].get("name") != value.get("name") and not self._step_editor.configuration_was_reset
            previous_steps = copy.deepcopy(steps) if renamed else None
            steps[row] = value
            if previous_steps is not None:
                try:
                    update_after_step_rename(previous_steps, steps, row)
                except ValueError as exc:
                    steps[:] = previous_steps
                    QMessageBox.warning(self, "Spaltenzuordnung", str(exc))
                    return
        else:
            self._cancel_step_editor()
            return
        snapshot = getattr(self, "_step_editor_scroll_snapshot", None)
        saved = self._save_current_scenario(
            select_row=row,
            processing_changed=processing_changed,
            scroll_snapshot=snapshot,
        )
        if saved is False:
            # Keep the editor and the user's entered values available for retry.
            return
        self._step_editor_scroll_snapshot = None
        self._clear_step_editor()

    @Slot()
    def _cancel_editor_source_preview(self) -> None:
        self._editor_source_preview_token = ""
        self._editor_source_preview_reference = ""
        self._source_preview_controller.cancel()

    @Slot(str)
    def _request_editor_source_preview(self, reference: str) -> None:
        editor = self._step_editor
        sender = self.sender()
        if (editor is None or not self.current_scenario or editor._current_type() not in {"csv_merge", "xml_read"}
                or (sender is not None and sender is not editor)):
            return
        self._cancel_editor_source_preview()
        token = uuid4().hex
        self._editor_source_preview_token = token
        self._editor_source_preview_reference = reference
        # Только сохранённые предшественники, без текущей незавершённой задачи.
        snapshot = copy.deepcopy(self.current_scenario)
        snapshot["steps"] = snapshot.get("steps", [])[:self._step_editor_row]
        self._source_preview_controller.request(
            token, reference, snapshot, full_file_references=True,
        )

    @Slot(str, str, object)
    def _editor_source_preview_completed(self, token: str, reference: str, result: dict[str, Any]) -> None:
        editor = self._step_editor
        if (not token or token != self._editor_source_preview_token or editor is None
                or reference != self._editor_source_preview_reference):
            return
        self._editor_source_preview_token = ""
        self._editor_source_preview_reference = ""
        producer_id = str((result.get("_worker_context") or {}).get("target_step_id", ""))
        producer = next((step for step in (self.current_scenario or {}).get("steps", [])
                         if str(step.get("id", "")) == producer_id), {})
        try:
            checkpoint = source_preview_checkpoint(result, reference, str(producer.get("output", "")))
        except ValueError as exc:
            editor.apply_source_preview_result(reference, None, str(exc))
            return
        editor.apply_source_preview_result(reference, checkpoint)

    @Slot()
    def _editor_source_preview_idle(self) -> None:
        if self._close_after_stop and not any(not worker.isFinished() for worker in self.workers.values()):
            self._close_after_stop = False
            QTimer.singleShot(0, self.close)

    def _open_step_editor(self, step: dict[str, Any] | None, row: int, *, is_new: bool) -> None:
        if self._step_editor_active or self._step_dialog_opening or not self.current_scenario:
            return
        self._step_dialog_opening = True
        steps = self.current_scenario.get("steps", [])
        existing_names = [
            str(item.get("name", ""))
            for index, item in enumerate(steps)
            if is_new or index != row
        ]
        # Store this before switching the editor pane. Qt may resize the
        # splitter while the editor is open and reset the task scroll area.
        self._step_editor_scroll_snapshot = (
            self.step_chain.scroll_snapshot(str(step.get("id", "")))
            if not is_new and step is not None else None
        )
        csv_context_scenario = copy.deepcopy(self.current_scenario)
        csv_context_scenario["steps"] = csv_context_scenario.get("steps", [])[:row]
        editor = StepDialog(
            step,
            self._available_output_options_before(row),
            self.paths.app_dir,
            self.step_editor_host,
            existing_names=existing_names,
            paths=self.paths,
            csv_structure_context={
                "scenario": csv_context_scenario,
                "paths": {"app_dir": str(self.paths.app_dir), "data_dir": str(self.paths.data_dir),
                          "scenarios_dir": str(self.paths.scenarios_dir), "logs_dir": str(self.paths.logs_dir),
                          "portable_mode": self.paths.portable_mode},
            },
            existing_excel_output_names=[
                str(item.get("settings", {}).get("output_file_name", ""))
                for item in steps[:row]
                if item.get("type") == "excel_export"
            ],
            excel_output_results_dir=self.repository.results_dir(str(self.current_scenario.get("id", ""))),
            existing_csv_output_names=[
                str(item.get("settings", {}).get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY))
                for index, item in enumerate(steps)
                if item.get("type") == "csv_row_export" and (is_new or index != row)
            ],
        )
        editor.accepted.connect(self._save_step_editor)
        editor.rejected.connect(self._cancel_step_editor)
        editor.sourcePreviewRequested.connect(self._request_editor_source_preview)
        editor.sourcePreviewCancelled.connect(self._cancel_editor_source_preview)
        editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.step_editor_host_layout.addWidget(editor, 1)
        self._step_editor = editor
        self._step_editor_row = row
        self._step_editor_is_new = bool(is_new)
        self._set_step_editor_mode(True)
        self.right_workspace_stack.setCurrentWidget(self.step_editor_host)
        if self._step_editor_scroll_snapshot is not None:
            self.step_chain.restore_scroll_snapshot(self._step_editor_scroll_snapshot)

    def add_step(self) -> None:
        if self._step_editor_active or not self._can_edit_current_scenario():
            return
        if not self.current_scenario or self._current_scenario_is_running():
            return
        row = len(self.current_scenario.get("steps", []))
        self._open_step_editor(None, row, is_new=True)

    def add_step_after_id(self, step_id: str) -> None:
        """Open the regular editor at the position directly after this card.

        The existing steps and their stable output references remain intact.
        Inputs in the new task may only reference outputs preceding it.
        """
        if self._step_editor_active or not self._can_edit_current_scenario():
            return
        steps = self.current_scenario.get("steps", [])
        row = next((i for i, item in enumerate(steps)
                    if str(item.get("id", "")) == str(step_id)), -1)
        if row < 0:
            return
        self._select_step_id(step_id)
        self._open_step_editor(None, row + 1, is_new=True)

    def edit_step(self, *args: Any) -> None:
        del args
        if self._step_editor_active or not self._can_edit_current_scenario():
            return
        row = self._selected_step_row()
        steps = self.current_scenario.get("steps", []) if self.current_scenario else []
        if not (0 <= row < len(steps)):
            return
        self._open_step_editor(steps[row], row, is_new=False)

    def duplicate_step(self) -> None:
        if self._step_editor_active:
            return
        if not self._can_edit_current_scenario():
            return
        row = self._selected_step_row()
        steps = self.current_scenario.get("steps", [])
        if not (0 <= row < len(steps)):
            return
        duplicate = copy.deepcopy(steps[row])
        duplicate["id"] = new_id("step")
        existing_names = [str(item.get("name", "")) for item in steps]
        duplicate["name"] = unique_task_name(str(duplicate.get("name", "Aufgabe")), existing_names, for_copy=True)
        output = str(duplicate.get("output", "")).strip()
        if output:
            duplicate["output"] = self._unique_output_name(output + "_copy")
        settings = duplicate.get("settings", {})
        if str(duplicate.get("type", "")) == "excel_export":
            settings["output_file_name"] = unique_excel_output_name(
                str(settings.get("output_file_name", "ergebnis_{datetime}.xlsx")),
                [str(item.get("settings", {}).get("output_file_name", ""))
                 for item in steps if item.get("type") == "excel_export"],
                paths=self.paths,
                results_dir=self.repository.results_dir(str(self.current_scenario.get("id", ""))),
            )
        if str(duplicate.get("type", "")) == "csv_row_export":
            try:
                settings["output_subdirectory"] = unique_csv_subdirectory_name(
                    str(settings.get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY)),
                    [str(item.get("settings", {}).get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY))
                     for item in steps if item.get("type") == "csv_row_export"],
                    results_dir=self.repository.results_dir(str(self.current_scenario.get("id", ""))),
                )
            except ValueError:
                pass  # Повреждённая настройка остаётся видимой и не будет запущена.
        if str(duplicate.get("type", "")) == "deduplicate":
            dedup = settings.get("deduplication", {}) or {}
            if dedup.get("removed_output"):
                dedup["removed_output"] = self._unique_output_name(str(dedup["removed_output"]) + "_copy")
        if str(duplicate.get("type", "")) in {"file_list", "zip_content", "csv_merge"}:
            omitted = str(settings.get("excluded_output", "") or "").strip()
            if omitted:
                settings["excluded_output"] = self._unique_output_name(omitted + "_copy")
        if str(duplicate.get("type", "")) == "xml_read":
            rejected = xml_rejected_output(settings)
            if rejected:
                settings["rejected_output"] = self._unique_output_name(rejected + "_copy")
        if str(duplicate.get("type", "")) == "convert_data_type":
            rejected = conversion_error_output(settings)
            if rejected:
                settings["conversion_error_output"] = self._unique_output_name(rejected + "_copy")
        steps.insert(row + 1, duplicate)
        self._save_current_scenario(select_row=row + 1)

    def _unique_output_name(self, base: str) -> str:
        existing = set(self._available_outputs_before(len(self.current_scenario.get("steps", []))) if self.current_scenario else [])
        candidate = base
        counter = 2
        while candidate in existing:
            candidate = f"{base}_{counter}"
            counter += 1
        return candidate

    def delete_step(self) -> None:
        if self._step_editor_active:
            return
        if not self._can_edit_current_scenario():
            return
        row = self._selected_step_row()
        steps = self.current_scenario.get("steps", [])
        if not (0 <= row < len(steps)):
            return
        dependent_names = dependent_step_names(steps, row)
        if dependent_names:
            names = ", ".join(dependent_names[:5])
            if len(dependent_names) > 5:
                names += f" + {len(dependent_names) - 5} weitere"
            QMessageBox.information(
                self,
                "Aufgabenabhängigkeit",
                f"Aufgabe kann nicht gelöscht werden. Abhängige Aufgaben: {names}",
            )
            return
        answer = QMessageBox.question(
            self,
            "Aufgabenlöschung",
            "Ausgewählte Aufgabe aus dem Szenario löschen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            del steps[row]
            self._save_current_scenario(select_row=max(0, row - 1))

    def move_step(self, direction: int) -> None:
        if self._step_editor_active:
            return
        if not self._can_edit_current_scenario():
            return
        row = self._selected_step_row()
        target = row + direction
        steps = self.current_scenario.get("steps", [])
        if row < 0 or target < 0 or target >= len(steps):
            return
        steps[row], steps[target] = steps[target], steps[row]
        if not step_order_is_dependency_safe(steps):
            steps[row], steps[target] = steps[target], steps[row]
            QMessageBox.information(
                self,
                "Aufgabenreihenfolge",
                "Eine Aufgabe muss nach allen Aufgaben bleiben, deren Ergebnistabellen sie verwendet",
            )
            return
        self._save_current_scenario(select_row=target)


    def _load_scenario_with_warning(self, scenario_id: str) -> dict[str, Any] | None:
        try:
            return self.repository.get_scenario(scenario_id)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(
                self, "Szenario laden",
                "Das Szenario konnte nicht gelesen werden. Bitte prüfen Sie "
                "die Datei, die Sicherung und die Zugriffsrechte. "
                "Die gespeicherten Dateien wurden nicht verändert.\n\n"
                f"Details: {exc}",
            )
            return None

    def _show_scenario_save_error(self, exc: Exception) -> None:
        message = (
            "Das Szenario konnte nicht vollständig gespeichert werden. "
            "Bitte prüfen Sie den freien Speicherplatz und die Zugriffsrechte "
            "und versuchen Sie es erneut."
        )
        if self._step_editor_active:
            message += "\n\nDie Eingaben der geöffneten Aufgabe bleiben für einen erneuten Speicherversuch erhalten."
        QMessageBox.warning(self, "Szenario speichern", f"{message}\n\nDetails: {exc}")

    def _save_scenario_with_warning(self, scenario: dict[str, Any]) -> bool:
        try:
            self.repository.save_scenario(scenario)
        except (OSError, ValueError) as exc:
            # The primary commit can have succeeded before a backup/revision
            # write fails. Read the actual saved state instead of assuming
            # either the requested change or its rollback reached disk.
            scenario_id = str(scenario.get("id", ""))
            try:
                stored = self.repository.get_scenario(scenario_id)
                if stored:
                    if self.current_scenario and str(self.current_scenario.get("id", "")) == scenario_id:
                        self.current_scenario = stored
                        self._display_current_scenario()
                    self._update_scenario_card(scenario_id)
            except (OSError, ValueError):
                pass  # The original storage error remains the actionable notice.
            self._show_scenario_save_error(exc)
            return False
        return True

    def _save_current_scenario(
        self,
        select_row: int | None = None,
        *,
        processing_changed: bool = True,
        scroll_snapshot: tuple[str, int, int | None] | None = None,
    ) -> bool:
        if not self.current_scenario:
            return False
        scenario_id = str(self.current_scenario.get("id", ""))
        try:
            if processing_changed:
                recalculate_scenario_schemas(self.current_scenario)
                from app.excel_column_sync import sync_excel_export_columns
                if sync_excel_export_columns(self.current_scenario):
                    recalculate_scenario_schemas(self.current_scenario)
            self.repository.save_scenario(self.current_scenario)
        except (OSError, ValueError) as exc:
            # Restore the persisted state so a failed write cannot leave a task
            # displayed or executable as though its changes had been saved.
            try:
                stored = self.repository.get_scenario(scenario_id)
            except (OSError, ValueError):
                stored = None
            if stored:
                self.current_scenario = stored
                self.refresh_steps(select_row, scroll_snapshot=scroll_snapshot)
                self._update_scenario_card(scenario_id)
            self._show_scenario_save_error(exc)
            return False

        if processing_changed:
            self._clear_preview_results(scenario_id)
        if scroll_snapshot is None:
            self.refresh_steps(select_row)
        else:
            self.refresh_steps(select_row, scroll_snapshot=scroll_snapshot)
        self._update_scenario_card(scenario_id)
        self._update_scenario_card_selection(scenario_id)
        return True

    def preview_step(self) -> None:
        if self._step_editor_active:
            return
        if not self.current_scenario:
            return
        scenario_id = self._selected_scenario_id()
        worker = self._scenario_worker(scenario_id)
        if worker is not None:
            state = self._execution_state(scenario_id) or {}
            QMessageBox.information(
                self,
                "Laufende Ausführung",
                f"Dieses Szenario wird bereits ausgeführt: '{state.get('scenario_name', self.current_scenario.get('name', 'Szenario'))}'",
            )
            return
        row = self._selected_step_row()
        steps = self.current_scenario.get("steps", [])
        if not (0 <= row < len(steps)):
            return
        partial = copy.deepcopy(self.current_scenario)
        try:
            partial["steps"] = preview_dependency_steps(partial["steps"], str(steps[row]["id"]))
        except ValueError as exc:
            QMessageBox.warning(self, "Prüfung", str(exc))
            return
        errors = ScenarioRunner.validate(partial, require_export=False)
        if errors:
            QMessageBox.warning(self, "Prüfung", "\n".join(errors))
            return
        self._start_worker(
            "preview", steps[row]["id"], len(partial["steps"]), snapshot_override=partial
        )

    def run_scenario_by_id(self, scenario_id: str) -> None:
        if self._step_editor_active:
            return
        # No selection, terminal change or preflight for an empty scenario,
        # even if this method is triggered directly instead of by Play.
        source = self._load_scenario_with_warning(str(scenario_id or ""))
        if not source:
            return
        steps = source.get("steps", [])
        if isinstance(steps, list) and not steps:
            return
        self._select_scenario_by_id(scenario_id)
        if not self.current_scenario or str(self.current_scenario.get("id", "")) != scenario_id:
            self.current_scenario = self._load_scenario_with_warning(scenario_id)
            if not self.current_scenario:
                return
            self._display_current_scenario()
        self.run_scenario()

    def run_scenario(self) -> None:
        if self._step_editor_active:
            return
        if not self.current_scenario:
            return
        # With zero tasks there is nothing to run or validate. In particular,
        # do not clear the terminal or generate a preflight error log.
        steps = self.current_scenario.get("steps", [])
        if isinstance(steps, list) and not steps:
            return
        scenario_id = self._selected_scenario_id()
        worker = self._scenario_worker(scenario_id)
        if worker is not None:
            state = self._execution_state(scenario_id) or {}
            QMessageBox.information(
                self,
                "Laufende Ausführung",
                f"Dieses Szenario wird bereits ausgeführt: '{state.get('scenario_name', self.current_scenario.get('name', 'Szenario'))}'",
            )
            return
        snapshot = copy.deepcopy(self.current_scenario)
        scenario_id = str(snapshot.get("id", ""))
        if self.terminal_tab.is_checking:
            QMessageBox.information(
                self,
                "Szenarioprüfung",
                "Eine Szenarioprüfung läuft bereits. Abschluss der aktuellen Prüfung abwarten",
            )
            self.tabs.setCurrentWidget(self.history_tab)
            return
        self._terminal_manual_scenario_id = ""
        self._terminal_manual_run_id = ""
        self.tabs.setCurrentWidget(self.history_tab)
        if not self.terminal_tab.start_check(
            snapshot,
            results_dir=self.repository.results_dir(scenario_id),
            paths=self.paths,
        ):
            return

    def _scenario_preflight_completed(self, snapshot: dict[str, Any], summary: object) -> None:
        if not getattr(summary, "runnable", False):
            return
        steps = snapshot.get("steps", [])
        if isinstance(steps, list) and not steps:
            return
        scenario_id = str(snapshot.get("id", ""))
        if not scenario_id or self._scenario_worker(scenario_id) is not None:
            return
        # No resume/rollback dialog: every start reads all sources afresh.
        step_count = len(snapshot.get("steps", []))
        self._start_worker(
            "run", "", step_count, snapshot_override=snapshot,
            output_stamp=str(getattr(summary, "output_stamp", "") or ""),
        )

    def _start_worker(
        self,
        mode: str,
        target_step_id: str,
        maximum: int,
        *,
        snapshot_override: dict[str, Any] | None = None,
        output_stamp: str = "",
    ) -> None:
        if not self.current_scenario or self._storage_dialog is not None or self._reserving_on_close:
            return
        scenario = snapshot_override if snapshot_override is not None else self.current_scenario
        scenario_id = str(scenario.get("id", ""))
        if not scenario_id or self._scenario_worker(scenario_id) is not None:
            return
        try:
            self._start_worker_unchecked(
                mode, target_step_id, maximum,
                snapshot_override=snapshot_override, output_stamp=output_stamp,
            )
        except Exception as exc:
            # Preparation is still on the GUI thread. A failed history write,
            # worker constructor or QThread.start must not reach the global
            # exception handler or leave an unstarted worker locking the editor.
            self._worker_start_failed(scenario_id, mode, scenario, exc)

    def _worker_start_failed(
        self, scenario_id: str, mode: str, scenario: dict[str, Any], exc: Exception,
    ) -> None:
        from app.core.failure_logging import write_failure_log
        from app.error_reporting import safe_exception_report, safe_exception_text

        state = self.execution_states.get(scenario_id) or {}
        worker = self.workers.pop(scenario_id, None)
        if worker is not None:
            if worker.isRunning():
                # QThread.start normally raises before starting. Preserve a
                # genuinely running thread until its regular finished handler.
                self.workers[scenario_id] = worker
                worker.cancel()
            else:
                worker.deleteLater()
        finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
        run_id = str(state.get("run_id") or (
            f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
            if mode == "run" else ""
        ))
        message = f"Ausführung konnte nicht gestartet werden: {safe_exception_text(exc)}"
        result = {
            "id": run_id, "scenario_id": scenario_id,
            "scenario_name": str(scenario.get("name", "Szenario")),
            "scenario_revision": int(scenario.get("scenario_revision", 1) or 1),
            "reportflow_version": APP_VERSION,
            "started_at": str(state.get("started_at") or finished_at),
            "finished_at": finished_at, "duration_seconds": 0,
            "status": "error", "steps": [], "result_files": [],
            "warnings": [], "log": list(state.get("log") or []) + [message],
            "error": {"message": message, "traceback": safe_exception_report(exc)},
        }
        try:
            report = write_failure_log(
                self.repository.logs_dir(scenario_id), run_id or mode,
                [f"Szenario: {scenario.get('name', '')}", message, result["error"]["traceback"]],
            )
            if report is not None:
                result["error_log"] = str(report)
        except Exception as report_exc:
            log_ignored_exception("Startfehlerbericht konnte nicht gespeichert werden", report_exc)
        if mode == "run":
            try:
                self.repository.save_run(scenario_id, result)
            except Exception as save_exc:
                log_ignored_exception("Fehlgeschlagener Start konnte nicht gespeichert werden", save_exc)
                result["log"].append(f"Ausführungsstatus konnte nicht gespeichert werden: {save_exc}")
        # A terminal in-memory result is sufficient when the disk is full.
        # It keeps both the card and history truthful without a live worker.
        state.update({
            "worker": self.workers.get(scenario_id), "mode": mode,
            "run_id": run_id, "completed": True, "final_status": "error",
            "final_finished_at": finished_at, "status_text": message,
            "log": list(result["log"]),
        })
        self.execution_states[scenario_id] = state
        if self._selected_scenario_id() == scenario_id:
            self.terminal_tab.append_execution_log(message)
            if result["log"][-1] != message:
                self.terminal_tab.append_execution_log(str(result["log"][-1]))
            self.terminal_tab.append_execution_result(result)
            if mode == "run":
                self._queue_history_refresh()
        for update in (
            lambda: self._set_scenario_controls(self.current_scenario is not None),
            self._update_constructor_lock_watermark,
            lambda: self._update_scenario_card(scenario_id),
        ):
            try:
                update()
            except Exception as update_exc:
                log_ignored_exception("Anzeige nach fehlgeschlagenem Start konnte nicht aktualisiert werden", update_exc)
        if not self._suppress_completion_messages:
            QMessageBox.critical(self, "Ausführung", message)

    def _start_worker_unchecked(
        self,
        mode: str,
        target_step_id: str,
        maximum: int,
        *,
        snapshot_override: dict[str, Any] | None = None,
        output_stamp: str = "",
    ) -> None:
        if not self.current_scenario:
            return
        snapshot = copy.deepcopy(snapshot_override if snapshot_override is not None else self.current_scenario)
        scenario_id = str(snapshot.get("id", ""))
        if not scenario_id or self._scenario_worker(scenario_id) is not None:
            return
        if mode == "run":
            self._clear_preview_results(scenario_id)

        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        run_id = (
            f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
            if mode == "run" else ""
        )
        effective_output_stamp = output_stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
        worker = ScenarioWorker(
            self.repository,
            self.paths,
            snapshot,
            mode=mode,
            target_step_id=target_step_id,
            preview_rows=DEFAULT_PREVIEW_ROWS,
            run_id=run_id,
            started_at=started_at,
            output_stamp=effective_output_stamp if mode == "run" else "",
        )
        eta_step_estimates, eta_type_estimates = self._eta_history(scenario_id) if mode == "run" else ({}, {})
        state = {
            "worker": worker,
            "mode": mode,
            "run_id": run_id,
            "scenario_name": str(snapshot.get("name", "Szenario")),
            "started_at": started_at,
            "snapshot": snapshot,
            "history_has_ocr": any(step.get("type") == "ocr_text_search" for step in snapshot.get("steps", [])),
            "target_step_id": target_step_id,
            "step_statuses": {
                str(step.get("id", "")): "pending"
                for step in snapshot.get("steps", [])
                if str(step.get("id", ""))
            },
            "status_text": (
                f"Vorschau: {maximum} benötigte Aufgabe(n), maximal "
                f"{DEFAULT_PREVIEW_FILES} Dateien und {DEFAULT_PREVIEW_ROWS} Zeilen"
                if mode == "preview"
                else "Szenario wird ausgeführt…"
            ),
            "progress_step_count": max(1, maximum),
            "progress_units_per_step": 1000,
            "progress_max": max(1, maximum) * 1000,
            "progress_value": 0,
            "progress_indeterminate": False,
            "progress_format": "%p%",
            "task_progress_indeterminate": False,
            "task_progress_max": 1000,
            "task_progress_value": 0,
            "task_progress_format": "%p%",
            "current_step_index": -1,
            "current_step_name": "Vorbereitung",
            "eta_step_estimates": eta_step_estimates,
            "eta_type_estimates": eta_type_estimates,
            "eta_actual_durations": {},
            "eta_current_step_started_monotonic": None,
            "eta_progress_phase_started_monotonic": None,
            "eta_progress_phase_reset": False,
            "eta_progress_unquantified": False,
            "eta_task_current": 0,
            "eta_task_total": 0,
            "eta_smoothed_seconds": None,
            "log": [],
            "pending_preview_step_id": "",
            "completed": False,
        }
        self.execution_states[scenario_id] = state
        self.workers[scenario_id] = worker
        if self._selected_scenario_id() == scenario_id:
            self._update_constructor_lock_watermark()
            if mode == "run":
                self.terminal_tab.append_execution_start(
                    str(snapshot.get("name", "Szenario")), run_id, started_at
                )

        if mode == "run":
            initial_run = {
                "id": run_id,
                "scenario_id": scenario_id,
                "scenario_name": str(snapshot.get("name", "")),
                "scenario_revision": int(snapshot.get("scenario_revision", 1) or 1),
                "reportflow_version": APP_VERSION,
                "started_at": started_at,
                "finished_at": None,
                "duration_seconds": None,
                "status": "running",
                "steps": [],
                "result_files": [],
                "warnings": [],
                "error": None,
                "log": [],
                "execution_log": "",
                "pipeline_database": "",
                "output_stamp": effective_output_stamp,
            }
            self.repository.save_run(scenario_id, initial_run)
            if self._selected_scenario_id() == scenario_id:
                self._queue_history_refresh()

        worker.progress.connect(lambda message, sid=scenario_id: self._append_log(sid, message))
        worker.step_changed.connect(
            lambda step_index, status, sid=scenario_id: self._step_status_changed(sid, step_index, status)
        )
        worker.task_progress.connect(
            lambda step_index, current, total, label, sid=scenario_id: self._task_progress_changed(
                sid, step_index, current, total, label
            )
        )
        worker.completed.connect(lambda result, sid=scenario_id: self._worker_completed(sid, result))
        worker.finished.connect(lambda sid=scenario_id: self._worker_finished(sid))

        self._set_scenario_controls(self.current_scenario is not None)
        for card_scenario_id in list(self._scenario_cards):
            self._update_scenario_card(card_scenario_id)
        worker.start()

    def _append_log(self, scenario_id: str, message: str) -> None:
        state = self.execution_states.setdefault(scenario_id, {})
        log = state.setdefault("log", [])
        text = str(message)
        log.append(text)
        if self._selected_scenario_id() == scenario_id:
            self.terminal_tab.append_execution_log(text)

    def _step_status_changed(self, scenario_id: str, step_index: int, status: str) -> None:
        state = self._execution_state(scenario_id) or {}
        snapshot = state.get("snapshot", {}) or {}
        steps = snapshot.get("steps", [])
        if not (0 <= step_index < len(steps)):
            return
        step_id = str(steps[step_index].get("id", ""))
        step_name = str(steps[step_index].get("name", "Aufgabe"))
        state.pop("_pending_ocr_progress_ui_update", None)
        state.setdefault("step_statuses", {})[step_id] = status
        if self._selected_scenario_id() == scenario_id:
            self.terminal_tab.append_step_status(step_index, max(1, len(steps)), step_name, status)
        units = max(1, int(state.get("progress_units_per_step", 1000) or 1000))
        step_count = max(1, int(state.get("progress_step_count", len(steps)) or len(steps) or 1))
        if status != "skipped":
            state["current_step_index"] = step_index
            state["current_step_name"] = step_name
        if status == "running":
            state["eta_current_step_started_monotonic"] = time.monotonic()
            state["eta_progress_phase_started_monotonic"] = state["eta_current_step_started_monotonic"]
            state["eta_progress_phase_reset"] = False
            state["eta_progress_unquantified"] = False
            state["eta_task_current"] = 0
            state["eta_task_total"] = 0
            state["eta_smoothed_seconds"] = None
            state.pop("eta_ocr_last_completion_monotonic", None)
            state["progress_indeterminate"] = False
            state["progress_value"] = min(step_index, step_count) * units
            state["progress_format"] = "%p%"
            state["task_progress_indeterminate"] = False
            state["task_progress_value"] = 0
            state["task_progress_format"] = "%p%"
            state["status_text"] = f"Aufgabe {step_index + 1}/{step_count}: {step_name}"
        elif status in {"success", "warning", "error", "cancelled"}:
            eta_started = state.get("eta_current_step_started_monotonic")
            if eta_started is not None:
                try:
                    duration = max(0.0, time.monotonic() - float(eta_started))
                    if duration > 0:
                        state.setdefault("eta_actual_durations", {})[step_index] = duration
                except (TypeError, ValueError):
                    pass
            state["eta_current_step_started_monotonic"] = None
            state["eta_progress_phase_started_monotonic"] = None
            state["eta_progress_phase_reset"] = False
            state["eta_progress_unquantified"] = False
            state["eta_task_current"] = 0
            state["eta_task_total"] = 0
            state["eta_smoothed_seconds"] = None
            state.pop("eta_ocr_last_completion_monotonic", None)
            state["progress_indeterminate"] = False
            state["progress_format"] = "%p%"
            state["task_progress_indeterminate"] = False
            state["task_progress_format"] = "%p%"
            if status in {"success", "warning"}:
                state["progress_value"] = min(step_index + 1, step_count) * units
                state["task_progress_value"] = 1000
        if self._selected_scenario_id() == scenario_id:
            self.refresh_steps()
            if state.get("mode") == "run":
                self._queue_history_refresh()
        self._update_scenario_card(scenario_id)

    def _task_progress_changed(
        self,
        scenario_id: str,
        step_index: int,
        current: int,
        total: int,
        label: str,
    ) -> None:
        state = self._execution_state(scenario_id) or {}
        step_count = max(1, int(state.get("progress_step_count", 1) or 1))
        if not (0 <= step_index < step_count):
            return
        units = max(1, int(state.get("progress_units_per_step", 1000) or 1000))
        now = time.monotonic()
        previous_step_index = state.get("current_step_index", -1)
        previous_current = max(0, int(state.get("eta_task_current", 0) or 0))
        previous_total = max(0, int(state.get("eta_task_total", 0) or 0))
        unquantified = bool(state.get("eta_progress_unquantified", False))
        steps = (state.get("snapshot", {}) or {}).get("steps", []) or []
        step = steps[step_index] if step_index < len(steps) else {}
        if (state.get("step_statuses") or {}).get(str(step.get("id", ""))) in {"error", "cancelled", "skipped"}:
            return
        is_ocr = step.get("type") == "ocr_text_search"
        if is_ocr:
            if total <= 0 or current <= 0:
                state.pop("eta_ocr_last_completion_monotonic", None)
            elif current > previous_current:
                state["eta_ocr_last_completion_monotonic"] = now
        if total <= 0 and (previous_total > 0 or unquantified or is_ocr):
            state["eta_progress_unquantified"] = True
            state["eta_progress_phase_reset"] = True
            state["eta_progress_phase_started_monotonic"] = None
            state["eta_smoothed_seconds"] = None
        elif total > 0:
            if unquantified or (previous_total > 0 and current < previous_current):
                state["eta_progress_phase_started_monotonic"] = now
                state["eta_progress_phase_reset"] = True
                state["eta_smoothed_seconds"] = None
            state["eta_progress_unquantified"] = False
            if current >= total or (is_ocr and current <= 0):
                state["eta_smoothed_seconds"] = None
        state["current_step_index"] = step_index
        state["eta_task_current"] = max(0, int(current))
        state["eta_task_total"] = max(0, int(total))
        if total <= 0:
            state["progress_indeterminate"] = False
            step_base = step_index * units
            if previous_step_index == step_index and (previous_total > 0 or unquantified):
                state["progress_value"] = max(
                    step_base, min(step_base + units - 1, int(state.get("progress_value", step_base))),
                )
            else:
                state["progress_value"] = step_base
            state["progress_format"] = "%p%"
            state["task_progress_indeterminate"] = True
            state["task_progress_format"] = ""
        else:
            current = max(0, min(int(current), int(total)))
            fraction = current / max(1, int(total))
            if current >= total:
                fraction = 0.995
            state["progress_indeterminate"] = False
            state["progress_value"] = step_index * units + int(round(fraction * units))
            state["progress_format"] = "%p%"
            state["task_progress_indeterminate"] = False
            state["task_progress_value"] = int(round(fraction * 1000))
            state["task_progress_format"] = "%p%"
        if label:
            state["current_step_name"] = label
            state["status_text"] = f"Aufgabe {step_index + 1}/{step_count}: {label}"
        # Progress events paint only the indicators from live state, at most
        # five times per second. Step transitions refresh the full card.
        if now - float(state.get("_last_task_progress_ui_update", 0.0)) >= TASK_PROGRESS_UI_INTERVAL:
            state.pop("_pending_ocr_progress_ui_update", None)
            state["_last_task_progress_ui_update"] = now
            card = self._scenario_cards.get(scenario_id)
            if card is not None:
                self._update_card_progress(card, state, running=self._scenario_worker(scenario_id) is not None)
        elif is_ocr and state.get("mode") == "run":
            # The worker can block on the next OCR call before another event
            # arrives. The existing ETA timer can paint the latest phase once.
            state["_pending_ocr_progress_ui_update"] = True

    def stop_execution(self, scenario_id: str = "") -> None:
        scenario_id = scenario_id or self._selected_scenario_id()
        worker = self._scenario_worker(scenario_id)
        if worker is None or not worker.isRunning():
            return
        self._set_execution_status(scenario_id, "Stopp wurde angefordert…")
        self._append_log(
            scenario_id,
            'Der Benutzer hat einen Stopp angefordert. Der aktuelle Vorgang wird am nächsten sicheren Punkt beendet',
        )
        running_card = self._scenario_cards.get(scenario_id)
        if running_card is not None:
            running_card.stop_button.setEnabled(False)
        worker.cancel()

    def stop_execution_by_id(self, scenario_id: str) -> None:
        self.stop_execution(scenario_id)

    def _worker_completed(self, scenario_id: str, result: dict[str, Any]) -> None:
        state = self._execution_state(scenario_id) or {}
        context = result.get("_worker_context", {}) if isinstance(result, dict) else {}
        mode = str(context.get("mode") or state.get("mode") or "run")
        worker_scenario_id = str(context.get("scenario_id") or scenario_id)
        worker_scenario_name = str(
            context.get("scenario_name") or state.get("scenario_name") or "Szenario"
        )
        worker_scenario = state.get("snapshot") or (
            self.repository.get_scenario(worker_scenario_id) if worker_scenario_id else {}
        )
        selected_is_worker = self._selected_scenario_id() == worker_scenario_id

        if mode == "run" and not str(result.get("id", "")).strip():
            finished_at = datetime.now().astimezone()
            started_text = str(state.get("started_at") or context.get("started_at") or "")
            duration_seconds = None
            if started_text:
                try:
                    started = datetime.fromisoformat(started_text)
                    if started.tzinfo is None:
                        started = started.replace(tzinfo=finished_at.tzinfo)
                    duration_seconds = round(max(0.0, (finished_at - started).total_seconds()), 3)
                except ValueError:
                    pass
            result.update({
                "id": str(state.get("run_id") or context.get("run_id") or ""),
                "scenario_id": worker_scenario_id,
                "scenario_name": worker_scenario_name,
                "scenario_revision": int((worker_scenario or {}).get("scenario_revision", 1) or 1),
                "reportflow_version": APP_VERSION,
                "started_at": started_text,
                "finished_at": finished_at.isoformat(timespec="seconds"),
                "duration_seconds": duration_seconds,
                "steps": list(result.get("steps") or []),
                "result_files": list(result.get("result_files") or []),
                "warnings": list(result.get("warnings") or []),
                "log": list(state.get("log", [])),
                "_force_save_run": True,
            })

        if mode == "run" and not str(result.get("finished_at") or "").strip():
            # A partial result can still carry its run ID (for example if
            # cleanup raised). Both the terminal Ende and the saved history
            # must show a real finish time for this terminal result.
            completed_at = datetime.now().astimezone()
            result["finished_at"] = completed_at.isoformat(timespec="seconds")
            if result.get("duration_seconds") is None:
                started_text = str(result.get("started_at") or state.get("started_at") or "")
                if started_text:
                    try:
                        started = datetime.fromisoformat(started_text)
                        if started.tzinfo is None:
                            started = started.replace(tzinfo=completed_at.tzinfo)
                        result["duration_seconds"] = round(max(0.0, (completed_at - started).total_seconds()), 3)
                    except ValueError:
                        pass

        if mode == "preview":
            target_step_id = str(context.get("target_step_id") or state.get("target_step_id") or "")
            selected_step = next(
                (item for item in worker_scenario.get("steps", []) if str(item.get("id", "")) == target_step_id),
                None,
            )
            if selected_step:
                reported_step_id = str(result.get("preview_step_id", ""))
                if reported_step_id and reported_step_id != target_step_id:
                    result = {
                        "status": "error",
                        "error": {"message": "Das Vorschauergebnis gehört nicht zur ausgewählten Aufgabe"},
                    }
                else:
                    result.update(self._preview_metadata(selected_step, scenario=worker_scenario))
                    latest = self.repository.latest_run(worker_scenario_id) if worker_scenario_id else None
                    limit = DEFAULT_PREVIEW_ROWS
                    result["input_previews"] = self._load_input_previews(
                        selected_step, latest, limit, scenario=worker_scenario
                    )
            if result.get("status") == "cancelled":
                self._set_execution_status(worker_scenario_id, "Aufgabenvorschau gestoppt")
                if not self._suppress_completion_messages:
                    QMessageBox.information(self, "Vorschau", 'Vorschau wurde vom Benutzer gestoppt')
            elif result.get("status") == "error":
                message = (result.get("error") or {}).get("message", "Unbekannter Fehler")
                self._set_execution_status(worker_scenario_id, "Aufgabenvorschau wegen eines Fehlers gestoppt")
                if not self._suppress_completion_messages:
                    QMessageBox.critical(self, "Vorschau", message)
            else:
                if result.get("status") == "warning":
                    self._set_execution_status(worker_scenario_id, "Aufgabenvorschau mit Warnungen abgeschlossen")
                else:
                    self._set_execution_status(worker_scenario_id, "Aufgabenvorschau abgeschlossen")
                self._remember_preview_result(worker_scenario_id, target_step_id, result)
                if selected_is_worker:
                    self.preview_panel.show_result(result)
                    self.tabs.setCurrentWidget(self.constructor_tab)
                if result.get("status") == "warning" and not self._suppress_completion_messages:
                    warnings = result.get("warnings") or ["Warnung"]
                    QMessageBox.warning(
                        self,
                        "Vorschau",
                        "Vorschau abgeschlossen. Warnungen: "
                        + str(len(warnings))
                        + "\n\n"
                        + "\n".join(map(str, warnings[:10])),
                    )
            return

        status = final_run_status(result.get("status"))
        result["status"] = status
        state["completed"] = True
        state["final_status"] = status
        state["final_finished_at"] = str(result.get("finished_at") or "")
        # Persist the terminal status before repainting the card or displaying
        # the end of the run. Never leave the history's initial running record.
        try:
            self._ensure_completed_run_record(worker_scenario_id, result)
        except Exception as exc:
            log_ignored_exception("Abgeschlossener Szenariostatus konnte nicht gespeichert werden", exc)
            self._append_log(worker_scenario_id, f"Ausführungsstatus konnte nicht gespeichert werden: {exc}")
        if status == "success":
            self._set_execution_status(
                worker_scenario_id,
                f"Szenario '{worker_scenario_name}' wurde erfolgreich ausgeführt",
            )
        elif status == "warning":
            self._set_execution_status(
                worker_scenario_id,
                f"Szenario '{worker_scenario_name}' wurde mit Warnungen ausgeführt",
            )
        elif status == "cancelled":
            self._set_execution_status(
                worker_scenario_id,
                f"Szenario '{worker_scenario_name}' wurde vom Benutzer gestoppt",
            )
        else:
            error_log = str(result.get("error_log", "")).strip()
            execution_log = str(result.get("execution_log", "")).strip()
            if error_log:
                self._append_log(worker_scenario_id, "Fehlerdetails: " + error_log)
            elif execution_log:
                self._append_log(worker_scenario_id, "Ausführungsprotokoll: " + execution_log)
            self._set_execution_status(
                worker_scenario_id,
                f"Szenario '{worker_scenario_name}' wurde wegen eines Fehlers gestoppt",
            )

        if selected_is_worker:
            self.terminal_tab.append_execution_result(result)
        if selected_is_worker:
            try:
                self.current_scenario = self.repository.get_scenario(worker_scenario_id)
            except (OSError, ValueError) as exc:
                log_ignored_exception("Szenario konnte nach der Ausführung nicht gelesen werden", exc)
                self.current_scenario = worker_scenario
                self._append_log(worker_scenario_id, f"Szenariodatei konnte nicht gelesen werden: {exc}")
            self.refresh_steps()
            completed_steps = [
                item
                for item in result.get("steps", [])
                if item.get("status") in {"success", "warning"} and item.get("checkpoint_table")
            ]
            preview_frame = result.get("preview_frame")
            preview_step_id = str(result.get("preview_step_id", ""))
            if preview_frame is not None and preview_step_id:
                self._select_step_id(preview_step_id)
                preview_result = {
                    "step_name": result.get("step_name", "Aufgabe"),
                    "rows": result.get("rows"),
                    "columns": result.get("columns", []),
                    "preview_frame": preview_frame,
                }
                if result.get("result_file"):
                    preview_result["result_file"] = result.get("result_file")
                self.preview_panel.show_result(preview_result)
                state["pending_preview_step_id"] = ""
            elif completed_steps:
                state["pending_preview_step_id"] = str(completed_steps[-1].get("step_id", ""))
        self._update_scenario_card(worker_scenario_id)
        if selected_is_worker:
            self._queue_history_refresh()

    def _worker_finished(self, scenario_id: str) -> None:
        worker = self.workers.pop(scenario_id, None)
        state = self.execution_states.get(scenario_id, {})
        state["worker"] = None
        if worker is not None:
            worker.deleteLater()
        if state.get("mode") == "run" and not state.get("completed"):
            # This should not happen: ScenarioWorker normally emits completed
            # even on errors. Handle an unexpectedly missing result as an error
            # instead of leaving the card and run history in 'running'.
            QTimer.singleShot(0, lambda sid=scenario_id: self._finalize_missing_worker_result(sid))

        for card_scenario_id in list(self._scenario_cards):
            self._update_scenario_card(card_scenario_id)
        self._set_scenario_controls(self.current_scenario is not None)
        if self._selected_scenario_id() == scenario_id:
            self._update_constructor_lock_watermark()

        pending_step_id = str(state.get("pending_preview_step_id", ""))
        if pending_step_id and self._selected_scenario_id() == scenario_id:
            state["pending_preview_step_id"] = ""
            # The controls refresh already loaded the selected step's preview.
            self.step_chain.select_step(pending_step_id, emit=self.step_chain.selected_step_id() != pending_step_id)

        active_workers = [item for item in self.workers.values() if not item.isFinished()]
        if self._close_after_stop and not active_workers and not self._source_preview_controller.is_running():
            self._close_after_stop = False
            QTimer.singleShot(0, self.close)

    def _finalize_missing_worker_result(self, scenario_id: str) -> None:
        state = self.execution_states.get(scenario_id) or {}
        if state.get("completed") or state.get("mode") != "run" or self._scenario_worker(scenario_id) is not None:
            return
        message = "Der Ausführungsprozess wurde ohne Abschlussmeldung beendet"
        log_ignored_exception("Szenario ohne Abschlussmeldung", RuntimeError(message))
        self._worker_completed(scenario_id, {
            "status": "error",
            "error": {"message": message},
            "_worker_context": {
                "mode": "run",
                "scenario_id": scenario_id,
                "run_id": str(state.get("run_id") or ""),
                "started_at": str(state.get("started_at") or ""),
            },
        })

    def _run_with_live_state(self, run: dict[str, Any]) -> dict[str, Any]:
        merged = dict(run)
        scenario_id = str(merged.get("scenario_id", ""))
        run_id = str(merged.get("id", ""))
        state = self._execution_state(scenario_id) or {}
        worker = self._scenario_worker(scenario_id)
        if state.get("completed") and state.get("mode") == "run" and run_id == str(state.get("run_id", "")):
            merged["status"] = final_run_status(state.get("final_status"))
            merged["finished_at"] = str(state.get("final_finished_at") or merged.get("finished_at") or "")
            return merged
        if worker is None or worker.isFinished():
            # Do not show an abandoned history record as a live run after the
            # process has already ended. The original file stays untouched.
            if str(merged.get("status", "")) == "running":
                merged["status"] = "error"
            return merged
        if not run_id or run_id != str(state.get("run_id", "")):
            # Only the active run may be shown as running. A previous run
            # without an ending is interrupted, even while a newer run works.
            if str(merged.get("status", "")) == "running":
                merged["status"] = "error"
            return merged

        merged["status"] = "running"
        merged["finished_at"] = None
        merged["log"] = list(state.get("log", []))
        if state.get("history_has_ocr"):
            merged.pop("_live_status_text", None)
        else:
            merged["_live_status_text"] = str(state.get("status_text", ""))

        started_at = str(state.get("started_at") or merged.get("started_at") or "")
        if started_at:
            try:
                started = datetime.fromisoformat(started_at)
                now = datetime.now().astimezone()
                if started.tzinfo is None:
                    started = started.replace(tzinfo=now.tzinfo)
                merged["duration_seconds"] = max(0.0, (now - started).total_seconds())
            except ValueError:
                pass

        persisted_steps = {
            str(item.get("step_id", "")): dict(item)
            for item in merged.get("steps", [])
            if str(item.get("step_id", ""))
        }
        statuses = state.get("step_statuses", {}) or {}
        snapshot = state.get("snapshot", {}) or {}
        live_steps: list[dict[str, Any]] = []
        for step in snapshot.get("steps", []):
            step_id = str(step.get("id", ""))
            record = persisted_steps.get(step_id, {
                "step_id": step_id,
                "name": step.get("name", ""),
                "type": step.get("type", ""),
                "started_at": None,
                "finished_at": None,
                "duration_seconds": None,
                "rows": None,
                "output": step.get("output", ""),
                "additional_outputs": [],
                "additional_output_rows": {},
                "warnings": [],
                "message": "",
            })
            record["status"] = str(statuses.get(step_id, record.get("status", "pending")) or "pending")
            live_steps.append(record)
        if live_steps:
            merged["steps"] = live_steps
        return merged

    def refresh_history(self) -> None:
        self._history_refresh_timer.stop()
        if not self.current_scenario:
            self.history_table.setRowCount(0)
            return
        runs = self.repository.list_runs(self.current_scenario["id"])
        self.history_table.setRowCount(len(runs))
        for row, stored_run in enumerate(runs):
            run = self._run_with_live_state(stored_run)
            problem_step = ""
            for step in run.get("steps", []):
                if step.get("status") == "error":
                    problem_step = step.get("name", "")
                    break
            if not problem_step:
                for step in run.get("steps", []):
                    if step.get("status") == "cancelled":
                        problem_step = step.get("name", "")
                        break
            if not problem_step:
                for step in run.get("steps", []):
                    if step.get("status") == "warning":
                        problem_step = step.get("name", "")
                        break
            result_files = run.get("result_files", [])
            status = str(run.get("status", ""))
            steps = list(run.get("steps", []))
            message = (run.get("error") or {}).get("message", "") if status == "error" else ""
            duration_text = format_duration_hms(run.get("duration_seconds", ""), empty="")
            if status == "running" and steps:
                started_steps = sum(1 for step in steps if step.get("status") not in {"pending", ""})
                task_count_text = f"{started_steps} / {len(steps)}"
            elif status in {"cancelled", "error"} and steps:
                completed_steps = sum(1 for step in steps if step.get("status") in {"success", "warning"})
                task_count_text = f"{completed_steps} / {len(steps)}"
            elif steps:
                task_count_text = f"{len(steps)} / {len(steps)}"
            else:
                task_count_text = "0"
            values = [
                self._format_run_time(run.get("started_at", "")),
                STATUS_LABELS.get(status, status),
                duration_text,
                task_count_text,
                problem_step,
                message,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column < 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, run)
                self.history_table.setItem(row, column, item)

            actions = QWidget()
            actions_layout = QHBoxLayout(actions)
            actions_layout.setContentsMargins(2, 0, 2, 0)
            actions_layout.setSpacing(2)

            details = QToolButton()
            open_result = QToolButton()
            open_results_folder = QToolButton()
            delete_run = QToolButton()
            for button, icon_name in (
                (details, "info"),
                (open_result, "document"),
                (open_results_folder, "folder"),
                (delete_run, "delete"),
            ):
                button.setProperty(TABLE_ACTION_ICON_PROPERTY, icon_name)
                configure_action_tool_button(button, icon_name)

            details.clicked.connect(lambda _checked=False, r=row: self._history_select_and_show_details(r))
            open_result.clicked.connect(lambda _checked=False, r=row: self._history_select_and_open_result(r))
            open_results_folder.clicked.connect(
                lambda _checked=False, r=row: self._history_select_and_open_results_folder(r)
            )
            delete_run.clicked.connect(lambda _checked=False, r=row: self._history_select_and_delete_run(r))
            open_result.setEnabled(bool(result_files))
            delete_run.setEnabled(str(run.get("status", "")).strip().lower() != "running")

            actions_layout.addWidget(details)
            actions_layout.addWidget(open_result)
            actions_layout.addWidget(open_results_folder)
            actions_layout.addWidget(delete_run)
            actions.setObjectName("TableActionCell")
            actions.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            actions.setStyleSheet("QWidget#TableActionCell { background-color: transparent; }")
            self.history_table.setCellWidget(row, 6, actions)

        self._resize_history_leading_columns()
        self._history_message_wrap.reflow()
        self._update_history_action_icons()

    def _update_history_action_icons(self) -> None:
        refresh_table_action_icons(self.history_table, 6, icon_pixels=18)

    def _history_select_row(self, row: int) -> bool:
        if row < 0 or row >= self.history_table.rowCount():
            return False
        self.history_table.selectRow(row)
        self.history_table.setCurrentCell(row, 0)
        return True

    def _history_select_and_show_details(self, row: int) -> None:
        if self._history_select_row(row):
            self.show_run_details()

    def _history_select_and_open_result(self, row: int) -> None:
        if self._history_select_row(row):
            self.open_selected_result()

    def _history_select_and_open_results_folder(self, row: int) -> None:
        if self._history_select_row(row):
            self.open_results_folder()

    def _history_select_and_delete_run(self, row: int) -> None:
        if self._history_select_row(row):
            self.delete_selected_run()

    def _selected_run(self) -> dict[str, Any] | None:
        row = self.history_table.currentRow()
        if row < 0:
            return None
        item = self.history_table.item(row, 0)
        value = item.data(Qt.ItemDataRole.UserRole) if item else None
        return self._run_with_live_state(value) if isinstance(value, dict) else None

    def _active_history_run_id(self, scenario_id: str) -> str | None:
        worker = self._scenario_worker(scenario_id)
        if worker is None or worker.isFinished():
            return ""
        state = self._execution_state(scenario_id) or {}
        # Missing IDs (for example a preview worker) are not proof of
        # inactivity. Keep deletion conservative while that worker is alive.
        return str(getattr(worker, "run_id", "") or state.get("run_id", "")).strip() or None

    def delete_selected_run(self) -> None:
        run = self._selected_run()
        if not run or not self.current_scenario:
            return
        scenario_id = str(self.current_scenario["id"])
        run_id = str(run.get("id", "")).strip()
        if not run_id:
            return
        active_run_id = self._active_history_run_id(scenario_id)
        if (active_run_id is None or active_run_id == run_id
                or str(run.get("status", "")).strip().lower() == "running"):
            QMessageBox.information(
                self,
                "Verlauf",
                "Eine laufende Ausführung kann nicht gelöscht werden",
            )
            return
        result_files: list[str] = []
        seen: set[str] = set()
        for raw in run.get("result_files", []) or []:
            text = str(raw or "").strip()
            if text and text not in seen:
                seen.add(text)
                result_files.append(text)
        existing_files = [path for path in result_files if Path(path).exists()]
        start_text = self._format_run_time(run.get("started_at", "")) or str(run.get("started_at", ""))

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Verlauf löschen")
        box.setText(f"Ausführung vom {start_text} löschen?")
        if existing_files:
            file_word = "Ausgabedatei" if len(existing_files) == 1 else "Ausgabedateien"
            box.setInformativeText(
                f"Der Verlaufseintrag und bis zu {len(existing_files)} {file_word} werden dauerhaft gelöscht. "
                "Eine Ausgabedatei bleibt erhalten, wenn sie auch in einem anderen Verlaufseintrag verwendet wird. "
                "Zusätzlich werden Zwischenspeicher und Protokolldateien dieser Ausführung entfernt"
            )
        else:
            box.setInformativeText(
                "Der Verlaufseintrag sowie Zwischenspeicher und Protokolldateien dieser Ausführung werden dauerhaft gelöscht"
            )
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return

        # The confirmation dialog processes Qt events. A run can become
        # active while it is open, so check again immediately before deletion.
        active_run_id = self._active_history_run_id(scenario_id)
        if active_run_id is None or active_run_id == run_id:
            QMessageBox.information(self, "Verlauf", "Eine laufende Ausführung kann nicht gelöscht werden")
            return
        try:
            summary = self.repository.delete_run(
                scenario_id,
                run_id,
                delete_result_files=True,
                active_run_id=active_run_id,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Verlauf löschen", f"Ausführung konnte nicht vollständig gelöscht werden:\n{exc}")
            self.refresh_history()
            return

        self.refresh_history()
        self._update_scenario_card(scenario_id)
        deleted_count = len(summary.get("deleted_result_files", [])) if isinstance(summary, dict) else 0
        retained_count = len(summary.get("retained_shared_files", [])) if isinstance(summary, dict) else 0
        retained_csv_count = len(summary.get("retained_export_directories", [])) if isinstance(summary, dict) else 0
        if deleted_count or retained_count or retained_csv_count:
            parts = ["Ausführung wurde gelöscht"]
            if deleted_count:
                parts.append(f"Gelöschte Ausgabedateien: {deleted_count}")
            if retained_count:
                parts.append(f"Weiter verwendete Ausgabedateien wurden behalten: {retained_count}")
            if retained_csv_count:
                parts.append(f"CSV-Exportordner wurden aus Sicherheitsgründen behalten: {retained_csv_count}")
            QMessageBox.information(self, "Verlauf löschen", "\n".join(parts))

    def show_run_details(self, *args: Any) -> None:
        del args
        run = self._selected_run()
        if not run:
            return
        self._terminal_manual_scenario_id = str((self.current_scenario or {}).get("id", ""))
        self._terminal_manual_run_id = str(run.get("id", "") or "")
        if run.get("status") == "running":
            worker = self._scenario_worker(self._terminal_manual_scenario_id)
            if isinstance(worker, ScenarioWorker):
                live_summaries = worker.ocr_file_summaries_snapshot()
                for index, record in enumerate(run.get("steps", [])):
                    if index in live_summaries:
                        record["ocr_file_summaries"] = live_summaries[index]
        self.terminal_tab.show_run_details(run, STATUS_LABELS)
        self.tabs.setCurrentWidget(self.history_tab)

    def open_selected_result(self) -> None:
        run = self._selected_run()
        files = run.get("result_files", []) if run else []
        if not files:
            QMessageBox.information(self, "Ausgabedatei", 'Keine Ausgabedatei vorhanden. Erfolgreiche Ausführung auswählen')
            return
        scenario_id = str((self.current_scenario or {}).get("id", "")).strip()
        if scenario_id and self.repository.mark_ready_report_viewed(scenario_id, run):
            card = self._scenario_cards.get(scenario_id)
            if card is not None:
                card.set_ready_unseen(False)
        path = self.repository.resolve_recorded_path(scenario_id, files[-1]) if scenario_id else Path(files[-1])
        self._open_path(path)


    def open_scenario_folder_by_id(self, scenario_id: str) -> None:
        if scenario_id:
            latest = self.repository.latest_run(scenario_id)
            if self.repository.mark_ready_report_viewed(scenario_id, latest):
                card = self._scenario_cards.get(scenario_id)
                if card is not None:
                    card.set_ready_unseen(False)
            self._open_path(self.repository.scenario_dir(scenario_id))


    def open_results_folder(self) -> None:
        if self.current_scenario:
            scenario_id = str(self.current_scenario.get("id", ""))
            latest = self.repository.latest_run(scenario_id)
            if self.repository.mark_ready_report_viewed(scenario_id, latest):
                card = self._scenario_cards.get(scenario_id)
                if card is not None:
                    card.set_ready_unseen(False)
            self._open_path(self.repository.results_dir(scenario_id))

    @staticmethod
    def _open_path(path: Path) -> None:
        path = path.resolve()
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            QMessageBox.warning(None, "Pfadöffnung", f"Pfad konnte nicht geöffnet werden: {path}\n{exc}")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_constructor_workspace_minimum_width()
        if hasattr(self, "scenario_grid") and getattr(self, "_scenario_tiles", None):
            self._relayout_scenario_grid()
        self._update_constructor_lock_watermark()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._storage_dialog is not None or self._reserving_on_close:
            event.ignore()
            return
        if getattr(self, "terminal_tab", None) is not None and self.terminal_tab.is_checking:
            QMessageBox.information(
                self,
                "Szenarioprüfung",
                "Die laufende Szenarioprüfung zuerst abschließen lassen",
            )
            self.tabs.setCurrentWidget(self.history_tab)
            event.ignore()
            return
        if self._step_editor_active:
            QMessageBox.information(
                self,
                "Aufgabenbearbeitung",
                "Aufgabe zuerst speichern oder die Bearbeitung abbrechen",
            )
            event.ignore()
            return
        running = [
            (scenario_id, worker)
            for scenario_id, worker in self.workers.items()
            if not worker.isFinished()
        ]
        if running:
            names = [
                str((self.execution_states.get(scenario_id) or {}).get("scenario_name") or scenario_id)
                for scenario_id, _worker in running
            ]
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Szenarioausführungen")
            if len(names) == 1:
                box.setText(f"Szenario '{names[0]}' wird noch ausgeführt")
            else:
                box.setText(f"{len(names)} Szenarien werden noch ausgeführt")
            box.setInformativeText(
                "Alle Ausführungen stoppen und Programm schließen oder Ausführungen fortsetzen? "
                'Nach dem vollständigen Schließen können Szenarien nicht im Hintergrund weiterlaufen'
            )
            stop_and_close = box.addButton("Stoppen und schließen", QMessageBox.ButtonRole.DestructiveRole)
            continue_running = box.addButton("Ausführungen fortsetzen", QMessageBox.ButtonRole.AcceptRole)
            box.setDefaultButton(continue_running)
            box.exec()
            if box.clickedButton() is stop_and_close:
                self._close_after_stop = True
                self._suppress_completion_messages = True
                for scenario_id, worker in running:
                    self._set_execution_status(scenario_id, "Szenario wird vor dem Schließen gestoppt…")
                    worker.cancel()
            event.ignore()
            return
        if self._source_preview_controller.is_running():
            self._close_after_stop = True
            self._cancel_editor_source_preview()
            event.ignore()
            return
        if automatic_reserve_enabled(self.paths.data_dir):
            self._reserving_on_close = True
            try:
                dialog = CloseReserveDialog(self.paths.data_dir, self)
                try:
                    confirmed = dialog.exec() == QDialog.DialogCode.Accepted
                finally:
                    dialog.deleteLater()
            finally:
                self._reserving_on_close = False
            if not confirmed:
                event.ignore()
                return
        event.accept()
