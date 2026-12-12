from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEP_CHAIN = ROOT / "app" / "ui" / "step_chain.py"


def _source() -> str:
    return STEP_CHAIN.read_text(encoding="utf-8")


def test_line_mode_switch_has_square_corners():
    source = _source()
    assert "QFrame#lineModeBar { background: #FFFFFF; border: 1px solid #D5DBE3; border-radius: 0px; }" in source
    assert "QFrame#lineModeBar { background: #FFFFFF; border: 1px solid #D5DBE3; border-radius: 6px; }" not in source
    assert "LINE_MODE_PREFERRED_HORIZONTAL_PADDING = 12" in source
    assert "LINE_MODE_MIN_HORIZONTAL_PADDING = 2" in source
    assert "padding: 5px {padding}px" in source
    assert "QToolButton#lineModeDotted" in source


def test_dependency_routes_use_integer_geometry_and_square_mitered_corners():
    source = _source()
    assert "DEPENDENCY_LANE_STEP = 9.0" in source
    assert "width = 3.0 if active else 1.0" in source
    assert "elif live:" not in source[source.index("    def paintEvent"):source.index("        for item in self._unused_outputs:")]
    assert "pen.setCapStyle(Qt.PenCapStyle.FlatCap)" in source
    assert "pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)" in source
    assert "pen.setMiterLimit(2.0)" in source
    assert "route_source_y = float(round(source_y))" in source
    assert "route_target_y = float(round(target_y))" in source


def test_orthogonal_route_stroke_is_drawn_without_antialiasing_but_markers_stay_separate():
    source = _source()
    route_start = source.index("            route_source_y = float(round(source_y))")
    route_end = source.index("        for item in self._unused_outputs:", route_start)
    block = source[route_start:route_end]
    assert "painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)" in block
    assert "painter.drawPath(path)" in block
    assert block.index("painter.restore()") < block.index("painter.drawEllipse")
    assert block.index("painter.restore()") < block.index("painter.drawPolygon")


def test_dependency_route_no_longer_uses_round_caps_or_round_joins():
    source = _source()
    start = source.index("    def paintEvent(self, event) -> None:")
    end = source.index("\n\nclass StepCard", start)
    block = source[start:end]
    assert "Qt.PenJoinStyle.RoundJoin" not in block
    assert "Qt.PenCapStyle.RoundCap" not in block


def test_pixel_render_test_uses_qpaintdevice_overload_not_bare_qpainter():
    source = Path(__file__).read_text(encoding="utf-8")
    assert "rail.render(image)" in source
    forbidden = "rail.render(" + "painter)"
    assert forbidden not in source



def test_real_dependency_elbows_render_as_continuous_solid_pixels_when_qt_is_available():
    import os
    import pytest

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Real Qt is required for pixel-level route rendering")
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication
    from app.ui.step_chain import DependencyRail

    app = QApplication.instance() or QApplication(["reportflow-route-render-test"])

    class CardStub:
        def __init__(self, output_y: int, input_y: int):
            self.output_y = output_y
            self.input_y = input_y

        def output_anchor_y(self, _index, _target):
            return self.output_y

        def input_anchor_y(self, _index, _target):
            return self.input_y

    rail = DependencyRail()
    from app.ui.step_chain import DEPENDENCY_RAIL_WIDTH, DEPENDENCY_LANE_LEFT, DEPENDENCY_LANE_STEP

    rail.resize(DEPENDENCY_RAIL_WIDTH, 180)
    edge = {
        "producer_id": "1",
        "consumer_id": "2",
        "output_ref": "result",
        "producer_output_index": 0,
        "consumer_input_index": 0,
        "level": 1,
    }
    rail.set_graph(
        cards={"1": CardStub(40, 40), "2": CardStub(120, 120)},
        edges=[edge],
        unused_outputs=[],
        excel_sink_ids=set(),
    )
    rail.show()
    for _ in range(4):
        app.processEvents()

    key = rail._edge_key(edge)
    lane = rail._lane_indices()[key]
    lane_x = int(round(DEPENDENCY_LANE_LEFT + lane * DEPENDENCY_LANE_STEP))
    source_y, target_y = rail._edge_positions()[key]
    source_y = int(round(source_y))
    target_y = int(round(target_y))

    image = QImage(rail.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor("#FFFFFF"))
    # Render directly into the paint device.  PySide6 6.11 requires an explicit
    # targetOffset when QWidget.render() receives a QPainter; using the QImage
    # overload also guarantees that Qt owns and closes the temporary painter.
    rail.render(image)

    expected = QColor("#2F77B8")
    # Both 90-degree elbows must contain the exact solid route color.  These
    # are the pixels that used to look incomplete with fractional widths and
    # rounded/antialiased joins.
    assert image.pixelColor(lane_x, source_y) == expected
    assert image.pixelColor(lane_x, target_y) == expected

    rail.close()
    app.processEvents()
