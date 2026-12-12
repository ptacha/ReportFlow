from pathlib import Path
import os

import pytest

ROOT = Path(__file__).resolve().parents[1]
STEP_CHAIN = ROOT / "app" / "ui" / "step_chain.py"


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Real Qt is required to test the dotted-line toggle")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-dotted-lines-test"])
    yield app
    for widget in app.topLevelWidgets():
        widget.close()
    app.processEvents()


def _source() -> str:
    return STEP_CHAIN.read_text(encoding="utf-8")


def test_dotted_toggle_has_exact_third_label_and_is_independent_from_direction_group():
    source = _source()
    assert 'self._dotted_lines_button.setText("Nebenlinien")' in source
    assert 'self._dotted_lines_button.setCheckable(True)' in source
    assert 'self._dotted_lines_button.setChecked(False)' in source
    assert 'self._dotted_lines_button.toggled.connect(self._set_inactive_lines_dotted)' in source
    assert 'self._line_mode_group.addButton(self._dotted_lines_button)' not in source


def test_dotted_toggle_affects_only_inactive_edges_and_never_rebuilds_routes():
    source = _source()
    assert 'if self._inactive_edges_dotted and not active:' in source
    assert 'pen.setStyle(Qt.PenStyle.DotLine)' in source
    assert 'pen.setStyle(Qt.PenStyle.SolidLine)' in source
    start = source.index('    def set_inactive_edges_dotted(self, enabled: bool) -> None:')
    end = source.index('\n    def inactive_edges_dotted', start)
    block = source[start:end]
    assert 'self.update()' in block
    assert '_edge_positions' not in block
    assert '_lane_indices' not in block
    assert 'set_graph' not in block


def test_mode_bar_is_not_sticky_and_uses_same_column_spacing_as_plus_action():
    source = _source()
    assert 'self._line_mode_bar = QFrame(self._step_column)' in source
    assert 'self.layout.addWidget(self._line_mode_bar, 0, Qt.AlignmentFlag.AlignHCenter)' in source
    assert 'self.setViewportMargins(' not in source
    assert 'def _position_line_mode_bar' not in source
    assert 'self.layout.setSpacing(10)' in source
    # There is no special extra spacer before the + action anymore; both top
    # mode controls and bottom add action use the same task-column spacing.
    assert 'self.layout.addSpacing(2)\n        self._add_task_actions(editable)' not in source
    assert 'self._root_layout.setContentsMargins(STEP_CHAIN_MARGIN_LEFT, 18, STEP_CHAIN_MARGIN_RIGHT, 18)' in source


def test_real_third_button_is_independent_and_persists_across_direction_switches(qt_app):
    from app.ui.step_chain import StepChainWidget

    chain = StepChainWidget()
    chain.resize(1000, 420)
    chain.show()
    qt_app.processEvents()

    assert chain.line_highlight_mode() == "incoming"
    assert not chain.inactive_lines_dotted()
    assert not chain._dotted_lines_button.isChecked()

    chain._dotted_lines_button.click()
    qt_app.processEvents()
    assert chain.inactive_lines_dotted()
    assert chain._dependency_rail.inactive_edges_dotted()
    assert chain._dotted_lines_button.isChecked()
    assert chain._incoming_lines_button.isChecked()

    chain._outgoing_lines_button.click()
    qt_app.processEvents()
    assert chain.line_highlight_mode() == "outgoing"
    assert chain.inactive_lines_dotted()
    assert chain._dotted_lines_button.isChecked()

    chain._dotted_lines_button.click()
    qt_app.processEvents()
    assert not chain.inactive_lines_dotted()
    assert not chain._dependency_rail.inactive_edges_dotted()
    assert chain._outgoing_lines_button.isChecked()
