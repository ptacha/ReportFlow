from app.connection_routing import (
    assign_connection_lanes,
    assign_source_endpoint_offsets,
    assign_target_endpoint_positions,
)


def test_fan_out_rebuilds_far_target_top_and_near_target_bottom():
    offsets = assign_source_endpoint_offsets(
        [
            ("1-3", ("step-1", 0), 2),
            ("1-4", ("step-1", 0), 3),
        ],
        max_offset=6.0,
    )
    assert offsets == {"1-4": -6.0, "1-3": 6.0}


def test_target_three_reverses_incoming_source_order_nearest_top_farthest_bottom():
    positions = assign_target_endpoint_positions(
        [
            ("1-3", "step-3", 430.0, 0),
            ("2-3", "step-3", 450.0, 1),
        ],
        max_offset=6.0,
    )
    # The local 2 -> 3 route gets the first/top slot.  The older/farther
    # 1 -> 3 route is rebuilt onto the final/bottom slot.
    assert positions["2-3"] == 424.0
    assert positions["1-3"] == 456.0
    assert positions["2-3"] < positions["1-3"]


def test_target_four_places_one_to_four_at_the_end_after_new_links_appear():
    before = assign_target_endpoint_positions(
        [("1-4", "step-4", 650.0, 0)],
        max_offset=6.0,
    )
    after = assign_target_endpoint_positions(
        [
            ("1-4", "step-4", 650.0, 0),
            ("2-4", "step-4", 670.0, 1),
            ("3-4", "step-4", 690.0, 2),
        ],
        max_offset=6.0,
    )
    assert before["1-4"] == 644.0
    # Once the nearer tasks exist, all target points are rebuilt globally:
    # nearest 3 -> 4 is top, 2 -> 4 is middle, farthest 1 -> 4 is bottom/end.
    assert after["3-4"] == 644.0
    assert after["2-4"] == 670.0
    assert after["1-4"] == 696.0
    assert after["3-4"] < after["2-4"] < after["1-4"]
    assert after["1-4"] > before["1-4"]


def test_local_two_to_three_no_longer_crosses_one_to_three_target_leg():
    lanes = assign_connection_lanes(
        [("1-3", 1, 4), ("2-3", 3, 4)],
        lane_count=6,
        gap=0,
    )
    targets = assign_target_endpoint_positions(
        [
            ("1-3", "step-3", 430.0, 0),
            ("2-3", "step-3", 450.0, 1),
        ],
        max_offset=6.0,
    )
    sources = assign_source_endpoint_offsets(
        [
            ("1-3", ("step-1", 0), 2),
            ("2-3", ("step-2", 0), 2),
        ],
        max_offset=6.0,
    )
    # Inner lane is the local 2 -> 3 connection.  It ends at the top target
    # before the outer 1 -> 3 route draws its lower horizontal target leg.
    assert lanes["2-3"] > lanes["1-3"]
    local_source_y = 350.0 + sources["2-3"]
    local_target_y = targets["2-3"]
    far_target_y = targets["1-3"]
    assert local_source_y < local_target_y < far_target_y


def test_duplicate_target_slots_still_get_distinct_points():
    positions = assign_target_endpoint_positions(
        [
            ("far", "target", 500.0, 0),
            ("near", "target", 500.0, 1),
        ],
        max_offset=6.0,
    )
    assert positions == {"near": 494.0, "far": 506.0}
