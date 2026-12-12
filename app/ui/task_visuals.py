from __future__ import annotations

import math
import ntpath
import re
import textwrap

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFontMetrics, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QHeaderView,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableWidget,
    QToolButton,
    QWidget,
)
from shiboken6 import isValid as _qt_object_is_valid

from app.core.parallel_workers import normalise_parallel_workers
from app.system_columns import SERVICE_PREFIX, VOLLSTAENDIGER_PFAD



GROUP_SOURCES = "Datenquellen"
GROUP_TRANSFORMS = "Transformationen"
GROUP_LINKS = "Verknüpfungen"
GROUP_RESULT = "Ausgabe"

GROUP_COLORS: dict[str, str] = {
    GROUP_SOURCES: "#0F6CBD",
    GROUP_TRANSFORMS: "#038387",
    GROUP_LINKS: "#8764B8",
    GROUP_RESULT: "#107C10",
}


PREVIEW_CELL_WRAP_CHARS = 45
PREVIEW_CELL_HORIZONTAL_PADDING = 18
_PREVIEW_FULL_PATH_HEADERS = {VOLLSTAENDIGER_PFAD, VOLLSTAENDIGER_PFAD.removeprefix(SERVICE_PREFIX)}


def _wrap_preview_cell_text(text: str, width: int = PREVIEW_CELL_WRAP_CHARS) -> str:
    """Estimate bounded column widths; never replace a cell's displayed value."""
    value = str(text or "")
    if not value:
        return ""
    wrapped_lines: list[str] = []
    source_lines = value.splitlines() or [value]
    for source_line in source_lines:
        if source_line == "":
            wrapped_lines.append("")
            continue
        parts = textwrap.wrap(
            source_line,
            width=max(1, int(width)),
            break_long_words=True,
            break_on_hyphens=False,
            replace_whitespace=False,
            drop_whitespace=False,
        )
        wrapped_lines.extend(parts or [""])
    return "\n".join(wrapped_lines)


def _wrap_preview_path(text: str, option: QStyleOptionViewItem, width: int) -> str:
    measure = option.fontMetrics.horizontalAdvance
    if measure(text) <= width or "\n" in text:
        return text
    drive, root, tail = ntpath.splitroot(text)
    components = re.split(r"(?<=[/\\])(?=[^/\\])", tail)
    components[0] = drive + root + components[0]

    lines: list[str] = []
    line = ""
    for component in components:
        candidate = line + component
        if line and measure(candidate) > width:
            lines.append(line)
            line = component
        else:
            line = candidate
    lines.append(line)

    wrapped: list[str] = []
    for line in lines:
        if measure(line) <= width:
            wrapped.append(line)
            continue
        # A single unusually long folder or file name still has to fit after narrowing the column.
        layout = QTextLayout(line, option.font)
        text_option = QTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.WrapAnywhere)
        layout.setTextOption(text_option)
        utf16 = line.encode("utf-16-le", "surrogatepass")
        layout.beginLayout()
        while (part := layout.createLine()).isValid():
            part.setLineWidth(width)
            start = part.textStart()
            end = start + part.textLength()
            wrapped.append(utf16[2 * start:2 * end].decode("utf-16-le", "surrogatepass"))
        layout.endLayout()
    return "\n".join(wrapped)


def configure_preview_table_layout(table: QTableWidget, *, wrap_chars: int = PREVIEW_CELL_WRAP_CHARS) -> None:
    if not _qt_object_is_valid(table):
        return

    table.setWordWrap(True)
    table.setTextElideMode(Qt.TextElideMode.ElideNone)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    header.setStretchLastSection(False)
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    path_columns = {
        column for column in range(table.columnCount())
        if (item := table.horizontalHeaderItem(column)) is not None and item.text() in _PREVIEW_FULL_PATH_HEADERS
    }
    path_delegate = getattr(table, "_preview_path_delegate", None)
    if path_delegate is None and path_columns:
        path_delegate = _PreviewPathDelegate(table)
        table._preview_path_delegate = path_delegate
    if path_delegate is not None:
        path_delegate.set_columns(path_columns)

    metrics = QFontMetrics(table.font())
    path_width_limit = max(1, int(wrap_chars)) * metrics.horizontalAdvance("n")
    for column in range(table.columnCount()):
        max_content_width = 0
        for row in range(table.rowCount()):
            item = table.item(row, column)
            if item is None:
                continue
            if column in path_columns:
                max_content_width = max(max_content_width, min(path_width_limit, metrics.horizontalAdvance(item.text())))
                continue
            wrapped = _wrap_preview_cell_text(item.text(), wrap_chars)
            # Qt's delegate wraps the original item text to the chosen width.
            # Inserting line breaks here would also discard literal spaces.
            for line in wrapped.split("\n"):
                max_content_width = max(max_content_width, metrics.horizontalAdvance(line))

        header_width = header.sectionSizeHint(column)
        target_width = max(header_width, max_content_width + PREVIEW_CELL_HORIZONTAL_PADDING)
        table.setColumnWidth(column, max(24, target_width))

    table.resizeRowsToContents()


def normalize_group_name(group: str) -> str:
    value = str(group)
    if value in GROUP_COLORS:
        return value
    return GROUP_TRANSFORMS


def group_color(group: str) -> QColor:
    return QColor(GROUP_COLORS.get(normalize_group_name(group), "#6B7280"))


