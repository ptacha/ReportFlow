from __future__ import annotations

from html import escape
from math import ceil
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen, QPolygonF, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid as _qt_object_is_valid

STEP_CARD_MIN_WIDTH = 535
# A muted red tint makes unused result cards visible even without tracing lines.
UNUSED_CARD_BACKGROUND = "#FCEAEA"
DEPENDENCY_RAIL_WIDTH = 117
STEP_CHAIN_MIN_WIDTH = 700
STEP_CHAIN_MARGIN_LEFT = 12
STEP_CHAIN_MARGIN_RIGHT = 18
STEP_CHAIN_RAIL_CARD_SPACING = 8
STEP_CHAIN_WIDTH_SAFETY = 4
DEPENDENCY_MIN_LANES = 6
DEPENDENCY_BASE_LANES = 10
DEPENDENCY_MAX_LANES = 15
DEPENDENCY_LANE_LEFT = 10.0
DEPENDENCY_LANE_STEP = 9.0
FLOW_SOFT_BREAK = "\u200b"


def dependency_rail_width_for_lanes(lane_count: int) -> int:
    """Return rail width for the current graph without wasting task-card space.

    The established 117 px rail is retained through ten tracks.  Tracks
    11..15 grow outward to the left by exactly one lane step each, so existing
    scenarios keep their familiar geometry while dense graphs gain real room.
    """
    count = max(DEPENDENCY_MIN_LANES, min(DEPENDENCY_MAX_LANES, int(lane_count or 0)))
    extra = max(0, count - DEPENDENCY_BASE_LANES)
    return int(round(DEPENDENCY_RAIL_WIDTH + (extra * DEPENDENCY_LANE_STEP)))


def step_chain_minimum_width_for_lanes(
    lane_count: int,
    *,
    vertical_scrollbar_extent: int,
    frame_width: int,
) -> int:
    """Minimum constructor width that keeps the complete task-card border visible."""
    rail_width = dependency_rail_width_for_lanes(lane_count)
    required = (
        STEP_CHAIN_MARGIN_LEFT
        + rail_width
        + STEP_CHAIN_RAIL_CARD_SPACING
        + STEP_CARD_MIN_WIDTH
        + STEP_CHAIN_MARGIN_RIGHT
        + max(0, int(vertical_scrollbar_extent))
        + (2 * max(0, int(frame_width)))
        + STEP_CHAIN_WIDTH_SAFETY
    )
    return max(STEP_CHAIN_MIN_WIDTH, required)


def _flow_text_with_path_breaks(value: str) -> str:
    """Add invisible line-break opportunities after both path separators."""
    text = str(value or "")
    return text.replace("\\", "\\" + FLOW_SOFT_BREAK).replace("/", "/" + FLOW_SOFT_BREAK)


DEPENDENCY_LEVEL_COLORS = (
    "#2F77B8",
    "#2A8C82",
    "#7A5DA8",
    "#C47A32",
    "#4B8F5A",
    "#B05D82",
)


from app.texts_de import (
    task_direct_source_text,
    task_input_values,
    task_output_file_text,
    task_output_values,
    task_list_display_name,
    TASK_DESCRIPTION_LABEL,
    TASK_DESCRIPTION_IMPORTANT,
)
from app.connection_routing import (
    assign_connection_lanes_dynamic,
    assign_source_endpoint_positions_by_lane,
    assign_target_endpoint_positions_by_lane,
    direct_incoming_edge_keys,
    direct_outgoing_edge_keys,
    unconsumed_result_step_ids,
)
from app.excel_outputs import excel_passthrough_specs, excel_passthrough_output_refs
from app.document_outputs import document_outputs
from app.conversion_errors import conversion_error_output
from app.source_exclusions import excluded_output
from app.xml_outputs import xml_rejected_output


from app.step_description import description_is_important, limit_description

from .task_visuals import (
    action_icon,
    configure_action_tool_button,
    configure_round_add_button,
    group_color,
    group_icon,
    flow_icon,
    normalize_group_name,
)


