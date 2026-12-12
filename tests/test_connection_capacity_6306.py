from pathlib import Path

from app.connection_routing import (
    assign_connection_lanes_dynamic,
    connection_lane_conflicts,
)
import ast

ROOT = Path(__file__).resolve().parents[1]
STEP_CHAIN = ROOT / "app" / "ui" / "step_chain.py"


def _step_chain_constants():
    tree = ast.parse(STEP_CHAIN.read_text(encoding="utf-8"))
    wanted = {
        "DEPENDENCY_LANE_LEFT", "DEPENDENCY_LANE_STEP",
        "DEPENDENCY_MAX_LANES", "DEPENDENCY_MIN_LANES", "DEPENDENCY_BASE_LANES",
        "DEPENDENCY_RAIL_WIDTH", "STEP_CARD_MIN_WIDTH", "STEP_CHAIN_MIN_WIDTH",
        "STEP_CHAIN_MARGIN_LEFT", "STEP_CHAIN_MARGIN_RIGHT",
        "STEP_CHAIN_RAIL_CARD_SPACING", "STEP_CHAIN_WIDTH_SAFETY",
    }
    result = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in wanted:
            result[target.id] = ast.literal_eval(node.value)
    return result


def _nested_intervals(count: int):
    return [(f"edge-{index}", index, 100 - index) for index in range(count)]


def test_dependency_area_keeps_the_established_ten_track_width_and_task_card_minimum():
    c = _step_chain_constants()
    assert c["DEPENDENCY_RAIL_WIDTH"] == 117
    assert c["STEP_CARD_MIN_WIDTH"] == 535
    assert c["STEP_CHAIN_MIN_WIDTH"] == 700
    # Raw content still fits the historical 700 px baseline before the runtime
    # vertical-scrollbar/frame reserve is added by StepChainWidget.
    assert (
        c["STEP_CHAIN_MARGIN_LEFT"]
        + c["DEPENDENCY_RAIL_WIDTH"]
        + c["STEP_CHAIN_RAIL_CARD_SPACING"]
        + c["STEP_CARD_MIN_WIDTH"]
        + c["STEP_CHAIN_MARGIN_RIGHT"]
        <= c["STEP_CHAIN_MIN_WIDTH"]
    )


def test_parallel_route_spacing_supports_fifteen_tracks_with_dynamic_outer_growth():
    c = _step_chain_constants()
    assert c["DEPENDENCY_LANE_LEFT"] == 10.0
    assert c["DEPENDENCY_LANE_STEP"] == 9.0
    assert c["DEPENDENCY_MIN_LANES"] == 6
    assert c["DEPENDENCY_BASE_LANES"] == 10
    assert c["DEPENDENCY_MAX_LANES"] == 15

    max_rail_width = c["DEPENDENCY_RAIL_WIDTH"] + (
        c["DEPENDENCY_MAX_LANES"] - c["DEPENDENCY_BASE_LANES"]
    ) * c["DEPENDENCY_LANE_STEP"]
    assert max_rail_width == 162
    last_lane_x = c["DEPENDENCY_LANE_LEFT"] + (c["DEPENDENCY_MAX_LANES"] - 1) * c["DEPENDENCY_LANE_STEP"]
    anchor_x = max_rail_width - 5
    assert last_lane_x < anchor_x - 6


def test_lane_count_grows_only_when_six_tracks_are_not_enough():
    lanes, count = assign_connection_lanes_dynamic(
        _nested_intervals(7),
        min_lane_count=6,
        max_lane_count=15,
        gap=0,
    )
    assert count == 7
    assert len(set(lanes.values())) == 7
    assert not connection_lane_conflicts(_nested_intervals(7), lanes, gap=0)


def test_lane_growth_is_capped_at_fifteen_tracks():
    intervals = _nested_intervals(16)
    lanes, count = assign_connection_lanes_dynamic(
        intervals,
        min_lane_count=6,
        max_lane_count=15,
        gap=0,
    )
    assert count == 15
    assert max(lanes.values()) < 15
    # With sixteen mutually overlapping/nested routes and a hard fifteen-track
    # visual limit, track reuse becomes unavoidable rather than silently
    # creating a sixteenth lane.
    assert connection_lane_conflicts(intervals, lanes, gap=0)


def test_all_unselected_real_edges_use_the_same_stroke_width():
    source = STEP_CHAIN.read_text(encoding="utf-8")
    start = source.index("    def paintEvent(self, event) -> None:")
    end = source.index("        for item in self._unused_outputs:", start)
    block = source[start:end]
    assert "width = 3.0 if active else 1.0" in block
    assert "elif live:" not in block
    assert "width = 1.0" not in block


def test_normal_six_to_ten_lane_grid_is_packed_against_the_card_side():
    source = STEP_CHAIN.read_text(encoding="utf-8")
    assert "physical_capacity = max(DEPENDENCY_BASE_LANES, lane_count)" in source
    assert "physical_offset = physical_capacity - lane_count" in source
    assert "lane + physical_offset" in source


def test_task_chain_minimum_reserves_vertical_scrollbar_frame_and_dense_rail_width():
    source = STEP_CHAIN.read_text(encoding="utf-8")
    assert "QStyle.PixelMetric.PM_ScrollBarExtent" in source
    assert "step_chain_minimum_width_for_lanes" in source
    assert "STEP_CHAIN_WIDTH_SAFETY" in source
    assert "minimum_width_changed = Signal(int)" in source
    assert "self.minimum_width_changed.emit(required)" in source
    assert "dependency_rail_width_for_lanes" in source
