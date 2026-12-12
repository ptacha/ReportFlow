from app.connection_routing import (
    assign_connection_lanes,
    assign_source_endpoint_positions_by_lane,
    assign_target_endpoint_positions_by_lane,
)


def _one_to_two_and_five(order):
    intervals = {
        "1-2": (1, 2),
        "1-5": (1, 8),
    }
    lanes = assign_connection_lanes(
        [(key, *intervals[key]) for key in order],
        lane_count=6,
        gap=0,
    )
    # Deliberately model the problematic semantic row order: local 1->2 is
    # above the far 1->5 output in the card.  Global lane ordering must be
    # allowed to reassign those physical slots.
    source = assign_source_endpoint_positions_by_lane(
        [
            ("1-2", "step-1", 100.0, lanes["1-2"]),
            ("1-5", "step-1", 120.0, lanes["1-5"]),
        ],
        max_offset=6.0,
    )
    return lanes, source


def test_fan_out_is_independent_of_edge_creation_order():
    forward = _one_to_two_and_five(["1-2", "1-5"])
    reverse = _one_to_two_and_five(["1-5", "1-2"])
    assert forward == reverse


def test_far_one_to_five_leaves_above_local_one_to_two_even_when_its_row_was_lower():
    lanes, source = _one_to_two_and_five(["1-2", "1-5"])
    assert lanes["1-5"] < lanes["1-2"]  # far route is physically outer
    assert source["1-5"] < source["1-2"]  # outer route leaves above inner
    # This is the no-crossing condition at the common source: the long
    # horizontal leg is above the local route's vertical segment.
    assert source == {"1-5": 94.0, "1-2": 126.0}


def test_two_parallel_edges_between_same_tasks_are_mirrored_at_both_cards():
    lanes = assign_connection_lanes(
        [("table-a", 1, 2), ("table-b", 1, 2)],
        lane_count=6,
        gap=0,
    )
    source = assign_source_endpoint_positions_by_lane(
        [
            ("table-a", "step-1", 100.0, lanes["table-a"]),
            ("table-b", "step-1", 120.0, lanes["table-b"]),
        ],
        max_offset=6.0,
    )
    target = assign_target_endpoint_positions_by_lane(
        [
            ("table-a", "step-2", 200.0, lanes["table-a"]),
            ("table-b", "step-2", 220.0, lanes["table-b"]),
        ],
        max_offset=6.0,
    )
    outer = min(lanes, key=lanes.get)
    inner = max(lanes, key=lanes.get)
    assert source[outer] < source[inner]
    assert target[outer] > target[inner]


def test_lane_ordered_endpoint_helpers_ignore_input_list_order():
    lanes = {"outer": 4, "inner": 5}
    a_source = assign_source_endpoint_positions_by_lane(
        [("inner", "s", 100.0, 5), ("outer", "s", 120.0, 4)]
    )
    b_source = assign_source_endpoint_positions_by_lane(
        [("outer", "s", 120.0, 4), ("inner", "s", 100.0, 5)]
    )
    a_target = assign_target_endpoint_positions_by_lane(
        [("inner", "t", 200.0, 5), ("outer", "t", 220.0, 4)]
    )
    b_target = assign_target_endpoint_positions_by_lane(
        [("outer", "t", 220.0, 4), ("inner", "t", 200.0, 5)]
    )
    assert a_source == b_source
    assert a_target == b_target
    assert a_source["outer"] < a_source["inner"]
    assert a_target["outer"] > a_target["inner"]