def group_brush(group: str) -> QBrush:
    return QBrush(group_color(group))


def group_icon(group: str, size: int = 24) -> QIcon:
    logical_size = max(16, int(size))
    pixmap = QPixmap(logical_size, logical_size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    color = group_color(group)
    pen = QPen(color)
    pen.setWidthF(max(1.5, logical_size / 12.0))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    normalized = normalize_group_name(group)
    if normalized == GROUP_SOURCES:
        _draw_database(painter, logical_size, color)
    elif normalized == GROUP_TRANSFORMS:
        _draw_sliders(painter, logical_size, color)
    elif normalized == GROUP_LINKS:
        _draw_linked_rings(painter, logical_size, color)
    elif normalized == GROUP_RESULT:
        _draw_excel(painter, logical_size, color)
    else:
        painter.drawRoundedRect(QRectF(4, 4, logical_size - 8, logical_size - 8), 3, 3)

    painter.end()
    return QIcon(pixmap)


def _draw_database(painter: QPainter, size: int, color: QColor) -> None:
    x = size * 0.18
    y = size * 0.16
    width = size * 0.64
    ellipse_h = size * 0.24
    bottom = size * 0.82
    painter.drawEllipse(QRectF(x, y, width, ellipse_h))
    painter.drawLine(QPointF(x, y + ellipse_h / 2), QPointF(x, bottom - ellipse_h / 2))
    painter.drawLine(QPointF(x + width, y + ellipse_h / 2), QPointF(x + width, bottom - ellipse_h / 2))
    painter.drawArc(QRectF(x, size * 0.36, width, ellipse_h), 180 * 16, 180 * 16)
    painter.drawArc(QRectF(x, size * 0.56, width, ellipse_h), 180 * 16, 180 * 16)
    painter.drawArc(QRectF(x, bottom - ellipse_h, width, ellipse_h), 180 * 16, 180 * 16)


def _draw_sliders(painter: QPainter, size: int, color: QColor) -> None:
    left = size * 0.14
    right = size * 0.86
    ys = (size * 0.28, size * 0.50, size * 0.72)
    knobs = (size * 0.62, size * 0.38, size * 0.68)
    radius = size * 0.10
    for y, knob_x in zip(ys, knobs):
        painter.drawLine(QPointF(left, y), QPointF(right, y))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(knob_x, y), radius, radius)


def _draw_linked_rings(painter: QPainter, size: int, color: QColor) -> None:
    radius = size * 0.20
    left_center = QPointF(size * 0.42, size * 0.52)
    right_center = QPointF(size * 0.62, size * 0.48)
    painter.drawEllipse(left_center, radius, radius)
    painter.drawEllipse(right_center, radius, radius)


