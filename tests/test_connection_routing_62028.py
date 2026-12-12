from pathlib import Path

from app.connection_routing import (
    assign_connection_lanes,
    assign_endpoint_offsets,
    assign_source_endpoint_offsets,
    assign_source_endpoint_positions_by_lane,
    assign_target_endpoint_positions,
    assign_target_endpoint_positions_by_lane,
    lane_endpoint_preferences,
)


ROOT = Path(__file__).resolve().parents[1]


def test_nested_links_are_compact_and_keep_local_link_nearest_cards():
    lanes = assign_connection_lanes(
        [
            ("far", 1, 6),
            ("middle", 1, 4),
            ("near", 1, 2),
        ],
        lane_count=6,
        gap=0,
    )
    assert lanes == {"far": 3, "middle": 4, "near": 5}


def test_unrelated_long_link_is_not_sent_to_outer_rail_just_because_spans_differ():
    lanes = assign_connection_lanes(
        [
            ("long", 0, 100),
            ("short-unrelated", 200, 210),
        ],
        lane_count=6,
        gap=0,
    )
    assert lanes["long"] == 5
    assert lanes["short-unrelated"] == 5


def test_fan_out_edges_get_distinct_points_and_reverse_target_order_for_nesting():
    offsets = assign_endpoint_offsets(
        [
            ("near", ("step-1", 0), 100.0, 200.0),
            ("middle", ("step-1", 0), 100.0, 300.0),
            ("far", ("step-1", 0), 100.0, 400.0),
        ],
        max_offset=6.0,
    )
    assert len(set(offsets.values())) == 3
    assert offsets["far"] < offsets["middle"] < offsets["near"]
    assert offsets == {"far": -6.0, "middle": 0.0, "near": 6.0}


def test_fan_in_edges_get_distinct_target_points_and_reverse_source_order_for_nesting():
    offsets = assign_endpoint_offsets(
        [
            ("far", ("step-4", 0), 500.0, 100.0),
            ("middle", ("step-4", 0), 500.0, 250.0),
            ("near", ("step-4", 0), 500.0, 400.0),
        ],
        max_offset=6.0,
    )
    assert len(set(offsets.values())) == 3
    assert offsets["near"] < offsets["middle"] < offsets["far"]


def test_dependency_rail_uses_unique_edge_key_including_both_row_indices():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    assert 'int(edge.get("producer_output_index", 0))' in source
    assert 'int(edge.get("consumer_input_index", 0))' in source
    assert "source_positions = assign_source_endpoint_positions_by_lane(" in source
    assert "target_positions = assign_target_endpoint_positions_by_lane(" in source
    assert "source_base.append((key, producer_id, source_y))" in source
    assert "target_base.append((key, consumer_id, target_y))" in source
    assert "Group by the whole card" in source


def test_rail_paints_from_precomputed_unique_edge_positions():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    paint = source[source.index("    def paintEvent(self, event)"):source.index("\n\nclass StepCard")]
    assert "edge_positions = self._edge_positions()" in paint
    assert "y_pair = edge_positions.get(key)" in paint


def test_branching_topology_keeps_local_links_inside_their_parent_routes():
    lanes = assign_connection_lanes(
        [
            ("1-3", 1, 4),
            ("1-4", 1, 6),
            ("2-3", 3, 4),
            ("2-4", 3, 6),
            ("3-4", 5, 6),
        ],
        lane_count=6,
        gap=0,
    )
    # Local links stay closest to the cards. Their containing routes step
    # outward only as far as necessary; the graph is not stretched to lane 0.
    assert lanes["2-3"] == 5
    assert lanes["3-4"] == 5
    assert lanes["1-3"] < lanes["2-3"]
    assert lanes["2-4"] < lanes["3-4"]
    assert lanes["1-4"] < min(lanes["1-3"], lanes["2-4"])
    assert min(lanes.values()) >= 2