class DependencyRail(QWidget):
    capacity_changed = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lane_count = DEPENDENCY_MIN_LANES
        self._lane_indices_cache: dict[tuple[str, str, str, int, int], int] = {}
        self.setFixedWidth(dependency_rail_width_for_lanes(self._lane_count))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self._cards: dict[str, StepCard] = {}
        self._edges: list[dict[str, Any]] = []
        self._unused_outputs: list[dict[str, Any]] = []
        self._selected_step_id = ""
        self._has_excel_sink = False
        self._live_edge_keys: set[tuple[str, str, str, int, int]] = set()
        self._active_edge_keys: set[tuple[str, str, str, int, int]] = set()
        self._highlight_mode = "incoming"
        self._inactive_edges_dotted = False

    def clear_graph(self) -> None:
        self._cards = {}
        self._edges = []
        self._unused_outputs = []
        self._selected_step_id = ""
        self._has_excel_sink = False
        self._live_edge_keys = set()
        self._active_edge_keys = set()
        self._apply_lane_capacity({}, DEPENDENCY_MIN_LANES)
        self.update()

    @staticmethod
    def _edge_key(edge: dict[str, Any]) -> tuple[str, str, str, int, int]:
        # Include both row indices. The same output may intentionally feed more
        # than one input of the same consumer; those are separate visual edges
        # and must never collapse onto one routing key.
        return (
            str(edge.get("producer_id", "")),
            str(edge.get("consumer_id", "")),
            str(edge.get("output_ref", "")),
            int(edge.get("producer_output_index", 0)),
            int(edge.get("consumer_input_index", 0)),
        )

    def set_graph(
        self,
        *,
        cards: dict[str, "StepCard"],
        edges: list[dict[str, Any]],
        unused_outputs: list[dict[str, Any]],
        excel_sink_ids: set[str],
    ) -> None:
        self._cards = dict(cards)
        self._edges = list(edges)
        self._unused_outputs = list(unused_outputs)
        self._has_excel_sink = bool(excel_sink_ids)
        self._live_edge_keys = self._edges_reaching_sinks(excel_sink_ids)
        self._rebuild_active_edges()
        lanes, lane_count = self._calculate_lane_assignment()
        self._apply_lane_capacity(lanes, lane_count)
        # QWidget.update() already queues the paint event on Qt's side.
        # A Python singleShot callback could outlive a deleted rail widget.
        self.update()

    def set_selected_step(self, step_id: str) -> None:
        self._selected_step_id = str(step_id or "")
        self._rebuild_active_edges()
        self.update()

    def set_highlight_mode(self, mode: str) -> None:
        normalized = "outgoing" if str(mode or "").lower() == "outgoing" else "incoming"
        if normalized == self._highlight_mode:
            return
        self._highlight_mode = normalized
        self._rebuild_active_edges()
        # Highlight mode only changes pen widths.  Route geometry stays stable.
        self.update()

    def highlight_mode(self) -> str:
        return self._highlight_mode

    def set_inactive_edges_dotted(self, enabled: bool) -> None:
        dotted = bool(enabled)
        if dotted == self._inactive_edges_dotted:
            return
        self._inactive_edges_dotted = dotted
        # Styling only: routes, endpoint allocation, and lanes stay untouched.
        self.update()

    def inactive_edges_dotted(self) -> bool:
        return self._inactive_edges_dotted

    def _edges_reaching_sinks(self, sink_ids: set[str]) -> set[tuple[str, str, str, int, int]]:
        if not sink_ids:
            return set()
        incoming: dict[str, list[dict[str, Any]]] = {}
        for edge in self._edges:
            incoming.setdefault(str(edge.get("consumer_id", "")), []).append(edge)
        live_edges: set[tuple[str, str, str, int, int]] = set()
        pending = list(sink_ids)
        seen = set(sink_ids)
        while pending:
            consumer_id = pending.pop()
            for edge in incoming.get(consumer_id, []):
                live_edges.add(self._edge_key(edge))
                producer_id = str(edge.get("producer_id", ""))
                if producer_id and producer_id not in seen:
                    seen.add(producer_id)
                    pending.append(producer_id)
        return live_edges

    def _rebuild_active_edges(self) -> None:
        # Selection highlighting is deliberately local.  The fixed mode switch
        # above the task list decides whether the selected task emphasizes only
        # arrows that terminate at it or only arrows that start at it.  Neither
        # mode traverses ancestors/descendants.
        helper = (
            direct_outgoing_edge_keys
            if self._highlight_mode == "outgoing"
            else direct_incoming_edge_keys
        )
        self._active_edge_keys = helper(self._edges, self._selected_step_id)

    def _base_edge_y(self, edge: dict[str, Any]) -> tuple[float, float] | None:
        producer = self._cards.get(str(edge.get("producer_id", "")))
        consumer = self._cards.get(str(edge.get("consumer_id", "")))
        if producer is None or consumer is None:
            return None
        source_y = producer.output_anchor_y(int(edge.get("producer_output_index", 0)), self)
        target_y = consumer.input_anchor_y(int(edge.get("consumer_input_index", 0)), self)
        return float(source_y), float(target_y)

    def _edge_positions(self) -> dict[tuple[str, str, str, int, int], tuple[float, float]]:
        """Build crossing-minimised endpoints from the whole current graph.

        Endpoint order is derived from the *assigned route lanes*, never from
        edge creation order or semantic output/input row order.  For every
        producer card the outer routes leave from the upper available points
        and inner/local routes from lower points.  For every consumer card the
        order is mirrored: inner routes enter at the top and outer routes at
        the bottom.  Rebuilding both sides from the complete graph makes
        ``1->2 + 1->5`` identical to ``1->5 + 1->2`` and prevents avoidable
        crossings when the same task owns several result rows.
        """
        base: dict[tuple[str, str, str, int, int], tuple[float, float]] = {}
        source_base: list[tuple[tuple[str, str, str, int, int], str, float]] = []
        target_base: list[tuple[tuple[str, str, str, int, int], str, float]] = []

        for edge in self._edges:
            pair = self._base_edge_y(edge)
            if pair is None:
                continue
            source_y, target_y = pair
            key = self._edge_key(edge)
            producer_id = str(edge.get("producer_id", ""))
            consumer_id = str(edge.get("consumer_id", ""))
            if producer_id not in self._cards or consumer_id not in self._cards:
                continue
            base[key] = pair
            # Group by the whole card, not by the individual semantic row.
            # The row centres are still used as physical slots, but every time
            # the graph changes the routes are globally reassigned to those
            # slots according to lane nesting.
            source_base.append((key, producer_id, source_y))
            target_base.append((key, consumer_id, target_y))

        lanes = self._lane_indices_cache
        if any(key not in lanes for key in base):
            # Normal UI use has a populated cache from set_graph().  Keeping a
            # deterministic fallback makes direct/unit integration use safe as
            # well and, crucially, independent of input list insertion order.
            lanes, _lane_count = self._calculate_lane_assignment()

        source_items = [
            (key, producer_id, source_y, int(lanes.get(key, 0)))
            for key, producer_id, source_y in source_base
        ]
        target_items = [
            (key, consumer_id, target_y, int(lanes.get(key, 0)))
            for key, consumer_id, target_y in target_base
        ]
        source_positions = assign_source_endpoint_positions_by_lane(
            source_items, max_offset=6.0
        )
        target_positions = assign_target_endpoint_positions_by_lane(
            target_items, max_offset=6.0
        )
        return {
            key: (
                source_positions.get(key, source_y),
                target_positions.get(key, target_y),
            )
            for key, (source_y, target_y) in base.items()
        }

    def _edge_y(self, edge: dict[str, Any]) -> tuple[float, float] | None:
        return self._edge_positions().get(self._edge_key(edge))

    def _unused_y(self, item: dict[str, Any]) -> int | None:
        producer = self._cards.get(str(item.get("producer_id", "")))
        if producer is None:
            return None
        return producer.output_anchor_y(int(item.get("producer_output_index", 0)), self)

    @staticmethod
    def _level_color(level: int, *, muted: bool = False) -> QColor:
        index = max(1, int(level or 1)) - 1
        color = QColor(DEPENDENCY_LEVEL_COLORS[index % len(DEPENDENCY_LEVEL_COLORS)])
        if muted:
            return color.lighter(145)
        return color

    def _calculate_lane_assignment(
        self,
    ) -> tuple[dict[tuple[str, str, str, int, int], int], int]:
        # Route by logical task order, not current pixel geometry. Description
        # height, text wrapping, DPI, and splitter resizing may move cards, but
        # they must not make an existing connection jump to another lane.
        order = {step_id: index for index, step_id in enumerate(self._cards)}
        intervals: list[tuple[tuple[str, str, str, int, int], int, int]] = []
        for edge in self._edges:
            producer_id = str(edge.get("producer_id", ""))
            consumer_id = str(edge.get("consumer_id", ""))
            if producer_id not in order or consumer_id not in order:
                continue
            # Reserve two logical positions per card: inputs before outputs.
            # This lets adjacent links reuse an inner lane while overlapping
            # branches still receive separate tracks.
            source = order[producer_id] * 2 + 1
            target = order[consumer_id] * 2
            intervals.append((self._edge_key(edge), source, target))
        lanes, lane_count = assign_connection_lanes_dynamic(
            intervals,
            min_lane_count=DEPENDENCY_MIN_LANES,
            max_lane_count=DEPENDENCY_MAX_LANES,
            gap=0,
        )
        # Up to ten tracks retain the established 117 px rail and are packed
        # against the task-card side.  When tracks 11..15 are needed, the rail
        # grows outward to the left one lane-step at a time.
        physical_capacity = max(DEPENDENCY_BASE_LANES, lane_count)
        physical_offset = physical_capacity - lane_count
        return ({key: lane + physical_offset for key, lane in lanes.items()}, lane_count)

    def _apply_lane_capacity(
        self,
        lanes: dict[tuple[str, str, str, int, int], int],
        lane_count: int,
    ) -> None:
        count = max(DEPENDENCY_MIN_LANES, min(DEPENDENCY_MAX_LANES, int(lane_count or 0)))
        width = dependency_rail_width_for_lanes(count)
        changed = count != self._lane_count or width != self.width()
        self._lane_count = count
        self._lane_indices_cache = dict(lanes)
        if self.width() != width:
            self.setFixedWidth(width)
            self.updateGeometry()
        if changed:
            self.capacity_changed.emit(count, width)

    def lane_count(self) -> int:
        return self._lane_count

    def _lane_indices(self) -> dict[tuple[str, str, str, int, int], int]:
        return dict(self._lane_indices_cache)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().paintEvent(event)
        if not self._cards:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        anchor_x = float(self.width() - 5)
        lane_left = DEPENDENCY_LANE_LEFT
        lane_step = DEPENDENCY_LANE_STEP
        lanes = self._lane_indices()
        edge_positions = self._edge_positions()

        boundary_pen = QPen(QColor(225, 229, 234), 1.0)
        painter.setPen(boundary_pen)
        painter.drawLine(QPointF(anchor_x, 0.0), QPointF(anchor_x, float(self.height())))

        for edge in self._edges:
            key = self._edge_key(edge)
            y_pair = edge_positions.get(key)
            if y_pair is None:
                continue
            source_y, target_y = y_pair
            lane = lanes.get(key, 0)
            lane_x = lane_left + lane * lane_step
            active = key in self._active_edge_keys
            live = (not self._has_excel_sink) or key in self._live_edge_keys

            level = int(edge.get("level", 1) or 1)
            color = self._level_color(level, muted=not live)
            # Selection alone controls route thickness.  Live/dead branch
            # status is expressed only through color so two unselected routes
            # never look like they have different stroke widths.
            width = 3.0 if active else 1.0

            pen = QPen(color, width)
            if self._inactive_edges_dotted and not active:
                pen.setStyle(Qt.PenStyle.DotLine)
            else:
                pen.setStyle(Qt.PenStyle.SolidLine)
            # Dependency routes are orthogonal.  Square caps, mitered corners,
            # integer widths, and integer lane coordinates keep every elbow
            # fully connected instead of letting antialiasing soften/miss a
            # corner pixel.  Endpoint markers are drawn separately with AA.
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            pen.setMiterLimit(2.0)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)

            route_source_y = float(round(source_y))
            route_target_y = float(round(target_y))
            path = QPainterPath(QPointF(anchor_x, route_source_y))
            path.lineTo(QPointF(lane_x, route_source_y))
            path.lineTo(QPointF(lane_x, route_target_y))
            path.lineTo(QPointF(anchor_x - 6.0, route_target_y))
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.drawPath(path)
            painter.restore()

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(anchor_x, route_source_y), 2.7, 2.7)
            arrow = QPolygonF(
                [
                    QPointF(anchor_x - 6.0, route_target_y - 4.0),
                    QPointF(anchor_x, route_target_y),
                    QPointF(anchor_x - 6.0, route_target_y + 4.0),
                ]
            )
            painter.drawPolygon(arrow)

        for item in self._unused_outputs:
            y = self._unused_y(item)
            if y is None:
                continue
            producer_id = str(item.get("producer_id", ""))
            color = QColor(166, 173, 181)
            pen = QPen(color, 1.0, Qt.PenStyle.DashLine)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(pen)
            painter.drawLine(QPointF(anchor_x, float(y)), QPointF(anchor_x - 24.0, float(y)))
            painter.restore()
            painter.setPen(QPen(color, 1.0))
            x = anchor_x - 29.0
            painter.drawLine(QPointF(x - 3.0, float(y) - 3.0), QPointF(x + 3.0, float(y) + 3.0))
            painter.drawLine(QPointF(x - 3.0, float(y) + 3.0), QPointF(x + 3.0, float(y) - 3.0))

        painter.end()