def _draw_excel(painter: QPainter, size: int, color: QColor) -> None:
    page = QRectF(size * 0.22, size * 0.10, size * 0.62, size * 0.78)
    fold = size * 0.20
    path = QPainterPath()
    path.moveTo(page.left(), page.top())
    path.lineTo(page.right() - fold, page.top())
    path.lineTo(page.right(), page.top() + fold)
    path.lineTo(page.right(), page.bottom())
    path.lineTo(page.left(), page.bottom())
    path.closeSubpath()
    painter.drawPath(path)
    painter.drawLine(
        QPointF(page.right() - fold, page.top()),
        QPointF(page.right() - fold, page.top() + fold),
    )
    painter.drawLine(
        QPointF(page.right() - fold, page.top() + fold),
        QPointF(page.right(), page.top() + fold),
    )

    badge = QRectF(size * 0.08, size * 0.34, size * 0.42, size * 0.40)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(color))
    painter.drawRoundedRect(badge, size * 0.04, size * 0.04)
    painter.setPen(QPen(QColor("white"), max(1.2, size / 14.0)))
    painter.drawLine(QPointF(badge.left() + size * 0.10, badge.top() + size * 0.09), QPointF(badge.right() - size * 0.10, badge.bottom() - size * 0.09))
    painter.drawLine(QPointF(badge.right() - size * 0.10, badge.top() + size * 0.09), QPointF(badge.left() + size * 0.10, badge.bottom() - size * 0.09))

    painter.setPen(QPen(color, max(1.0, size / 18.0)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    grid_left = size * 0.56
    grid_right = size * 0.76
    for y in (size * 0.48, size * 0.60, size * 0.72):
        painter.drawLine(QPointF(grid_left, y), QPointF(grid_right, y))
    painter.drawLine(QPointF(size * 0.66, size * 0.42), QPointF(size * 0.66, size * 0.76))



FLOW_INPUT_COLOR = "#0F6CBD"
FLOW_OUTPUT_COLOR = "#C42B1C"


def flow_icon(kind: str, size: int = 20) -> QIcon:
    logical_size = max(16, int(size))
    pixmap = QPixmap(logical_size, logical_size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    key = str(kind or "").strip().lower()
    circle_color = QColor(FLOW_INPUT_COLOR if key == "input" else FLOW_OUTPUT_COLOR)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(circle_color))
    margin = logical_size * 0.08
    painter.drawEllipse(QRectF(margin, margin, logical_size - 2 * margin, logical_size - 2 * margin))

    pen = QPen(QColor("white"))
    pen.setWidthF(max(1.6, logical_size / 9.0))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if key == "input":
        painter.drawLine(QPointF(logical_size * 0.28, logical_size * 0.50), QPointF(logical_size * 0.70, logical_size * 0.50))
        painter.drawLine(QPointF(logical_size * 0.70, logical_size * 0.50), QPointF(logical_size * 0.54, logical_size * 0.34))
        painter.drawLine(QPointF(logical_size * 0.70, logical_size * 0.50), QPointF(logical_size * 0.54, logical_size * 0.66))
    else:
        painter.drawLine(QPointF(logical_size * 0.72, logical_size * 0.50), QPointF(logical_size * 0.30, logical_size * 0.50))
        painter.drawLine(QPointF(logical_size * 0.30, logical_size * 0.50), QPointF(logical_size * 0.46, logical_size * 0.34))
        painter.drawLine(QPointF(logical_size * 0.30, logical_size * 0.50), QPointF(logical_size * 0.46, logical_size * 0.66))

    painter.end()
    return QIcon(pixmap)


ACTION_ICON_COLOR = "#5F6368"
ACTION_ICON_DISABLED_COLOR = "#A6AAB0"
ITEM_BORDER_COLOR = "palette(mid)"
ACTION_BUTTON_SIZE = 28
ACTION_ICON_SIZE = 18


def _center_action_pixmap(pixmap: QPixmap) -> QPixmap:
    """Center the *visible* icon strokes, not just its transparent canvas.

    The small action glyphs use slightly different drawing margins. On Windows,
    especially for the odd-sized 17 px table icons, that makes their painted
    bounds look displaced although QToolButton centers the pixmap itself.
    The check runs on device pixels, so 125/150/175% UI scaling remains stable.
    """
    image = pixmap.toImage()
    width, height = image.width(), image.height()
    left, top, right, bottom = width, height, -1, -1
    for y in range(height):
        for x in range(width):
            if ((int(image.pixel(x, y)) >> 24) & 0xff) < 16:
                continue
            left = min(left, x)
            top = min(top, y)
            right = max(right, x)
            bottom = max(bottom, y)
    if right < left:
        return pixmap

    # The ideal visual center is (width - 1) / 2, in device pixels.
    shift_x = (width - 1 - left - right) / 2.0
    shift_y = (height - 1 - top - bottom) / 2.0
    if abs(shift_x) < 0.01 and abs(shift_y) < 0.01:
        return pixmap
    centered = QPixmap(pixmap.size())
    centered.setDevicePixelRatio(pixmap.devicePixelRatioF())
    centered.fill(Qt.GlobalColor.transparent)
    painter = QPainter(centered)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    scale = pixmap.devicePixelRatioF()
    painter.drawPixmap(QPointF(shift_x / scale, shift_y / scale), pixmap)
    painter.end()
    return centered


def action_icon(name: str, size: int = 20, color: str | QColor = ACTION_ICON_COLOR) -> QIcon:
    logical_size = max(16, int(size))
    # Paint at double resolution to preserve subpixel centering at small sizes.
    scale = 2
    pixmap = QPixmap(logical_size * scale, logical_size * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    icon_color = color if isinstance(color, QColor) else QColor(color)
    pen = QPen(icon_color)
    pen.setWidthF(max(1.4, logical_size / 12.0))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    key = str(name).strip().lower()
    if key == "add":
        painter.drawLine(QPointF(logical_size * 0.22, logical_size * 0.50), QPointF(logical_size * 0.78, logical_size * 0.50))
        painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.22), QPointF(logical_size * 0.50, logical_size * 0.78))
    elif key == "back":
        painter.drawLine(QPointF(logical_size * 0.76, logical_size * 0.50), QPointF(logical_size * 0.25, logical_size * 0.50))
        painter.drawLine(QPointF(logical_size * 0.25, logical_size * 0.50), QPointF(logical_size * 0.46, logical_size * 0.29))
        painter.drawLine(QPointF(logical_size * 0.25, logical_size * 0.50), QPointF(logical_size * 0.46, logical_size * 0.71))
    elif key == "forward":
        painter.drawLine(QPointF(logical_size * 0.24, logical_size * 0.50), QPointF(logical_size * 0.75, logical_size * 0.50))
        painter.drawLine(QPointF(logical_size * 0.75, logical_size * 0.50), QPointF(logical_size * 0.54, logical_size * 0.29))
        painter.drawLine(QPointF(logical_size * 0.75, logical_size * 0.50), QPointF(logical_size * 0.54, logical_size * 0.71))
    elif key == "cancel":
        painter.drawLine(QPointF(logical_size * 0.28, logical_size * 0.28), QPointF(logical_size * 0.72, logical_size * 0.72))
        painter.drawLine(QPointF(logical_size * 0.72, logical_size * 0.28), QPointF(logical_size * 0.28, logical_size * 0.72))
    elif key == "save":
        body = QRectF(logical_size * 0.20, logical_size * 0.16, logical_size * 0.60, logical_size * 0.68)
        painter.drawRoundedRect(body, logical_size * 0.04, logical_size * 0.04)
        painter.drawRect(QRectF(logical_size * 0.31, logical_size * 0.18, logical_size * 0.34, logical_size * 0.22))
        painter.drawRoundedRect(QRectF(logical_size * 0.31, logical_size * 0.55, logical_size * 0.38, logical_size * 0.22), logical_size * 0.03, logical_size * 0.03)
    elif key == "database":
        left, width, height = logical_size * 0.19, logical_size * 0.62, logical_size * 0.24
        top, bottom = logical_size * 0.24, logical_size * 0.76
        painter.drawEllipse(QRectF(left, top - height / 2, width, height))
        for x in (left, left + width):
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))
        for center_y in (logical_size * 0.41, logical_size * 0.585, bottom):
            painter.drawArc(QRectF(left, center_y - height / 2, width, height), 180 * 16, 180 * 16)
    elif key == "play":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(icon_color))
        path = QPainterPath()
        path.moveTo(logical_size * 0.30, logical_size * 0.20)
        path.lineTo(logical_size * 0.78, logical_size * 0.50)
        path.lineTo(logical_size * 0.30, logical_size * 0.80)
        path.closeSubpath()
        painter.drawPath(path)
    elif key == "stop":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(icon_color))
        painter.drawRoundedRect(
            QRectF(logical_size * 0.25, logical_size * 0.25, logical_size * 0.50, logical_size * 0.50),
            logical_size * 0.04,
            logical_size * 0.04,
        )
    elif key == "copy":
        painter.drawRoundedRect(QRectF(logical_size * 0.30, logical_size * 0.18, logical_size * 0.52, logical_size * 0.54), logical_size * 0.06, logical_size * 0.06)
        painter.drawRoundedRect(QRectF(logical_size * 0.18, logical_size * 0.30, logical_size * 0.52, logical_size * 0.54), logical_size * 0.06, logical_size * 0.06)
    elif key == "edit":
        painter.drawLine(QPointF(logical_size * 0.24, logical_size * 0.72), QPointF(logical_size * 0.67, logical_size * 0.29))
        painter.drawLine(QPointF(logical_size * 0.31, logical_size * 0.79), QPointF(logical_size * 0.74, logical_size * 0.36))
        painter.drawLine(QPointF(logical_size * 0.24, logical_size * 0.72), QPointF(logical_size * 0.20, logical_size * 0.84))
        painter.drawLine(QPointF(logical_size * 0.20, logical_size * 0.84), QPointF(logical_size * 0.31, logical_size * 0.79))
        painter.drawLine(QPointF(logical_size * 0.67, logical_size * 0.29), QPointF(logical_size * 0.74, logical_size * 0.36))
    elif key == "delete":
        painter.drawLine(QPointF(logical_size * 0.24, logical_size * 0.30), QPointF(logical_size * 0.76, logical_size * 0.30))
        painter.drawLine(QPointF(logical_size * 0.39, logical_size * 0.21), QPointF(logical_size * 0.61, logical_size * 0.21))
        painter.drawRoundedRect(QRectF(logical_size * 0.30, logical_size * 0.35, logical_size * 0.40, logical_size * 0.45), logical_size * 0.04, logical_size * 0.04)
        painter.drawLine(QPointF(logical_size * 0.43, logical_size * 0.43), QPointF(logical_size * 0.43, logical_size * 0.70))
        painter.drawLine(QPointF(logical_size * 0.57, logical_size * 0.43), QPointF(logical_size * 0.57, logical_size * 0.70))
    elif key in {"up", "down"}:
        if key == "up":
            painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.78), QPointF(logical_size * 0.50, logical_size * 0.24))
            painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.24), QPointF(logical_size * 0.28, logical_size * 0.46))
            painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.24), QPointF(logical_size * 0.72, logical_size * 0.46))
        else:
            painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.22), QPointF(logical_size * 0.50, logical_size * 0.76))
            painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.76), QPointF(logical_size * 0.28, logical_size * 0.54))
            painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.76), QPointF(logical_size * 0.72, logical_size * 0.54))
    elif key == "position":
        # Compact text insertion caret above a baseline: an established visual
        # cue for entering a specific position, without another image asset.
        painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.23), QPointF(logical_size * 0.50, logical_size * 0.67))
        painter.drawLine(QPointF(logical_size * 0.36, logical_size * 0.23), QPointF(logical_size * 0.64, logical_size * 0.23))
        painter.drawLine(QPointF(logical_size * 0.36, logical_size * 0.67), QPointF(logical_size * 0.64, logical_size * 0.67))
        painter.drawLine(QPointF(logical_size * 0.23, logical_size * 0.79), QPointF(logical_size * 0.77, logical_size * 0.79))
    elif key == "preview":
        painter.drawEllipse(QPointF(logical_size * 0.43, logical_size * 0.43), logical_size * 0.23, logical_size * 0.23)
        painter.drawLine(QPointF(logical_size * 0.60, logical_size * 0.60), QPointF(logical_size * 0.82, logical_size * 0.82))
    elif key == "configure":
        ys = (logical_size * 0.30, logical_size * 0.50, logical_size * 0.70)
        xs = (logical_size * 0.62, logical_size * 0.38, logical_size * 0.66)
        for y, x in zip(ys, xs):
            painter.drawLine(QPointF(logical_size * 0.18, y), QPointF(logical_size * 0.82, y))
            painter.drawEllipse(QPointF(x, y), logical_size * 0.075, logical_size * 0.075)
    elif key in {"settings", "gear"}:
        center = QPointF(logical_size * 0.50, logical_size * 0.50)
        inner_radius = logical_size * 0.13
        ring_radius = logical_size * 0.25
        outer_radius = logical_size * 0.36
        painter.drawEllipse(center, inner_radius, inner_radius)
        painter.drawEllipse(center, ring_radius, ring_radius)
        for index in range(8):
            angle = math.radians(index * 45.0)
            start = QPointF(
                center.x() + math.cos(angle) * ring_radius,
                center.y() + math.sin(angle) * ring_radius,
            )
            end = QPointF(
                center.x() + math.cos(angle) * outer_radius,
                center.y() + math.sin(angle) * outer_radius,
            )
            painter.drawLine(start, end)
    elif key == "refresh":
        rect = QRectF(logical_size * 0.18, logical_size * 0.18, logical_size * 0.64, logical_size * 0.64)
        painter.drawArc(rect, 38 * 16, 272 * 16)
        painter.drawLine(
            QPointF(logical_size * 0.66, logical_size * 0.18),
            QPointF(logical_size * 0.82, logical_size * 0.20),
        )
        painter.drawLine(
            QPointF(logical_size * 0.82, logical_size * 0.20),
            QPointF(logical_size * 0.76, logical_size * 0.36),
        )
    elif key in {"warning", "attention"}:
        triangle = QPainterPath()
        triangle.moveTo(logical_size * 0.50, logical_size * 0.125)
        triangle.lineTo(logical_size * 0.917, logical_size * 0.875)
        triangle.lineTo(logical_size * 0.083, logical_size * 0.875)
        triangle.closeSubpath()
        painter.drawPath(triangle)
        painter.drawLine(
            QPointF(logical_size * 0.50, logical_size * 0.375),
            QPointF(logical_size * 0.50, logical_size * 0.583),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(icon_color))
        painter.drawEllipse(
            QPointF(logical_size * 0.50, logical_size * 0.725),
            logical_size * 0.042,
            logical_size * 0.042,
        )
    elif key == "info":
        painter.drawEllipse(
            QPointF(logical_size * 0.50, logical_size * 0.50),
            logical_size * 0.34,
            logical_size * 0.34,
        )
        painter.drawEllipse(
            QPointF(logical_size * 0.50, logical_size * 0.34),
            logical_size * 0.025,
            logical_size * 0.025,
        )
        painter.drawLine(
            QPointF(logical_size * 0.50, logical_size * 0.46),
            QPointF(logical_size * 0.50, logical_size * 0.68),
        )
    elif key in {"file", "document"}:
        page = QRectF(logical_size * 0.22, logical_size * 0.12, logical_size * 0.56, logical_size * 0.76)
        fold = logical_size * 0.20
        path = QPainterPath()
        path.moveTo(page.left(), page.top())
        path.lineTo(page.right() - fold, page.top())
        path.lineTo(page.right(), page.top() + fold)
        path.lineTo(page.right(), page.bottom())
        path.lineTo(page.left(), page.bottom())
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(
            QPointF(page.right() - fold, page.top()),
            QPointF(page.right() - fold, page.top() + fold),
        )
        painter.drawLine(
            QPointF(page.right() - fold, page.top() + fold),
            QPointF(page.right(), page.top() + fold),
        )
        for y in (0.48, 0.61, 0.74):
            painter.drawLine(
                QPointF(logical_size * 0.34, logical_size * y),
                QPointF(logical_size * 0.66, logical_size * y),
            )
    elif key == "folder":
        folder_path = QPainterPath()
        folder_path.moveTo(logical_size * 0.14, logical_size * 0.30)
        folder_path.lineTo(logical_size * 0.38, logical_size * 0.30)
        folder_path.lineTo(logical_size * 0.47, logical_size * 0.40)
        folder_path.lineTo(logical_size * 0.86, logical_size * 0.40)
        folder_path.lineTo(logical_size * 0.80, logical_size * 0.78)
        folder_path.lineTo(logical_size * 0.18, logical_size * 0.78)
        folder_path.closeSubpath()
        painter.drawPath(folder_path)
        painter.drawLine(
            QPointF(logical_size * 0.16, logical_size * 0.40),
            QPointF(logical_size * 0.84, logical_size * 0.40),
        )
    elif key == "lock":
        body = QRectF(logical_size * 0.24, logical_size * 0.44, logical_size * 0.52, logical_size * 0.38)
        painter.drawRoundedRect(body, logical_size * 0.06, logical_size * 0.06)
        shackle = QPainterPath()
        shackle.moveTo(logical_size * 0.34, logical_size * 0.44)
        shackle.lineTo(logical_size * 0.34, logical_size * 0.34)
        shackle.cubicTo(
            logical_size * 0.34,
            logical_size * 0.17,
            logical_size * 0.66,
            logical_size * 0.17,
            logical_size * 0.66,
            logical_size * 0.34,
        )
        shackle.lineTo(logical_size * 0.66, logical_size * 0.44)
        painter.drawPath(shackle)
        painter.drawEllipse(QPointF(logical_size * 0.50, logical_size * 0.61), logical_size * 0.035, logical_size * 0.035)
        painter.drawLine(QPointF(logical_size * 0.50, logical_size * 0.64), QPointF(logical_size * 0.50, logical_size * 0.72))
    elif key in {"unlock", "key"}:
        center = QPointF(logical_size * 0.34, logical_size * 0.39)
        radius = logical_size * 0.16
        painter.drawEllipse(center, radius, radius)
        painter.drawEllipse(center, logical_size * 0.055, logical_size * 0.055)
        painter.drawLine(
            QPointF(logical_size * 0.45, logical_size * 0.50),
            QPointF(logical_size * 0.78, logical_size * 0.79),
        )
        painter.drawLine(
            QPointF(logical_size * 0.64, logical_size * 0.67),
            QPointF(logical_size * 0.72, logical_size * 0.59),
        )
        painter.drawLine(
            QPointF(logical_size * 0.72, logical_size * 0.74),
            QPointF(logical_size * 0.80, logical_size * 0.66),
        )
    else:
        painter.drawRoundedRect(QRectF(logical_size * 0.20, logical_size * 0.20, logical_size * 0.60, logical_size * 0.60), logical_size * 0.08, logical_size * 0.08)

    painter.end()
    pixmap = _center_action_pixmap(pixmap)
    icon = QIcon()
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Disabled, QIcon.Mode.Active, QIcon.Mode.Selected):
        icon.addPixmap(pixmap, mode, QIcon.State.Off)
        icon.addPixmap(pixmap, mode, QIcon.State.On)
    return icon


