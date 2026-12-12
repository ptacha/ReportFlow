from pathlib import Path
import os

import pytest

from app.connection_routing import direct_incoming_edge_keys, direct_outgoing_edge_keys

ROOT = Path(__file__).resolve().parents[1]


def optional_visual_gui_test(func):
    """Keep DPI/style-sensitive layout checks available without blocking releases.

    These tests remain useful for manual UI audits on a real Windows desktop, but
    exact widget geometry varies with Qt style, font metrics and DPI.  Functional
    connection-mode behaviour is still covered by mandatory GUI tests below.
    """
    return pytest.mark.skipif(
        os.environ.get("REPORTFLOW_RUN_OPTIONAL_VISUAL_GUI_TESTS") != "1",
        reason=(
            "Optional visual Qt geometry audit; set "
            "REPORTFLOW_RUN_OPTIONAL_VISUAL_GUI_TESTS=1 to run it."
        ),
    )(func)


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Real Qt is required to test the fixed connection-mode control")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-connection-mode-test"])
    yield app
    for widget in app.topLevelWidgets():
        widget.close()
    app.processEvents()


def edge(producer: str, consumer: str, ref: str, out_index: int = 0, in_index: int = 0):
    return {
        "producer_id": producer,
        "consumer_id": consumer,
        "output_ref": ref,
        "producer_output_index": out_index,
        "consumer_input_index": in_index,
    }


def test_incoming_and_outgoing_modes_are_exact_mirrors_for_selected_task():
    edges = [
        edge("1", "3", "a"),
        edge("2", "3", "b"),
        edge("3", "4", "c"),
        edge("3", "5", "c"),
        edge("1", "4", "a"),
    ]
    assert direct_incoming_edge_keys(edges, "3") == {
        ("1", "3", "a", 0, 0),
        ("2", "3", "b", 0, 0),
    }
    assert direct_outgoing_edge_keys(edges, "3") == {
        ("3", "4", "c", 0, 0),
        ("3", "5", "c", 0, 0),
    }


def test_outgoing_mode_never_walks_to_descendants():
    edges = [edge("1", "2", "a"), edge("2", "3", "b"), edge("3", "4", "c")]
    assert direct_outgoing_edge_keys(edges, "2") == {("2", "3", "b", 0, 0)}
    assert ("3", "4", "c", 0, 0) not in direct_outgoing_edge_keys(edges, "2")


def test_connection_mode_control_scrolls_with_task_content_and_uses_exact_labels():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    assert 'self.setViewportMargins(0, LINE_MODE_TOP_MARGIN, 0, 0)' not in source
    assert 'def _position_line_mode_bar' not in source
    assert 'self._line_mode_bar = QFrame(self._step_column)' in source
    assert 'self.layout.addWidget(self._line_mode_bar, 0, Qt.AlignmentFlag.AlignHCenter)' in source
    assert 'self._incoming_lines_button.setText("Eingehend")' in source
    assert 'self._outgoing_lines_button.setText("Ausgehend")' in source
    assert 'self._dotted_lines_button.setText("Nebenlinien")' in source
    assert 'self._line_mode_group.setExclusive(True)' in source
    assert 'self._line_mode_group.addButton(self._dotted_lines_button)' not in source
    # Segment widths never grow beyond the 535 px task-card minimum.
    assert 'LINE_MODE_MIN_HORIZONTAL_PADDING = 2' in source
    assert 'LINE_MODE_PREFERRED_HORIZONTAL_PADDING = 12' in source
    assert 'LINE_MODE_BAR_WIDTH = STEP_CARD_MIN_WIDTH' in source
    assert 'self._unused_lines_button.setText("Ungenutzt")' in source
    assert 'self._line_mode_group.addButton(self._unused_lines_button)' not in source
    assert 'f" background: transparent; border: none; border-radius: 0px; padding: 5px {padding}px;' in source
    assert 'self._step_column.installEventFilter(self)' in source


def test_switch_only_rebuilds_active_edges_not_route_geometry():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    start = source.index("    def set_highlight_mode(self, mode: str) -> None:")
    end = source.index("\n    def highlight_mode", start)
    block = source[start:end]
    assert "self._rebuild_active_edges()" in block
    assert "self.update()" in block
    assert "_edge_positions" not in block
    assert "_lane_indices" not in block
    assert "set_graph" not in block


def test_real_mode_switch_is_exclusive_sticky_and_changes_only_direct_edges(qt_app):
    from app.ui.step_chain import StepChainWidget

    chain = StepChainWidget()
    chain.resize(960, 500)
    chain.show()
    qt_app.processEvents()

    rail = chain._dependency_rail
    rail._edges = [
        edge("1", "3", "a"),
        edge("2", "3", "b"),
        edge("3", "4", "c"),
        edge("3", "5", "c"),
    ]
    rail.set_selected_step("3")

    assert chain.line_highlight_mode() == "incoming"
    assert chain._incoming_lines_button.isChecked()
    assert not chain._outgoing_lines_button.isChecked()
    assert rail._active_edge_keys == {
        ("1", "3", "a", 0, 0),
        ("2", "3", "b", 0, 0),
    }

    chain._outgoing_lines_button.click()
    qt_app.processEvents()
    assert chain.line_highlight_mode() == "outgoing"
    assert not chain._incoming_lines_button.isChecked()
    assert chain._outgoing_lines_button.isChecked()
    assert rail.highlight_mode() == "outgoing"
    assert rail._active_edge_keys == {
        ("3", "4", "c", 0, 0),
        ("3", "5", "c", 0, 0),
    }

    # Selecting a different task must not reset the chosen mode.
    rail.set_selected_step("2")
    assert chain.line_highlight_mode() == "outgoing"
    assert rail.highlight_mode() == "outgoing"


