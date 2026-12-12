from app.connection_routing import assign_connection_lanes


def test_long_connections_are_routed_outside_short_nested_connections():
    lanes = assign_connection_lanes(
        [
            ("long", 0, 1000),
            ("medium", 100, 900),
            ("short", 200, 300),
        ],
        lane_count=6,
    )
    assert lanes["long"] < lanes["medium"] < lanes["short"]


def test_short_non_overlapping_connections_share_inner_track():
    lanes = assign_connection_lanes(
        [("a", 10, 40), ("b", 100, 130), ("c", 200, 230)],
        lane_count=6,
    )
    assert lanes == {"a": 5, "b": 5, "c": 5}


def test_overlapping_connections_do_not_share_track_while_tracks_are_available():
    lanes = assign_connection_lanes(
        [("a", 0, 100), ("b", 20, 80), ("c", 30, 70)],
        lane_count=6,
    )
    assert len({lanes["a"], lanes["b"], lanes["c"]}) == 3


def test_single_local_connection_stays_closest_to_cards():
    lanes = assign_connection_lanes([("only", 10, 20)], lane_count=6)
    assert lanes["only"] == 5