class _RoundHoverIconController(QObject):

    def __init__(self, button: QToolButton, icon_name: str, icon_pixels: int) -> None:
        super().__init__(button)
        self._button = button
        self._icon_name = str(icon_name)
        self._icon_pixels = max(16, int(icon_pixels))
        self._normal_icon = action_icon(self._icon_name, self._icon_pixels, ACTION_ICON_COLOR)
        self._hover_icon = action_icon(self._icon_name, self._icon_pixels, "#FFFFFF")
        self._disabled_icon = action_icon(self._icon_name, self._icon_pixels, ACTION_ICON_DISABLED_COLOR)
        button.installEventFilter(self)
        self.refresh()

    def refresh(self) -> None:
        button = self._button
        if not _qt_object_is_valid(button):
            return
        if not button.isEnabled():
            button.setIcon(self._disabled_icon)
        elif button.underMouse():
            button.setIcon(self._hover_icon)
        else:
            button.setIcon(self._normal_icon)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._button and event.type() in (
            QEvent.Type.Enter,
            QEvent.Type.Leave,
            QEvent.Type.EnabledChange,
            QEvent.Type.Show,
        ):
            QTimer.singleShot(0, self.refresh)
        return False


def install_round_hover_icon(button: QToolButton, icon_name: str, icon_pixels: int = 20) -> None:
    existing = getattr(button, "_round_hover_icon_controller", None)
    if existing is not None:
        try:
            button.removeEventFilter(existing)
        except RuntimeError:
            pass
    controller = _RoundHoverIconController(button, icon_name, icon_pixels)
    setattr(button, "_round_hover_icon_controller", controller)