class StepCard(QFrame):
    geometry_changed = Signal()
    selected = Signal(str)
    edit_requested = Signal(str)
    insert_after_requested = Signal(str)
    preview_requested = Signal(str)
    duplicate_requested = Signal(str)
    delete_requested = Signal(str)
    move_requested = Signal(str, int)
    move_to_position_requested = Signal(str)

    def __init__(
        self,
        *,
        step_id: str,
        position: int,
        category: str,
        name: str,
        input_values: list[str],
        output_values: list[str],
        output_rows: list[int | None],
        editable: bool,
        can_move_up: bool,
        can_move_down: bool,
        can_reposition: bool = False,
        description: str = "",
        description_important: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.step_id = step_id
        self._selected = False
        self._unused_result_highlighted = False
        self._editable = bool(editable)
        self._description = limit_description(description)
        self._description_important = description_is_important(description_important)
        self.description_block: QFrame | None = None
        self.description_scroll: QScrollArea | None = None
        self.description_label: QLabel | None = None
        self.description_warning_icon: QLabel | None = None
        self._description_height_update_pending = False
        self._input_row_widgets: list[QWidget] = []
        self._output_row_widgets: list[QWidget] = []
        self.setObjectName("stepCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Plain)
        self.setLineWidth(1)
        self.setMinimumHeight(100)
        self.setMinimumWidth(STEP_CARD_MIN_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        visual_category = normalize_group_name(category)
        category_color = group_color(visual_category)

        # One shared frame encloses both the task and its optional documentation.
        # A zero-gap vertical layout makes the description a joined lower block,
        # not another task and not a floating panel below the card.
        self._card_layout = QVBoxLayout(self)
        self._card_layout.setContentsMargins(0, 0, 0, 0)
        self._card_layout.setSpacing(0)
        self.body = QWidget(self)
        self.body.setObjectName("stepCardBody")
        self.body.installEventFilter(self)
        self._card_layout.addWidget(self.body)

        card_layout = QHBoxLayout(self.body)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        accent = QFrame(self.body)
        accent.setObjectName("groupAccent")
        accent.setFixedWidth(6)
        accent.setStyleSheet(f"QFrame#groupAccent {{ background-color: {category_color.name()}; border: none; }}")
        card_layout.addWidget(accent)

        icon_column = QWidget(self.body)
        icon_layout = QVBoxLayout(icon_column)
        icon_layout.setContentsMargins(12, 8, 8, 8)
        icon_layout.setSpacing(0)
        icon_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        icon_label = QLabel(icon_column)
        icon_label.setPixmap(group_icon(visual_category, 28).pixmap(28, 28))
        icon_label.setFixedSize(30, 30)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_layout.addWidget(icon_label)
        card_layout.addWidget(icon_column)

        content = QWidget(self.body)
        outer = QVBoxLayout(content)
        outer.setContentsMargins(4, 8, 14, 8)
        outer.setSpacing(3)
        card_layout.addWidget(content, 1)

        top = QHBoxLayout()
        top.setSpacing(4)
        number = QLabel(f"Schritt {position}")
        number_font = number.font()
        number_font.setBold(True)
        number.setFont(number_font)
        top.addWidget(number)

        top.addStretch(1)

        up_button = QToolButton(self)
        up_button.setObjectName("stepMoveUpButton")
        down_button = QToolButton(self)
        down_button.setObjectName("stepMoveDownButton")
        position_button = QToolButton(self)
        position_button.setObjectName("stepMoveToPositionButton")
        position_button.setAccessibleName("Position ändern")
        configure_action_tool_button(up_button, "up")
        configure_action_tool_button(down_button, "down")
        configure_action_tool_button(position_button, "position")
        up_button.setEnabled(self._editable and can_move_up)
        down_button.setEnabled(self._editable and can_move_down)
        position_button.setEnabled(self._editable and can_reposition)
        up_button.clicked.connect(lambda: self.move_requested.emit(self.step_id, -1))
        down_button.clicked.connect(lambda: self.move_requested.emit(self.step_id, 1))
        position_button.clicked.connect(lambda: self.move_to_position_requested.emit(self.step_id))
        top.addWidget(up_button)
        top.addWidget(down_button)
        top.addWidget(position_button)
        outer.addLayout(top)

        title = QLabel(str(name or "").strip() or "-")
        title.setObjectName("stepTitle")
        title_font = title.font()
        title_font.setBold(True)
        title.setFont(title_font)
        title.setWordWrap(True)
        outer.addWidget(title)

        def add_flow_row(kind: str, value_text: str, *, rich_text: bool = False) -> QWidget:
            row_widget = QWidget(self)
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(5)
            row.setAlignment(Qt.AlignmentFlag.AlignTop)

            display_text = value_text or "-"
            if not rich_text:
                display_text = _flow_text_with_path_breaks(display_text)
            value = QLabel(display_text, row_widget)
            if rich_text:
                value.setTextFormat(Qt.TextFormat.RichText)
            value.setWordWrap(True)
            value.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)

            line_height = max(16, value.fontMetrics().height())
            icon_size = min(20, line_height)
            icon = QLabel(row_widget)
            icon.setPixmap(flow_icon(kind, icon_size).pixmap(icon_size, icon_size))
            icon.setFixedSize(icon_size, line_height)
            icon.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(value, 1, Qt.AlignmentFlag.AlignTop)

            row_widget.setMinimumHeight(line_height)
            row_widget._flow_value_label = value
            outer.addWidget(row_widget)
            return row_widget

        for value_text in (input_values or ["-"]):
            self._input_row_widgets.append(add_flow_row("input", str(value_text or "-")))

        normalized_outputs = [str(value or "-") for value in (output_values or ["-"])]
        normalized_output_rows = list(output_rows or [])
        for output_index, value_text in enumerate(normalized_outputs):
            rows = normalized_output_rows[output_index] if output_index < len(normalized_output_rows) else None
            if rows is not None:
                row_text = f"{int(rows):,}".replace(",", ".")
                rich_value = f"{escape(_flow_text_with_path_breaks(value_text))} (<b>{row_text} Zeilen</b>)"
                self._output_row_widgets.append(add_flow_row("output", rich_value, rich_text=True))
            else:
                self._output_row_widgets.append(add_flow_row("output", value_text))

        actions = QHBoxLayout()
        self._actions_layout = actions
        actions.setSpacing(2)
        insert_button = QToolButton(self)
        insert_button.setObjectName("stepInsertAfterButton")
        insert_button.setAccessibleName("Neue Aufgabe danach einfügen")
        configure_action_tool_button(insert_button, "add")
        insert_button.setEnabled(self._editable)
        insert_button.clicked.connect(lambda: self.insert_after_requested.emit(self.step_id))
        actions.addStretch(1)
        preview_button = QToolButton(self)
        edit_button = QToolButton(self)
        duplicate_button = QToolButton(self)
        delete_button = QToolButton(self)
        configure_action_tool_button(preview_button, "preview")
        configure_action_tool_button(edit_button, "edit")
        configure_action_tool_button(duplicate_button, "copy")
        configure_action_tool_button(delete_button, "delete")
        edit_button.setEnabled(self._editable)
        duplicate_button.setEnabled(self._editable)
        delete_button.setEnabled(self._editable)
        preview_button.clicked.connect(lambda: self.preview_requested.emit(self.step_id))
        edit_button.clicked.connect(lambda: self.edit_requested.emit(self.step_id))
        duplicate_button.clicked.connect(lambda: self.duplicate_requested.emit(self.step_id))
        delete_button.clicked.connect(lambda: self.delete_requested.emit(self.step_id))
        actions.addWidget(preview_button)
        actions.addWidget(edit_button)
        actions.addWidget(duplicate_button)
        actions.addWidget(insert_button)
        actions.addWidget(delete_button)
        outer.addLayout(actions)

        if self._description.strip():
            self._add_description_block()

        # A transparent overlay sits above the card's child widgets, unlike
        # painting an outline on the parent (which its children could cover).
        # It never captures mouse events or participates in the card layout.
        self._unused_outline = QFrame(self)
        self._unused_outline.setObjectName("unusedResultOutline")
        self._unused_outline.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._unused_outline.setStyleSheet(
            "QFrame#unusedResultOutline { background: transparent; "
            "border: 2px solid #AD8338; border-radius: 0px; }"
        )
        self._unused_outline.setGeometry(self.rect())
        self._unused_outline.hide()

    def _add_description_block(self) -> None:
        block = QFrame(self)
        block.setObjectName("stepDescriptionBlock")
        block.setAccessibleName(TASK_DESCRIPTION_LABEL)
        block.setStyleSheet(
            "QFrame#stepDescriptionBlock {"
            " background-color: #FFFFFF;"
            " border: none; border-top: 1px solid palette(midlight);"
            "}"
        )
        # Short documentation follows its wrapped text height. Longer text is
        # capped to the task-body height and becomes internally scrollable.
        block.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        block.setMinimumWidth(0)
        block_layout = QVBoxLayout(block)
        block_layout.setContentsMargins(14, 8, 14, 10)
        block_layout.setSpacing(0)

        scroll = QScrollArea(block)
        scroll.setObjectName("stepDescriptionScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        scroll.setMinimumWidth(0)
        scroll.setStyleSheet(
            "QScrollArea#stepDescriptionScroll { background-color: #FFFFFF; border: none; }"
            "QScrollArea#stepDescriptionScroll > QWidget > QWidget { background-color: #FFFFFF; }"
        )

        text = QLabel(scroll)
        text.setObjectName("stepDescriptionText")
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setText(self._description)
        text.setAccessibleName(
            f"{TASK_DESCRIPTION_LABEL} - {TASK_DESCRIPTION_IMPORTANT}" if self._description_important
            else TASK_DESCRIPTION_LABEL
        )
        description_font = text.font()
        description_font.setBold(self._description_important)
        text.setFont(description_font)
        color = "#B42318" if self._description_important else "#666666"
        text.setStyleSheet(f"QLabel#stepDescriptionText {{ color: {color}; background-color: #FFFFFF; }}")
        text.setWordWrap(True)
        text.setMargin(0)
        text.setIndent(0)
        text.setContentsMargins(0, 0, 0, 0)
        text.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        text.setCursor(Qt.CursorShape.IBeamCursor)
        # Do not let a long description widen the task column. Height is managed
        # exclusively by _update_description_height() using a fresh QTextLayout.
        # Keeping Qt's own height-for-width path enabled here would create a second
        # competing height calculation during intermediate layout passes.
        policy = text.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        policy.setVerticalPolicy(QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(False)
        text.setSizePolicy(policy)
        text.setMinimumWidth(0)
        text.installEventFilter(self)
        scroll.setWidget(text)
        # The viewport receives its final width independently from the outer card.
        # Recalculate when that width changes; otherwise an early narrow layout can
        # leave a short one-line comment stuck at a much larger fixed height.
        scroll.viewport().installEventFilter(self)
        if self._description_important:
            warning_row = QWidget(block)
            warning_row.setObjectName("stepDescriptionWarningRow")
            warning_row.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            warning_row.setMinimumWidth(0)
            warning_row.setStyleSheet("QWidget#stepDescriptionWarningRow { background: transparent; }")
            warning_layout = QHBoxLayout(warning_row)
            warning_layout.setContentsMargins(0, 0, 0, 0)
            warning_layout.setSpacing(8)
            warning_icon = QLabel(warning_row)
            warning_icon.setObjectName("stepDescriptionWarningIcon")
            warning_icon.setAccessibleName(TASK_DESCRIPTION_IMPORTANT)
            warning_icon.setPixmap(action_icon("warning", 20, color=color).pixmap(QSize(20, 20)))
            warning_icon.setFixedSize(20, 20)
            warning_icon.setStyleSheet("QLabel#stepDescriptionWarningIcon { background: transparent; }")
            warning_icon.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            warning_layout.addWidget(warning_icon, 0, Qt.AlignmentFlag.AlignTop)
            warning_layout.addWidget(scroll, 1, Qt.AlignmentFlag.AlignTop)
            block_layout.addWidget(warning_row)
            self.description_warning_icon = warning_icon
        else:
            block_layout.addWidget(scroll)

        self.description_block = block
        self.description_scroll = scroll
        self.description_label = text
        self._card_layout.addWidget(block)
        self._queue_description_height_update()

    def _queue_description_height_update(self) -> None:
        if not _qt_object_is_valid(self) or self._description_height_update_pending:
            return
        self._description_height_update_pending = True
        QTimer.singleShot(0, self._run_queued_description_height_update)

    def _run_queued_description_height_update(self) -> None:
        self._description_height_update_pending = False
        self._update_description_height()

    @staticmethod
    def _wrapped_description_height(text: QLabel, width: int) -> tuple[int, int]:
        """Measure visual lines without using QLabel's mutable size constraints.

        QLabel.heightForWidth() is unsuitable here after setFixedHeight(): a fixed
        height also becomes the label's minimum height, so a measurement made on a
        temporarily narrow viewport can prevent later measurements from shrinking.
        QTextLayout depends only on text, font and the current usable width.
        """
        usable_width = max(1, int(width))
        layout = QTextLayout(text.text(), text.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WordWrap)
        option.setAlignment(Qt.AlignmentFlag.AlignLeft)
        layout.setTextOption(option)
        layout.beginLayout()
        total_height = 0.0
        line_count = 0
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(float(usable_width))
            line.setPosition(QPointF(0.0, total_height))
            total_height += line.height()
            line_count += 1
        layout.endLayout()
        font_height = max(1, text.fontMetrics().height())
        return max(font_height, int(ceil(total_height))), max(1, line_count)

    def _update_description_height(self) -> None:
        # QTimer callbacks may still be queued while a scenario refresh deletes
        # this card and its child widgets.  A Python wrapper can outlive the
        # underlying C++ object, so ``is not None`` is not sufficient here.
        if not _qt_object_is_valid(self):
            return
        block = self.description_block
        scroll = self.description_scroll
        text = self.description_label
        body = self.body
        if block is None or scroll is None or text is None:
            return
        if not all(_qt_object_is_valid(obj) for obj in (block, scroll, text, body)):
            return
        layout = block.layout()
        if layout is None or not _qt_object_is_valid(layout):
            return
        margins = layout.contentsMargins()
        # The comment is supplementary information. It may grow for a few
        # lines, but it must never become taller than the actual task body.
        # Longer comments stay fully available through their own scrollbar.
        # Activate the current geometry before measuring it.  During a width
        # change Qt can keep the old sizeHint for one layout pass even though
        # the visible task body has already received its new height.  The
        # comment cap must follow the *rendered* body, never the larger/stale
        # preferred height.
        self._card_layout.activate()
        if self.body.layout() is not None:
            self.body.layout().activate()
        layout.activate()

        current_body_height = int(self.body.height())
        if self.isVisible() and current_body_height > 0:
            body_height = current_body_height
        else:
            # Before the first real layout there is no trustworthy rendered
            # geometry yet, so size hints are only a startup fallback.
            body_height = max(
                1,
                current_body_height,
                self.body.sizeHint().height(),
                self.body.minimumSizeHint().height(),
            )
        max_viewport_height = max(
            1,
            body_height - margins.top() - margins.bottom(),
        )

        viewport_width = int(scroll.viewport().width())
        fallback_width = int(block.width()) - margins.left() - margins.right()
        # Prefer the real viewport width.  Taking max() with stale layout
        # widths after narrowing the task column can measure wrapping against
        # the previous, wider geometry.
        available_width = max(1, viewport_width if viewport_width > 1 else fallback_width)
        # Measure only from the actual text/font/current width. Never feed the
        # label's previously fixed height back into its own height calculation.
        # If a vertical scrollbar appears, the viewport emits Resize and this
        # method runs again with the reduced *real* text width.
        required_text_height, _line_count = self._wrapped_description_height(text, available_width)

        if text.height() != required_text_height:
            text.setFixedHeight(required_text_height)

        visible_text_height = min(required_text_height, max_viewport_height)
        if scroll.height() != visible_text_height:
            scroll.setFixedHeight(visible_text_height)

        content_height = visible_text_height
        warning_icon = self.description_warning_icon
        if warning_icon is not None and _qt_object_is_valid(warning_icon):
            content_height = max(content_height, warning_icon.height())
        desired_height = min(
            body_height,
            max(1, margins.top() + content_height + margins.bottom()),
        )
        if block.height() != desired_height:
            block.setFixedHeight(desired_height)
            self.updateGeometry()
            self.geometry_changed.emit()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        # The body can receive its final resized geometry one layout pass after
        # the outer card.  Re-apply the description cap when that happens so a
        # narrow/wide transition cannot leave the comment using stale limits.
        scroll = self.description_scroll
        description_viewport = (
            scroll.viewport()
            if scroll is not None and _qt_object_is_valid(scroll)
            else None
        )
        block = self.description_block
        if (
            event.type() == QEvent.Type.Resize
            and block is not None
            and _qt_object_is_valid(block)
            and (watched is self.body or watched is description_viewport)
        ):
            self._queue_description_height_update()

        # Text selection consumes clicks; still select the owning task, without
        # swallowing the event or opening an additional window.
        if (
            watched is self.description_label
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self.selected.emit(self.step_id)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if hasattr(self, "_unused_outline") and _qt_object_is_valid(self._unused_outline):
            self._unused_outline.setGeometry(self.rect())
        block = self.description_block
        if block is not None and _qt_object_is_valid(block):
            self._queue_description_height_update()
        self.geometry_changed.emit()

    def moveEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().moveEvent(event)
        self.geometry_changed.emit()

    @staticmethod
    def _row_anchor_y(rows: list[QWidget], index: int, target: QWidget) -> int:
        if not rows:
            point = QPoint(0, max(0, target.height() // 2))
            return point.y()
        safe_index = max(0, min(int(index), len(rows) - 1))
        row = rows[safe_index]
        global_point = row.mapToGlobal(QPoint(0, max(0, row.height() // 2)))
        point = target.mapFromGlobal(global_point)
        return int(point.y())

    def input_anchor_y(self, index: int, target: QWidget) -> int:
        return self._row_anchor_y(self._input_row_widgets, index, target)

    def output_anchor_y(self, index: int, target: QWidget) -> int:
        # Connections always belong to their actual result rows. A description
        # is documentation only and must not move a connection to another lane
        # when it is added, edited, saved, resized, or removed.
        return self._row_anchor_y(self._output_row_widgets, index, target)

    def set_unused_output_indices(self, indices: set[int]) -> None:
        for index, row_widget in enumerate(self._output_row_widgets):
            label = getattr(row_widget, "_flow_value_label", None)
            unused = index in indices
            if label is not None:
                label.setStyleSheet("QLabel { color: palette(mid); font-style: italic; }" if unused else "")

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.setLineWidth(2 if selected else 1)
        self.setFrameShadow(QFrame.Shadow.Sunken if selected else QFrame.Shadow.Plain)

    def set_unused_result_highlighted(self, highlighted: bool) -> None:
        """Tint unused result cards, including comments, without changing layout."""
        highlighted = bool(highlighted)
        if highlighted == self._unused_result_highlighted:
            return
        self._unused_result_highlighted = highlighted

        # Tint the actual card body, not just the transparent border overlay.
        # An object-name selector leaves the category accent and action buttons
        # untouched. Clearing the stylesheet restores the normal Qt palette.
        self.body.setStyleSheet(
            f"QWidget#stepCardBody {{ background-color: {UNUSED_CARD_BACKGROUND}; }}"
            if highlighted else ""
        )

        # Comments have their own opaque scroll viewport and text background.
        # All layers must use the same tint, otherwise a large white comment
        # would conceal the indication on tasks with long descriptions.
        block = self.description_block
        scroll = self.description_scroll
        label = self.description_label
        if block is not None and scroll is not None and label is not None:
            background = UNUSED_CARD_BACKGROUND if highlighted else "#FFFFFF"
            block.setStyleSheet(
                "QFrame#stepDescriptionBlock {"
                f" background-color: {background};"
                " border: none; border-top: 1px solid palette(midlight);"
                "}"
            )
            scroll.setStyleSheet(
                f"QScrollArea#stepDescriptionScroll {{ background-color: {background}; border: none; }}"
                f"QScrollArea#stepDescriptionScroll > QWidget > QWidget {{ background-color: {background}; }}"
            )
            text_color = "#B42318" if self._description_important else "#666666"
            label.setStyleSheet(
                f"QLabel#stepDescriptionText {{ color: {text_color}; background-color: {background}; }}"
            )

        self._unused_outline.setVisible(highlighted)
        if highlighted:
            self._unused_outline.raise_()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.selected.emit(self.step_id)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        event.accept()


LINE_MODE_BAR_HEIGHT = 32
LINE_MODE_BAR_WIDTH = STEP_CARD_MIN_WIDTH
LINE_MODE_MIN_HORIZONTAL_PADDING = 2
LINE_MODE_PREFERRED_HORIZONTAL_PADDING = 12
LINE_MODE_MIN_FONT_POINT_SIZE = 8.0
LINE_MODE_TEXT_SAFETY = 2


class StepChainWidget(QScrollArea):
    selection_changed = Signal(str)
    minimum_width_changed = Signal(int)
    edit_requested = Signal(str)
    insert_after_requested = Signal(str)
    preview_requested = Signal(str)
    duplicate_requested = Signal(str)
    delete_requested = Signal(str)
    move_requested = Signal(str, int)
    move_to_position_requested = Signal(str)
    add_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(STEP_CHAIN_MIN_WIDTH)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._selected_step_id = ""
        self._cards: dict[str, StepCard] = {}
        self._pending_scroll_snapshot: tuple[str, int, int | None] | None = None
        self._pending_reveal_step_id = ""
        self._scroll_restore_attempts = 0
        self._line_highlight_mode = "incoming"
        self._inactive_lines_dotted = False
        self._unused_highlight_enabled = False
        self._unused_result_step_ids: set[str] = set()

        self.container = QWidget()
        # The scroll area's content widget must never derive a horizontal
        # minimum from transient child size hints (for example a long wrapped
        # comment or the mode bar).  QScrollArea uses qSmartMinSize() for its
        # child; QSizePolicy.Ignored makes that horizontal minimum zero so the
        # resizable content follows the viewport width instead of keeping a
        # stale, wider geometry after a narrow/wide resize cycle.
        self.container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.container.setMinimumWidth(0)
        self._root_layout = QHBoxLayout(self.container)
        # Equal top/bottom margins also frame the mode switch and the + action
        # symmetrically inside the scrolling task area.
        self._root_layout.setContentsMargins(STEP_CHAIN_MARGIN_LEFT, 18, STEP_CHAIN_MARGIN_RIGHT, 18)
        self._root_layout.setSpacing(STEP_CHAIN_RAIL_CARD_SPACING)

        self._dependency_rail = DependencyRail(self.container)
        self._dependency_rail.capacity_changed.connect(self._apply_dependency_capacity)
        self._root_layout.addWidget(self._dependency_rail)

        self._step_column = QWidget(self.container)
        self.layout = QVBoxLayout(self._step_column)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(10)
        self.layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._root_layout.addWidget(self._step_column, 1)

        # This is a normal item of the scrolling task column (not a sticky
        # overlay).  The same QVBoxLayout spacing is used below it and above the
        # + action, so the controls breathe consistently with the task list.
        self._line_mode_bar = QFrame(self._step_column)
        self._line_mode_bar.setObjectName("lineModeBar")
        self._line_mode_bar.setFixedHeight(LINE_MODE_BAR_HEIGHT)
        self._line_mode_bar.setFixedWidth(LINE_MODE_BAR_WIDTH)
        self._line_mode_bar.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._line_mode_horizontal_padding = LINE_MODE_PREFERRED_HORIZONTAL_PADDING
        self._set_line_mode_style(self._line_mode_horizontal_padding)
        mode_layout = QHBoxLayout(self._line_mode_bar)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.setSpacing(0)

        self._incoming_lines_button = QToolButton(self._line_mode_bar)
        self._incoming_lines_button.setObjectName("lineModeIncoming")
        self._incoming_lines_button.setText("Eingehend")
        self._incoming_lines_button.setCheckable(True)
        self._incoming_lines_button.setChecked(True)
        self._incoming_lines_button.setAutoRaise(False)
        mode_layout.addWidget(self._incoming_lines_button)

        self._outgoing_lines_button = QToolButton(self._line_mode_bar)
        self._outgoing_lines_button.setObjectName("lineModeOutgoing")
        self._outgoing_lines_button.setText("Ausgehend")
        self._outgoing_lines_button.setCheckable(True)
        self._outgoing_lines_button.setAutoRaise(False)
        mode_layout.addWidget(self._outgoing_lines_button)

        self._dotted_lines_button = QToolButton(self._line_mode_bar)
        self._dotted_lines_button.setObjectName("lineModeDotted")
        self._dotted_lines_button.setText("Nebenlinien")
        self._dotted_lines_button.setCheckable(True)
        self._dotted_lines_button.setChecked(False)
        self._dotted_lines_button.setAutoRaise(False)
        mode_layout.addWidget(self._dotted_lines_button)

        self._unused_lines_button = QToolButton(self._line_mode_bar)
        self._unused_lines_button.setObjectName("lineModeUnused")
        self._unused_lines_button.setText("Ungenutzt")
        self._unused_lines_button.setCheckable(True)
        self._unused_lines_button.setChecked(False)
        self._unused_lines_button.setAutoRaise(False)
        mode_layout.addWidget(self._unused_lines_button)

        # All four equally wide segments fit the established 535 px minimum
        # task-card width.  Resizing the task column does not stretch them.
        self._line_mode_base_fonts = {
            self._incoming_lines_button: QFont(self._incoming_lines_button.font()),
            self._outgoing_lines_button: QFont(self._outgoing_lines_button.font()),
            self._dotted_lines_button: QFont(self._dotted_lines_button.font()),
            self._unused_lines_button: QFont(self._unused_lines_button.font()),
        }

        # Only direction is exclusive. Both filters are independent toggles
        # and intentionally do not belong to this button group.
        self._line_mode_group = QButtonGroup(self)
        self._line_mode_group.setExclusive(True)
        self._line_mode_group.addButton(self._incoming_lines_button)
        self._line_mode_group.addButton(self._outgoing_lines_button)
        self._incoming_lines_button.clicked.connect(lambda: self._set_line_highlight_mode("incoming"))
        self._outgoing_lines_button.clicked.connect(lambda: self._set_line_highlight_mode("outgoing"))
        self._dotted_lines_button.toggled.connect(self._set_inactive_lines_dotted)
        self._unused_lines_button.toggled.connect(self._set_unused_highlight_enabled)

        self.layout.addWidget(self._line_mode_bar, 0, Qt.AlignmentFlag.AlignHCenter)
        self.setWidget(self.container)
        # A timer with this widget as its QObject parent cannot fire after the
        # constructor has been destroyed. QTimer.singleShot(callback) held a
        # Python wrapper alive beyond deletion of its underlying C++ QWidget,
        # causing RuntimeError from _step_column.width() under regular GC.
        self._line_mode_fit_timer = QTimer(self)
        self._line_mode_fit_timer.setSingleShot(True)
        self._line_mode_fit_timer.timeout.connect(self._fit_line_mode_bar_to_column)
        # The view is rebuilt when a task is edited or reordered. Restore the
        # acted-on card after Qt has recalculated the new scroll range. A
        # QObject-owned timer avoids callbacks into deleted Qt widgets.
        self._scroll_restore_timer = QTimer(self)
        self._scroll_restore_timer.setSingleShot(True)
        self._scroll_restore_timer.timeout.connect(self._finish_scroll_restore)
        # On Windows, a rebuilt QScrollArea can temporarily report the OLD
        # range. A one-shot restoration is then clamped to zero before the
        # layout has provided its final height. Retry once the range changes.
        self.verticalScrollBar().rangeChanged.connect(self._on_scroll_range_changed)
        self.viewport().installEventFilter(self)
        # The task column is the geometry that actually constrains the segmented
        # control.  Watching it directly avoids a one-event lag on Windows where
        # the viewport resizes first and the inner HBox assigns the final column
        # width on the following layout pass.
        self._step_column.installEventFilter(self)
        self._apply_dependency_capacity(self._dependency_rail.lane_count(), self._dependency_rail.width())
        self._queue_line_mode_fit()

    def _queue_line_mode_fit(self) -> None:
        """Coalesce layout changes without keeping deleted Qt objects alive."""
        if _qt_object_is_valid(self) and _qt_object_is_valid(self._line_mode_fit_timer):
            self._line_mode_fit_timer.start(0)

    def _vertical_scrollbar_extent(self) -> int:
        return int(self.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, self))

    def _required_minimum_width_for_lanes(self, lane_count: int) -> int:
        return step_chain_minimum_width_for_lanes(
            lane_count,
            vertical_scrollbar_extent=self._vertical_scrollbar_extent(),
            frame_width=self.frameWidth(),
        )

    def _apply_dependency_capacity(self, lane_count: int, _rail_width: int) -> None:
        required = self._required_minimum_width_for_lanes(lane_count)
        if self.minimumWidth() == required:
            return
        self.setMinimumWidth(required)
        self.updateGeometry()
        self.minimum_width_changed.emit(required)

    def _line_mode_buttons(self) -> tuple[QToolButton, QToolButton, QToolButton, QToolButton]:
        return (
            self._incoming_lines_button,
            self._outgoing_lines_button,
            self._dotted_lines_button,
            self._unused_lines_button,
        )

    @staticmethod
    def _font_text_width(font: QFont, text: str) -> int:
        return int(QFontMetrics(font).horizontalAdvance(text))

    def _set_line_mode_style(self, horizontal_padding: int) -> None:
        padding = max(
            LINE_MODE_MIN_HORIZONTAL_PADDING,
            min(LINE_MODE_PREFERRED_HORIZONTAL_PADDING, int(horizontal_padding)),
        )
        self._line_mode_horizontal_padding = padding
        self._line_mode_bar.setStyleSheet(
            "QFrame#lineModeBar { background: #FFFFFF; border: 1px solid #D5DBE3; border-radius: 0px; }"
            "QToolButton#lineModeIncoming, QToolButton#lineModeOutgoing, QToolButton#lineModeDotted, QToolButton#lineModeUnused {"
            f" background: transparent; border: none; border-radius: 0px; padding: 5px {padding}px; color: #2D3742; }}"
            "QToolButton#lineModeIncoming:hover, QToolButton#lineModeOutgoing:hover, QToolButton#lineModeDotted:hover, QToolButton#lineModeUnused:hover {"
            " background: #F5F8FA; }"
            "QToolButton#lineModeIncoming:checked, QToolButton#lineModeOutgoing:checked, QToolButton#lineModeDotted:checked, QToolButton#lineModeUnused:checked {"
            " background: #EAF4FB; font-weight: 600; }"
            "QToolButton#lineModeOutgoing, QToolButton#lineModeDotted, QToolButton#lineModeUnused { border-left: 1px solid #D5DBE3; }"
        )

    def _line_mode_segment_widths(
        self,
        fonts: dict[QToolButton, QFont],
        horizontal_padding: int | None = None,
    ) -> list[int]:
        # One pixel outer border on each side, four fixed equal-width segments.
        # Fonts and available workspace do not change the control geometry.
        available_inside = LINE_MODE_BAR_WIDTH - 2
        count = len(self._line_mode_buttons())
        base, extra = divmod(available_inside, count)
        return [base + (1 if index < extra else 0) for index in range(count)]

    def _line_mode_required_width(
        self,
        fonts: dict[QToolButton, QFont],
        horizontal_padding: int | None = None,
    ) -> int:
        return LINE_MODE_BAR_WIDTH

    def _fit_line_mode_bar_to_column(self) -> None:
        # Keep the already fixed 535 px layout even if the card column grows.
        # Font resizing, if an accessibility font requires it, must not widen
        # the control.  An owned timer guarantees safe deferred invocations.
        if not _qt_object_is_valid(self):
            return
        if not all(_qt_object_is_valid(obj) for obj in (
            self._step_column,
            self._line_mode_bar,
            *self._line_mode_buttons(),
        )):
            return
        widths = self._line_mode_segment_widths(self._line_mode_base_fonts)
        self._line_mode_bar.setFixedWidth(LINE_MODE_BAR_WIDTH)
        for button, width in zip(self._line_mode_buttons(), widths):
            button.setFixedWidth(width)
            base_font = self._line_mode_base_fonts[button]
            font = QFont(base_font)
            # Text has 12 px of horizontal padding on both sides.  Only
            # unusually large system fonts need a modest size reduction.
            text_space = width - 2 * LINE_MODE_PREFERRED_HORIZONTAL_PADDING - LINE_MODE_TEXT_SAFETY
            while (
                self._font_text_width(font, button.text()) > text_space
                and font.pointSizeF() > LINE_MODE_MIN_FONT_POINT_SIZE + 0.01
            ):
                font.setPointSizeF(max(LINE_MODE_MIN_FONT_POINT_SIZE, font.pointSizeF() - 0.25))
            button.setFont(font)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        if not _qt_object_is_valid(self):
            return False
        if watched in (self.viewport(), self._step_column) and event.type() == QEvent.Type.Resize:
            self._queue_line_mode_fit()
        return super().eventFilter(watched, event)

    def scroll_snapshot(self, anchor_id: str = "") -> tuple[str, int, int | None]:
        """Capture the acted-on card's viewport position, not just the scroll value.

        The absolute scrollbar value cannot preserve position when a task above
        the anchor changes height or a card moves up/down in the list.
        """
        anchor = str(anchor_id or self._selected_step_id)
        value = int(self.verticalScrollBar().value())
        card = self._cards.get(anchor)
        if card is None or not _qt_object_is_valid(card):
            return anchor, value, None
        y = int(card.mapTo(self.viewport(), QPoint(0, 0)).y())
        return anchor, value, y

    def _apply_scroll_snapshot(self) -> bool:
        """Restore a card anchor; return False if Qt has not laid out the list yet."""
        snapshot = self._pending_scroll_snapshot
        if snapshot is None or not _qt_object_is_valid(self):
            return True
        anchor, previous_value, viewport_y = snapshot
        self.layout.activate()
        self._root_layout.activate()
        scrollbar = self.verticalScrollBar()
        card = self._cards.get(anchor)
        if card is None or not _qt_object_is_valid(card) or viewport_y is None:
            scrollbar.setValue(previous_value)
            return True
        current_y = int(card.mapTo(self.viewport(), QPoint(0, 0)).y())
        scrollbar.setValue(int(scrollbar.value() + current_y - viewport_y))
        actual_y = int(card.mapTo(self.viewport(), QPoint(0, 0)).y())
        # If the new range is still zero/stale, setValue() was clamped.
        # Keep the anchor and retry when Qt emits rangeChanged.
        return abs(actual_y - viewport_y) <= 2

    def _reveal_new_step(self) -> bool:
        """New and copied tasks must be shown AFTER the new range is ready."""
        card = self._cards.get(self._pending_reveal_step_id)
        if card is None or not _qt_object_is_valid(card):
            return True
        self.layout.activate()
        self._root_layout.activate()
        y = int(card.mapTo(self.viewport(), QPoint(0, 0)).y())
        if -10 <= y < self.viewport().height():
            return True
        top = int(card.mapTo(self.container, QPoint(0, 0)).y())
        self.verticalScrollBar().setValue(max(0, top - 40))
        y = int(card.mapTo(self.viewport(), QPoint(0, 0)).y())
        return -10 <= y < self.viewport().height()

    def _on_scroll_range_changed(self, _minimum: int, _maximum: int) -> None:
        # Geometry and the scrollbar range settle in separate event turns on
        # Windows/PySide6. Never abandon a scroll anchor before this event.
        if self._pending_scroll_snapshot is not None or self._pending_reveal_step_id:
            self._scroll_restore_attempts = 0
            if _qt_object_is_valid(self._scroll_restore_timer):
                self._scroll_restore_timer.start(0)

    def _finish_scroll_restore(self) -> None:
        if not _qt_object_is_valid(self):
            return
        if self._pending_scroll_snapshot is None and not self._pending_reveal_step_id:
            return
        self._scroll_restore_attempts += 1
        if self._pending_scroll_snapshot is not None:
            restored = self._apply_scroll_snapshot()
        else:
            restored = self._reveal_new_step()
        # Recheck once after the first apparently successful placement: later
        # queued LayoutRequest/Resize events can still move the cards.
        if restored and self._scroll_restore_attempts >= 2:
            self._pending_scroll_snapshot = None
            self._pending_reveal_step_id = ""
        elif self._scroll_restore_attempts < 4:
            self._scroll_restore_timer.start(0)
        # On an old/clamped scroll range, retain the anchor and wait for
        # rangeChanged instead of losing the user's viewport position.

    def restore_scroll_snapshot(self, snapshot: tuple[str, int, int | None]) -> None:
        """Keep the acted-on card at its previous position across relayouts."""
        if not _qt_object_is_valid(self):
            return
        self._pending_reveal_step_id = ""
        self._pending_scroll_snapshot = snapshot
        self._scroll_restore_attempts = 0
        self._apply_scroll_snapshot()
        if _qt_object_is_valid(self._scroll_restore_timer):
            self._scroll_restore_timer.start(0)

    def selected_step_id(self) -> str:
        return self._selected_step_id

    def line_highlight_mode(self) -> str:
        return self._line_highlight_mode

    def _set_line_highlight_mode(self, mode: str) -> None:
        normalized = "outgoing" if str(mode or "").lower() == "outgoing" else "incoming"
        self._line_highlight_mode = normalized
        # Keep button state synchronized even when this method is called from
        # code/tests instead of through a click.
        self._incoming_lines_button.setChecked(normalized == "incoming")
        self._outgoing_lines_button.setChecked(normalized == "outgoing")
        self._dependency_rail.set_highlight_mode(normalized)

    def inactive_lines_dotted(self) -> bool:
        return self._inactive_lines_dotted

    def _set_inactive_lines_dotted(self, enabled: bool) -> None:
        self._inactive_lines_dotted = bool(enabled)
        self._dotted_lines_button.setChecked(self._inactive_lines_dotted)
        self._dependency_rail.set_inactive_edges_dotted(self._inactive_lines_dotted)

    def unused_highlight_enabled(self) -> bool:
        return self._unused_highlight_enabled

    def _set_unused_highlight_enabled(self, enabled: bool) -> None:
        self._unused_highlight_enabled = bool(enabled)
        self._unused_lines_button.setChecked(self._unused_highlight_enabled)
        self._apply_unused_result_highlights()

    def _apply_unused_result_highlights(self) -> None:
        for step_id, card in self._cards.items():
            card.set_unused_result_highlighted(
                self._unused_highlight_enabled and step_id in self._unused_result_step_ids
            )

    def clear(self) -> None:
        # Keep the non-sticky mode bar as the first persistent item; rebuild
        # only cards, spacers, and the + action below it.
        while self.layout.count() > 1:
            item = self.layout.takeAt(1)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._cards.clear()
        self._unused_result_step_ids.clear()
        self._selected_step_id = ""
        self._dependency_rail.clear_graph()

    def _add_centered_widget(self, widget: QWidget, stretch: int = 8) -> None:
        if isinstance(widget, StepCard):
            self.layout.addWidget(widget)
            return

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(widget, stretch)
        row.addStretch(1)
        row_widget = QWidget(self._step_column)
        row_widget.setLayout(row)
        self.layout.addWidget(row_widget)

    def _add_task_actions(self, editable: bool) -> None:
        host = QWidget(self._step_column)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        add_button = QToolButton(host)
        configure_round_add_button(add_button)
        add_button.setEnabled(editable)
        add_button.clicked.connect(lambda: self.add_requested.emit())
        row.addWidget(add_button)

        self._add_centered_widget(host, 0)

    @staticmethod
    def _ordered_input_refs(step_type: str, inputs: dict[str, str]) -> list[str]:
        step_type = str(step_type or "")
        if step_type == "data_join":
            return [value for value in (inputs.get("left", ""), inputs.get("right", "")) if value]
        if step_type in {"multi_source_consolidate", "append_tables", "excel_export"}:
            return [str(value) for value in inputs.values() if str(value).strip()]
        source = str(inputs.get("source", "") or "").strip()
        return [source] if source else []

    @staticmethod
    def _ordered_output_refs(step: dict[str, Any]) -> list[str]:
        if str(step.get("type", "") or "") == "excel_export":
            return excel_passthrough_output_refs(step)
        values: list[str] = []
        main_output = str(step.get("output", "") or "").strip()
        if main_output:
            values.append(main_output)
        settings = step.get("settings", {}) or {}
        values.extend(reference for reference, _columns, _label in document_outputs(step))
        if str(step.get("type", "") or "") in {"file_list", "zip_content", "csv_merge"}:
            omitted = excluded_output(settings)
            if omitted and omitted not in values:
                values.append(omitted)
        if str(step.get("type", "") or "") == "convert_data_type":
            rejected = conversion_error_output(settings)
            if rejected and rejected not in values:
                values.append(rejected)
        if str(step.get("type", "")) == "xml_read":
            rejected = xml_rejected_output(settings)
            if rejected and rejected not in values:
                values.append(rejected)
        for key in ("unmatched_output", "right_unmatched_output"):
            value = str(settings.get(key, "") or "").strip()
            if value and value not in values:
                values.append(value)
        deduplication = settings.get("deduplication", {}) or {}
        if isinstance(deduplication, dict):
            value = str(deduplication.get("removed_output", "") or "").strip()
            if value and value not in values:
                values.append(value)
        return values

    def _build_dependency_graph(self, steps: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
        producer_by_output: dict[str, tuple[str, int]] = {}
        ordered_outputs_by_step: dict[str, list[str]] = {}
        for step in steps:
            step_id = str(step.get("id", ""))
            outputs = self._ordered_output_refs(step)
            ordered_outputs_by_step[step_id] = outputs
            for output_index, output_ref in enumerate(outputs):
                producer_by_output[output_ref] = (step_id, output_index)

        consumed_outputs: set[str] = set()
        edges: list[dict[str, Any]] = []
        seen_edges: set[tuple[str, str, str, int]] = set()
        excel_sink_ids: set[str] = set()
        for step in steps:
            consumer_id = str(step.get("id", ""))
            step_type = str(step.get("type", ""))
            if step_type in {"excel_export", "csv_row_export", "csv_table_export"}:
                excel_sink_ids.add(consumer_id)
            inputs = {str(k): str(v) for k, v in (step.get("inputs", {}) or {}).items() if str(v).strip()}
            for input_index, input_ref in enumerate(self._ordered_input_refs(step_type, inputs)):
                producer = producer_by_output.get(input_ref)
                if producer is None:
                    continue
                producer_id, producer_output_index = producer
                edge_key = (producer_id, consumer_id, input_ref, input_index)
                if edge_key in seen_edges:
                    continue
                seen_edges.add(edge_key)
                consumed_outputs.add(input_ref)
                edges.append(
                    {
                        "producer_id": producer_id,
                        "consumer_id": consumer_id,
                        "output_ref": input_ref,
                        "producer_output_index": producer_output_index,
                        "consumer_input_index": input_index,
                    }
                )

        incoming_by_consumer: dict[str, list[str]] = {}
        for edge in edges:
            incoming_by_consumer.setdefault(str(edge.get("consumer_id", "")), []).append(
                str(edge.get("producer_id", ""))
            )
        depth_cache: dict[str, int] = {}

        def dependency_depth(step_id: str, visiting: set[str] | None = None) -> int:
            if step_id in depth_cache:
                return depth_cache[step_id]
            visiting = set(visiting or ())
            if step_id in visiting:
                return 0
            visiting.add(step_id)
            producers = [value for value in incoming_by_consumer.get(step_id, []) if value]
            if not producers:
                depth = 0
            else:
                depth = 1 + max(dependency_depth(producer, visiting) for producer in producers)
            depth_cache[step_id] = depth
            return depth

        for edge in edges:
            edge["level"] = max(1, dependency_depth(str(edge.get("consumer_id", ""))))

        unused_outputs: list[dict[str, Any]] = []
        for step in steps:
            step_id = str(step.get("id", ""))
            step_type = str(step.get("type", ""))
            for output_index, output_ref in enumerate(ordered_outputs_by_step.get(step_id, [])):
                if output_ref in consumed_outputs:
                    continue
                if step_type in {"excel_export", "csv_row_export", "csv_table_export"}:
                    continue
                unused_outputs.append(
                    {
                        "producer_id": step_id,
                        "output_ref": output_ref,
                        "producer_output_index": output_index,
                    }
                )
        return edges, unused_outputs, excel_sink_ids

    def set_steps(
        self,
        steps: list[dict[str, Any]],
        *,
        rows_by_id: dict[str, int | None],
        additional_rows_by_id: dict[str, dict[str, int | None]],
        type_categories: dict[str, str],
        output_labels: dict[str, str],
        selected_step_id: str = "",
        editable: bool = True,
        scroll_snapshot: tuple[str, int, int | None] | None = None,
    ) -> None:
        updates_enabled = self.container.updatesEnabled()
        self.container.setUpdatesEnabled(False)
        try:
            previous_selection = selected_step_id or self._selected_step_id
            # For existing cards preserve their *viewport* position. New tasks
            # (including copies) keep the old ensureWidgetVisible behaviour.
            if scroll_snapshot is None and previous_selection in self._cards:
                scroll_snapshot = self.scroll_snapshot(previous_selection)
            self._scroll_restore_timer.stop()
            self._pending_scroll_snapshot = None
            self._pending_reveal_step_id = ""
            self._scroll_restore_attempts = 0
            self.clear()

            if not steps:
                self._dependency_rail.setVisible(False)
                self.layout.addStretch(1)
                self._add_task_actions(editable)
                self.layout.addStretch(1)
                return

            self._dependency_rail.setVisible(True)

            for index, step in enumerate(steps, start=1):
                step_id = str(step.get("id", ""))
                step_type_key = str(step.get("type", ""))
                step_inputs = {str(key): str(value) for key, value in (step.get("inputs", {}) or {}).items() if value}
                step_settings = step.get("settings", {}) or {}
                input_values = task_input_values(
                    step_type_key,
                    step_inputs,
                    output_labels,
                    direct_source=task_direct_source_text(step_type_key, step_settings),
                )
                if step_type_key == "excel_export":
                    excel_specs = excel_passthrough_specs(step)
                    output_values = [
                        f'Tabelle "{str(spec.get("sheet_name", "") or f"Blatt{position}")}"'
                        for position, spec in enumerate(excel_specs, start=1)
                    ]
                    output_values.append(f"Excel-Datei: {task_output_file_text(step_settings)}")
                else:
                    output_values = task_output_values(
                        step_type_key,
                        step_settings,
                        result_text=f"Ergebnistabelle aus Schritt {index}",
                        output_file=task_output_file_text(step_settings),
                        result_reference=str(step.get("output", "") or "").strip(),
                    )
                output_refs = self._ordered_output_refs(step)
                extra_rows = additional_rows_by_id.get(step_id, {})
                output_rows = []
                for output_index, output_ref in enumerate(output_refs):
                    if output_index == 0:
                        output_rows.append(rows_by_id.get(step_id))
                    else:
                        output_rows.append(extra_rows.get(output_ref))
                if step_type_key in {"excel_export", "csv_row_export", "csv_table_export"}:
                    output_rows.append(None)

                card = StepCard(
                    step_id=step_id,
                    position=index,
                    category=type_categories.get(step_type_key, "Transformationen"),
                    name=task_list_display_name(step_type_key, str(step.get("name", ""))),
                    description=str(step.get("description", "") or ""),
                    description_important=description_is_important(step.get("description_important")),
                    input_values=input_values,
                    output_values=output_values,
                    output_rows=output_rows,
                    editable=editable,
                    # Show both available directions; invalid dependency moves
                    # are explained on click instead of silently disabling arrows.
                    can_move_up=index > 1,
                    can_move_down=index < len(steps),
                    can_reposition=len(steps) > 1,
                    parent=self._step_column,
                )
                card.geometry_changed.connect(self._dependency_rail.update)
                card.selected.connect(self.select_step)
                card.edit_requested.connect(self.edit_requested.emit)
                card.insert_after_requested.connect(self.insert_after_requested.emit)
                card.preview_requested.connect(self.preview_requested.emit)
                card.duplicate_requested.connect(self.duplicate_requested.emit)
                card.delete_requested.connect(self.delete_requested.emit)
                card.move_requested.connect(self.move_requested.emit)
                card.move_to_position_requested.connect(self.move_to_position_requested.emit)
                self._add_centered_widget(card)
                self._cards[step_id] = card

            self._add_task_actions(editable)
            self.layout.addStretch(1)
            edges, unused_outputs, excel_sink_ids = self._build_dependency_graph(steps)
            unused_by_step: dict[str, set[int]] = {}
            for item in unused_outputs:
                unused_by_step.setdefault(str(item.get("producer_id", "")), set()).add(int(item.get("producer_output_index", 0)))
            for card_id, card in self._cards.items():
                card.set_unused_output_indices(unused_by_step.get(card_id, set()))
            self._dependency_rail.set_graph(
                cards=self._cards,
                edges=edges,
                unused_outputs=unused_outputs,
                excel_sink_ids=excel_sink_ids,
            )
            self._dependency_rail.set_highlight_mode(self._line_highlight_mode)
            self._dependency_rail.set_inactive_edges_dotted(self._inactive_lines_dotted)
            self._unused_result_step_ids = unconsumed_result_step_ids(
                {str(step.get("id", "")): self._ordered_output_refs(step) for step in steps},
                edges,
                terminal_step_ids=excel_sink_ids,
            )
            self._apply_unused_result_highlights()
            ids = [str(step.get("id", "")) for step in steps]
            selected_id = previous_selection if previous_selection in ids else ids[0]
            # Calling ensureWidgetVisible on a just-rebuilt card is too early on
            # Windows: its parent widget and the scrollbar may still have old sizes.
            self.select_step(selected_id, emit=False, ensure_visible=False)
            if scroll_snapshot is not None:
                self.restore_scroll_snapshot(scroll_snapshot)
            else:
                # An added/copied task did not exist in the old card list. Reveal
                # it when the new scroll range has been calculated.
                self._pending_reveal_step_id = selected_id
                self._scroll_restore_attempts = 0
                self._scroll_restore_timer.start(0)
        finally:
            # Полностью разместить новую цепочку до следующей отрисовки/окна ошибки.
            # Старые карточки скрыты сразу; deleteLater может ждать выхода из модального цикла.
            try:
                for index in range(self.layout.count()):
                    widget = self.layout.itemAt(index).widget()
                    if widget is not None:
                        widget.show()
                self._root_layout.invalidate()
                self.layout.invalidate()
                self._root_layout.activate()
                self.layout.activate()
                self._fit_line_mode_bar_to_column()
            finally:
                self.container.setUpdatesEnabled(updates_enabled)
            self._dependency_rail.update()


    def select_step(self, step_id: str, emit: bool = True, *, ensure_visible: bool = True) -> None:
        if step_id not in self._cards:
            return
        self._selected_step_id = step_id
        for card_id, card in self._cards.items():
            card.set_selected(card_id == step_id)
        self._dependency_rail.set_selected_step(step_id)
        if ensure_visible:
            # A user-selected card takes precedence over an old deferred
            # restoration (for example, if the user clicks while layout runs).
            self._pending_scroll_snapshot = None
            self._pending_reveal_step_id = ""
            self._scroll_restore_timer.stop()
            self.ensureWidgetVisible(self._cards[step_id], 40, 40)
        if emit:
            self.selection_changed.emit(step_id)