@optional_visual_gui_test
def test_real_mode_bar_is_centered_in_task_column_and_scrolls_away(qt_app):
    from PySide6.QtCore import QPoint
    from app.ui.step_chain import StepChainWidget

    chain = StepChainWidget()
    chain.resize(max(1000, chain.minimumWidth()), 420)
    # Make the scrolling column tall without depending on task-catalog details.
    chain.layout.addSpacing(1200)
    chain.show()
    for _ in range(5):
        qt_app.processEvents()
    chain._fit_line_mode_bar_to_column()
    qt_app.processEvents()

    bar = chain._line_mode_bar
    assert bar.parent() is chain._step_column
    # QVBoxLayout with AlignHCenter may differ by one logical pixel when the
    # free width is odd. Compare the two actual side gaps instead of assuming a
    # platform-specific absolute x-coordinate.
    left_gap = bar.x()
    right_gap = chain._step_column.width() - (bar.x() + bar.width())
    assert left_gap >= 0
    assert right_gap >= 0
    assert abs(left_gap - right_gap) <= 2

    assert chain.verticalScrollBar().maximum() > 0
    before_y = bar.mapTo(chain.viewport(), QPoint(0, 0)).y()
    chain.verticalScrollBar().setValue(chain.verticalScrollBar().maximum())
    for _ in range(2):
        qt_app.processEvents()
    after_y = bar.mapTo(chain.viewport(), QPoint(0, 0)).y()
    assert after_y < before_y


@optional_visual_gui_test
def test_real_mode_bar_fits_minimum_task_column_width(qt_app):
    from app.ui.step_chain import StepChainWidget

    chain = StepChainWidget()
    # Use the widget's real runtime minimum. It includes the system scrollbar,
    # frame and current dependency-rail capacity and is intentionally not the
    # historical 700 px baseline on every Windows style/DPI combination.
    chain.resize(chain.minimumWidth(), 420)
    chain.show()
    for _ in range(5):
        qt_app.processEvents()
    chain._fit_line_mode_bar_to_column()
    qt_app.processEvents()

    bar = chain._line_mode_bar
    column_width = chain._step_column.width()
    assert column_width > 0
    assert 0 <= bar.x()
    assert bar.x() + bar.width() <= column_width

    buttons = chain._line_mode_buttons()
    padding = chain._line_mode_horizontal_padding
    assert 2 <= padding <= 12
    # What matters visually is that every complete label is visible and that
    # the combined segments stay inside the task column. Do not compare against
    # QToolButton.sizeHint(), whose style chrome differs between Qt/Windows builds.
    assert bar.width() == 535
    assert len(buttons) == 4
    assert sum(button.width() for button in buttons) == bar.width() - 2
    for button in buttons:
        text_width = button.fontMetrics().horizontalAdvance(button.text())
        assert button.width() >= text_width + (2 * padding)


@optional_visual_gui_test
def test_real_mode_bar_uses_preferred_padding_when_task_column_has_room(qt_app):
    from app.ui.step_chain import (
        LINE_MODE_PREFERRED_HORIZONTAL_PADDING,
        StepChainWidget,
    )

    chain = StepChainWidget()
    chain.show()
    for _ in range(3):
        qt_app.processEvents()

    # Determine how much non-column width this concrete platform/style needs,
    # then deliberately give the column more than the preferred label width.
    preferred_required = chain._line_mode_required_width(
        chain._line_mode_base_fonts,
        LINE_MODE_PREFERRED_HORIZONTAL_PADDING,
    )
    overhead = max(0, chain.width() - chain._step_column.width())
    chain.resize(max(chain.minimumWidth(), overhead + preferred_required + 40), 420)
    for _ in range(5):
        qt_app.processEvents()
    chain._fit_line_mode_bar_to_column()
    qt_app.processEvents()

    assert preferred_required == 535
    assert chain._step_column.width() >= preferred_required
    assert chain._line_mode_horizontal_padding == LINE_MODE_PREFERRED_HORIZONTAL_PADDING
    buttons = chain._line_mode_buttons()
    assert len(buttons) == 4
    assert sum(button.width() for button in buttons) == 533
    for button in buttons:
        text_width = button.fontMetrics().horizontalAdvance(button.text())
        assert button.width() >= text_width + (2 * LINE_MODE_PREFERRED_HORIZONTAL_PADDING)