def process_count_icon(count: int, size: int = 24, color: str | QColor = ACTION_ICON_COLOR) -> QIcon:
    """Draw the worker mode as a filled processor chip with its number.

    The fill is provided by the scenario accent palette.  Vector painting at
    double resolution keeps the small chip legible on high-DPI Windows screens.
    """
    logical_size = max(18, int(size))
    workers = normalise_parallel_workers(count)
    fill_color = QColor(color)
    # Use a transparent high-resolution canvas so the contacts remain crisp.
    scale = 2
    pixmap = QPixmap(logical_size * scale, logical_size * scale)
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

    ink = QColor("#000000")
    body = QRectF(logical_size * 0.20, logical_size * 0.20,
                  logical_size * 0.60, logical_size * 0.60)
    pen = QPen(ink, max(1.15, logical_size * 0.067))
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    # Three contacts on each side, matching the selected chip illustration.
    for fraction in (0.325, 0.5, 0.675):
        position = logical_size * fraction
        painter.drawLine(QPointF(position, logical_size * 0.07),
                         QPointF(position, body.top()))
        painter.drawLine(QPointF(position, body.bottom()),
                         QPointF(position, logical_size * 0.93))
        painter.drawLine(QPointF(logical_size * 0.07, position),
                         QPointF(body.left(), position))
        painter.drawLine(QPointF(body.right(), position),
                         QPointF(logical_size * 0.93, position))

    painter.setBrush(QBrush(fill_color))
    painter.drawRoundedRect(body, logical_size * 0.055, logical_size * 0.055)

    # Orange supports dark lettering; blue and near-black require light text.
    brightness = (fill_color.red() * 299 + fill_color.green() * 587
                  + fill_color.blue() * 114) / 1000
    painter.setPen(QColor("#000000") if brightness >= 140 else QColor("#FFFFFF"))
    font = painter.font()
    font.setBold(True)
    font.setPixelSize(max(11, round(logical_size * 0.52)))
    painter.setFont(font)
    text_rect = QRectF(body)
    text_rect.translate(0.0, -max(0.0, logical_size * 0.055 - 1.0))
    painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, str(workers))
    painter.end()
    return QIcon(pixmap)