def test_real_dependency_rail_fan_out_and_fan_in_points_are_distinct():
    import os
    import pytest

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Real Qt is required for dependency-rail integration")
    from PySide6.QtWidgets import QApplication
    from app.ui.step_chain import DependencyRail

    app = QApplication.instance() or QApplication(["reportflow-routing-test"])

    class Card:
        def __init__(self, outputs, inputs):
            self.outputs = outputs
            self.inputs = inputs

        def output_anchor_y(self, index, _target):
            return self.outputs[index]

        def input_anchor_y(self, index, _target):
            return self.inputs[index]

    rail = DependencyRail()
    rail._cards = {
        "s1": Card([100], []),
        "s2": Card([300], []),
        "s3": Card([500], []),
        "t3": Card([], [390, 410]),
        "t4": Card([], [600]),
    }
    rail._edges = [
        {"producer_id": "s1", "consumer_id": "t3", "output_ref": "a", "producer_output_index": 0, "consumer_input_index": 0},
        {"producer_id": "s1", "consumer_id": "t4", "output_ref": "a", "producer_output_index": 0, "consumer_input_index": 0},
        {"producer_id": "s2", "consumer_id": "t4", "output_ref": "b", "producer_output_index": 0, "consumer_input_index": 0},
        {"producer_id": "s3", "consumer_id": "t4", "output_ref": "c", "producer_output_index": 0, "consumer_input_index": 0},
    ]

    positions = rail._edge_positions()
    s1_points = [positions[rail._edge_key(edge)][0] for edge in rail._edges[:2]]
    t4_points = [positions[rail._edge_key(edge)][1] for edge in rail._edges[1:]]
    assert len(set(s1_points)) == 2
    assert len(set(t4_points)) == 3
    # Far fan-out leaves above the near link; far fan-in arrives below the near
    # link. Combined with compact nested lanes this prevents local crossings.
    assert s1_points[1] < s1_points[0]
    assert t4_points[0] > t4_points[1] > t4_points[2]
    app.processEvents()


def test_lane_endpoint_preferences_mirror_outer_and_inner_routes():
    prefs = lane_endpoint_preferences({"outer": 3, "middle": 4, "inner": 5}, max_offset=6.0)
    assert prefs == {"outer": -6.0, "middle": 0.0, "inner": 6.0}
    # Target endpoints use the mirrored sign in DependencyRail: top-out ->
    # bottom-in, bottom-out -> top-in.
    assert -prefs["outer"] == 6.0
    assert -prefs["inner"] == -6.0


def test_single_adjacent_route_leaves_bottom_and_enters_top():
    prefs = lane_endpoint_preferences({"adjacent": 5}, max_offset=6.0)
    source = assign_endpoint_offsets(
        [("adjacent", ("s1", 0), 100.0, 200.0)],
        max_offset=6.0,
        preferred_offsets=prefs,
    )
    target = assign_endpoint_offsets(
        [("adjacent", ("s2", 0), 200.0, 100.0)],
        max_offset=6.0,
        preferred_offsets={"adjacent": -prefs["adjacent"]},
    )
    assert source["adjacent"] == 6.0
    assert target["adjacent"] == -6.0


def test_nested_routes_use_opposite_source_and_target_order():
    lanes = {"far": 3, "middle": 4, "near": 5}
    prefs = lane_endpoint_preferences(lanes, max_offset=6.0)
    source = assign_endpoint_offsets(
        [
            ("far", ("s1", 0), 100.0, 400.0),
            ("middle", ("s1", 0), 100.0, 300.0),
            ("near", ("s1", 0), 100.0, 200.0),
        ],
        max_offset=6.0,
        preferred_offsets=prefs,
    )
    target = assign_endpoint_offsets(
        [
            ("far", ("t4", 0), 400.0, 100.0),
            ("middle", ("t3", 0), 300.0, 100.0),
            ("near", ("t2", 0), 200.0, 100.0),
        ],
        max_offset=6.0,
        preferred_offsets={key: -value for key, value in prefs.items()},
    )
    assert source["far"] < source["middle"] < source["near"]
    assert target["far"] > target["middle"] > target["near"]
    assert source["far"] == -target["far"]
    assert source["near"] == -target["near"]