def configure_action_tool_button(
    button: QToolButton,
    icon_name: str,
    *,
    color: str | QColor = ACTION_ICON_COLOR,
    button_size: int = ACTION_BUTTON_SIZE,
    icon_pixels: int = ACTION_ICON_SIZE,
) -> None:
    size = max(24, int(button_size))
    icon_size = max(16, min(int(icon_pixels), size - 6))
    button.setIcon(action_icon(icon_name, icon_size, color))
    button.setIconSize(QSize(icon_size, icon_size))
    button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    button.setContentsMargins(0, 0, 0, 0)
    button.setAutoRaise(True)
    button.setFixedSize(size, size)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)


TABLE_ACTION_ICON_PROPERTY = "tableActionIcon"


def table_action_column_width(
    button_count: int,
    *,
    button_size: int = ACTION_BUTTON_SIZE,
    spacing: int = 2,
    horizontal_margins: int = 4,
) -> int:
    count = max(1, int(button_count))
    size = max(24, int(button_size))
    gaps = max(0, count - 1) * max(0, int(spacing))
    return count * size + gaps + max(0, int(horizontal_margins)) + 8




class _NeutralTableItemDelegate(QStyledItemDelegate):
    """Paint table items without native selection, focus or hover fills.

    The logical current/selected row remains available to keyboard commands and
    action buttons.  Only the native colored overlay is suppressed so that an
    item's own semantic background (for example an error marker) stays visible.
    """

    def paint(self, painter, option, index) -> None:  # type: ignore[override]
        clean = QStyleOptionViewItem(option)
        clean.state &= ~QStyle.StateFlag.State_Selected
        clean.state &= ~QStyle.StateFlag.State_HasFocus
        clean.state &= ~QStyle.StateFlag.State_MouseOver
        super().paint(painter, clean, index)


class _PreviewPathDelegate(_NeutralTableItemDelegate):
    def __init__(self, table: QTableWidget) -> None:
        super().__init__(table)
        self.table = table
        self._columns: set[int] = set()
        self._row_reflow = QTimer(self)
        self._row_reflow.setSingleShot(True)
        self._row_reflow.timeout.connect(table.resizeRowsToContents)
        table.horizontalHeader().sectionResized.connect(self._column_resized)

    def set_columns(self, columns: set[int]) -> None:
        for column in self._columns - columns:
            self.table.setItemDelegateForColumn(column, None)
        for column in columns - self._columns:
            self.table.setItemDelegateForColumn(column, self)
        self._columns = columns

    def _column_resized(self, column: int, _old_size: int, _new_size: int) -> None:
        if column in self._columns:
            self._row_reflow.start(0)

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:
        super().initStyleOption(option, index)
        if "\n" in option.text or not ("/" in option.text or "\\" in option.text):
            return
        margin = self.table.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, option, self.table) + 1
        width = self.table.columnWidth(index.column()) - 2 * margin - int(self.table.showGrid())
        # The native item style lays out Unicode line separators in both painting and size hints.
        option.text = _wrap_preview_path(option.text, option, max(1, width)).replace("\n", "\u2028")
        option.features &= ~QStyleOptionViewItem.ViewItemFeature.WrapText


class _NeutralActionColumnDelegate(_NeutralTableItemDelegate):
    pass

def refresh_table_action_icons(
    table: QTableWidget,
    action_column: int,
    *,
    icon_property: str = TABLE_ACTION_ICON_PROPERTY,
    icon_pixels: int = ACTION_ICON_SIZE,
) -> None:
    if table is None or not _qt_object_is_valid(table):
        return
    if action_column < 0 or action_column >= table.columnCount():
        return
    palette = table.palette()
    base_bg = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Base)
    alternate_bg = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.AlternateBase)

    for row in range(table.rowCount()):
        for column in range(table.columnCount()):
            embedded = table.cellWidget(row, column)
            if embedded is None:
                continue

            # Нативные поля ввода рисуют собственную рамку. Не заменяем их стиль
            # стилем контейнера таблицы: иначе на Windows может исчезнуть нижняя
            # граница ComboBox/LineEdit, а пользовательская подсветка ошибок сбрасывается.
            if any(
                embedded.inherits(class_name)
                for class_name in ("QComboBox", "QLineEdit", "QAbstractSpinBox")
            ):
                continue

            name = embedded.objectName() or "TableEmbeddedCell"
            embedded.setObjectName(name)
            embedded.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            if column == action_column:
                neutral = alternate_bg if table.alternatingRowColors() and row % 2 else base_bg
                background_css = neutral.name()
            else:
                background_css = "transparent"
            embedded.setStyleSheet(
                f"QWidget#{name} {{ background-color: {background_css}; border: none; }}"
            )

        cell = table.cellWidget(row, action_column)
        if cell is None:
            continue
        for button in cell.findChildren(QToolButton):
            icon_name = str(button.property(icon_property) or "")
            if not icon_name:
                continue
            icon_color = ACTION_ICON_COLOR if button.isEnabled() else ACTION_ICON_DISABLED_COLOR
            button.setIcon(action_icon(icon_name, icon_pixels, icon_color))


class _TableActionStateController(QObject):

    def __init__(
        self,
        table: QTableWidget,
        action_column: int,
        *,
        icon_property: str,
        icon_pixels: int,
    ) -> None:
        super().__init__(table)
        self.table = table
        self.action_column = int(action_column)
        self.icon_property = str(icon_property)
        self.icon_pixels = int(icon_pixels)
        self._table_alive = True
        table.destroyed.connect(self._table_destroyed)
        table.itemSelectionChanged.connect(self.refresh)
        table.currentCellChanged.connect(lambda *_args: self.refresh())
        table.installEventFilter(self)
        table.viewport().installEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._focus_changed)
        self.refresh()

    def _table_destroyed(self, *_args) -> None:
        self._table_alive = False

    def _schedule_refresh(self) -> None:
        if not self._table_alive or not _qt_object_is_valid(self.table):
            return
        QTimer.singleShot(0, self.refresh)

    def _focus_changed(self, _old, _new) -> None:
        self._schedule_refresh()

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        event_type = event.type()
        if event_type in {
            QEvent.Type.FocusIn,
            QEvent.Type.FocusOut,
            QEvent.Type.WindowActivate,
            QEvent.Type.WindowDeactivate,
            QEvent.Type.PaletteChange,
            QEvent.Type.EnabledChange,
        }:
            self._schedule_refresh()
        return super().eventFilter(watched, event)

    def refresh(self) -> None:
        if not self._table_alive or not _qt_object_is_valid(self.table):
            return
        refresh_table_action_icons(
            self.table,
            self.action_column,
            icon_property=self.icon_property,
            icon_pixels=self.icon_pixels,
        )


def configure_table_actions_column(
    table: QTableWidget,
    action_column: int,
    button_count: int,
    *,
    button_size: int = ACTION_BUTTON_SIZE,
    spacing: int = 2,
    horizontal_margins: int = 4,
    icon_property: str = TABLE_ACTION_ICON_PROPERTY,
    icon_pixels: int = ACTION_ICON_SIZE,
) -> None:
    install_first_row_top_border(table)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(action_column, QHeaderView.ResizeMode.Fixed)
    delegate = getattr(table, "_neutral_action_column_delegate", None)
    if not isinstance(delegate, _NeutralActionColumnDelegate):
        delegate = _NeutralActionColumnDelegate(table)
        setattr(table, "_neutral_action_column_delegate", delegate)
    table.setItemDelegateForColumn(action_column, delegate)
    table.setColumnWidth(
        action_column,
        table_action_column_width(
            button_count,
            button_size=button_size,
            spacing=spacing,
            horizontal_margins=horizontal_margins,
        ),
    )
    controller = getattr(table, "_table_action_state_controller", None)
    if isinstance(controller, _TableActionStateController):
        controller.action_column = int(action_column)
        controller.icon_property = str(icon_property)
        controller.icon_pixels = int(icon_pixels)
        controller.refresh()
    else:
        controller = _TableActionStateController(
            table,
            action_column,
            icon_property=icon_property,
            icon_pixels=icon_pixels,
        )
        setattr(table, "_table_action_state_controller", controller)


def configure_round_add_button(button: QToolButton, size: int = 40) -> None:
    diameter = max(32, int(size))
    install_round_hover_icon(button, "add", 20)
    button.setIconSize(QSize(20, 20))
    button.setAutoRaise(False)
    button.setFixedSize(diameter, diameter)
    radius = diameter // 2
    button.setStyleSheet(
        "QToolButton {"
        " border: 1px solid palette(mid);"
        f" border-radius: {radius}px;"
        " background: palette(button);"
        " padding: 0px;"
        "}"
        f"QToolButton:hover {{ background: {GROUP_COLORS[GROUP_SOURCES]}; border-color: {GROUP_COLORS[GROUP_SOURCES]}; }}"
        f"QToolButton:pressed {{ background: {GROUP_COLORS[GROUP_SOURCES]}; border-color: {GROUP_COLORS[GROUP_SOURCES]}; }}"
        "QToolButton:disabled { background: palette(window); }"
    )


class PreviewIconWidget(QWidget):

    def __init__(self, icon_size: int = 30, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon_size = max(16, int(icon_size))
        self.setMinimumHeight(self._icon_size + 8)

    def sizeHint(self) -> QSize:
        return QSize(self._icon_size + 16, self._icon_size + 8)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor(GROUP_COLORS[GROUP_SOURCES])
        pen = QPen(color)
        pen.setWidthF(max(1.5, self._icon_size / 12.0))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        left = (self.width() - self._icon_size) / 2.0
        top = (self.height() - self._icon_size) / 2.0
        radius = self._icon_size * 0.24
        center = QPointF(left + self._icon_size * 0.43, top + self._icon_size * 0.43)
        painter.drawEllipse(center, radius, radius)
        painter.drawLine(
            QPointF(left + self._icon_size * 0.60, top + self._icon_size * 0.60),
            QPointF(left + self._icon_size * 0.84, top + self._icon_size * 0.84),
        )
        painter.end()


def icon_size(size: int = 24) -> QSize:
    return QSize(size, size)


def install_first_row_top_border(view: QAbstractItemView) -> None:
    if isinstance(view, QTableWidget):
        delegate = getattr(view, "_neutral_table_item_delegate", None)
        if not isinstance(delegate, _NeutralTableItemDelegate):
            delegate = _NeutralTableItemDelegate(view)
            setattr(view, "_neutral_table_item_delegate", delegate)
            view.setItemDelegate(delegate)
        view.horizontalHeader().setHighlightSections(False)
        view.verticalHeader().setHighlightSections(False)
        view.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        view.setShowGrid(True)
        marker = "/* ReportFlowUniformTableHeader */"
        current_style = view.styleSheet()
        if marker not in current_style:
            view.setStyleSheet(
                current_style
                + marker
                + f" QTableWidget {{ gridline-color: {ITEM_BORDER_COLOR}; border: 1px solid {ITEM_BORDER_COLOR}; border-radius: 0px; }}"
                + f" QTableWidget QHeaderView::section {{ background: palette(button); color: palette(button-text); border: 0; border-bottom: 1px solid {ITEM_BORDER_COLOR}; padding: 3px; }}"
            )
