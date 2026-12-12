from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Iterable
from typing import Mapping, TypeVar

K = TypeVar("K", bound=Hashable)
G = TypeVar("G", bound=Hashable)


def direct_incoming_edge_keys(
    edges: Iterable[Mapping[str, object]],
    selected_step_id: str,
) -> set[tuple[str, str, str, int, int]]:
    """Return only connections that terminate directly at the selected task.

    Selection highlighting is intentionally local.  Clicking a task must not
    highlight the task's entire ancestor/descendant branch; only arrows whose
    consumer is the selected task are visually emphasized.
    """
    selected = str(selected_step_id or "")
    if not selected:
        return set()
    result: set[tuple[str, str, str, int, int]] = set()
    for edge in edges:
        if str(edge.get("consumer_id", "")) != selected:
            continue
        result.add(
            (
                str(edge.get("producer_id", "")),
                str(edge.get("consumer_id", "")),
                str(edge.get("output_ref", "")),
                int(edge.get("producer_output_index", 0) or 0),
                int(edge.get("consumer_input_index", 0) or 0),
            )
        )
    return result


def direct_outgoing_edge_keys(
    edges: Iterable[Mapping[str, object]],
    selected_step_id: str,
) -> set[tuple[str, str, str, int, int]]:
    """Return only connections that start directly at the selected task.

    This is the mirror of :func:`direct_incoming_edge_keys` and powers the
    optional outgoing-line highlight mode.  It deliberately does not traverse
    descendants: only arrows whose producer is the selected task are active.
    """
    selected = str(selected_step_id or "")
    if not selected:
        return set()
    result: set[tuple[str, str, str, int, int]] = set()
    for edge in edges:
        if str(edge.get("producer_id", "")) != selected:
            continue
        result.add(
            (
                str(edge.get("producer_id", "")),
                str(edge.get("consumer_id", "")),
                str(edge.get("output_ref", "")),
                int(edge.get("producer_output_index", 0) or 0),
                int(edge.get("consumer_input_index", 0) or 0),
            )
        )
    return result


def unconsumed_result_step_ids(
    outputs_by_step: Mapping[str, Iterable[str]],
    edges: Iterable[Mapping[str, object]],
    *,
    terminal_step_ids: Iterable[str] = (),
) -> set[str]:
    """Find tasks with at least one result not connected to another task.

    Consumption is tracked separately for every output of its producing task.
    When the main result is used but an optional second table (for example,
    removed duplicates) is not, the task still has an unused result.  Terminal
    file writers are valid endpoints, not accidentally unused tasks.  This is
    a visual analysis only: connections and table contents are unchanged.
    """
    consumed_outputs: set[tuple[str, str]] = set()
    for edge in edges:
        producer_id = str(edge.get("producer_id", "")).strip()
        output_ref = str(edge.get("output_ref", "")).strip()
        if producer_id and output_ref:
            consumed_outputs.add((producer_id, output_ref))

    terminals = {str(step_id) for step_id in terminal_step_ids}
    unused_steps: set[str] = set()
    for step_id, outputs in outputs_by_step.items():
        producer_id = str(step_id)
        if not producer_id or producer_id in terminals:
            continue
        for output in outputs:
            output_ref = str(output).strip()
            if output_ref and (producer_id, output_ref) not in consumed_outputs:
                unused_steps.add(producer_id)
                break
    return unused_steps


def assign_connection_lanes(
    intervals: Iterable[tuple[K, int, int]],
    *,
    lane_count: int = 6,
    gap: int = 5,
) -> dict[K, int]:
    """Assign compact tracks, keeping local/nested links nearest the cards.

    Lane 0 is the outermost track and the highest lane number is closest to
    the task cards.  Short/inner intervals are placed first on the innermost
    possible lane.  A containing interval is then forced to a lane outside all
    already placed intervals nested inside it.  This produces compact ladders
    such as lanes 3/4/5 instead of spreading the same three links over 0/3/5.

    Partially interleaving intervals cannot be made crossing-free when every
    endpoint lies on the same side of the rail; those links simply receive
    separate nearest-available lanes.
    """
    count = max(1, int(lane_count))
    prepared: list[tuple[K, int, int, int]] = []
    for key, first, second in intervals:
        start = min(int(first), int(second))
        end = max(int(first), int(second))
        prepared.append((key, start, end, end - start))
    if not prepared:
        return {}

    def strictly_contains(outer: tuple[K, int, int, int], inner: tuple[K, int, int, int]) -> bool:
        return (
            outer[1] <= inner[1]
            and outer[2] >= inner[2]
            and (outer[1] < inner[1] or outer[2] > inner[2])
        )

    occupied: list[list[tuple[int, int]]] = [[] for _ in range(count)]
    assigned_items: list[tuple[tuple[K, int, int, int], int]] = []
    result: dict[K, int] = {}

    def overlaps(lane: int, start: int, end: int) -> bool:
        return any(
            start <= other_end + gap and end >= other_start - gap
            for other_start, other_end in occupied[lane]
        )

    # Inner/local links first. A strict container is necessarily longer than
    # every interval inside it, so its children have already been assigned.
    order = sorted(
        prepared,
        key=lambda item: (item[3], item[1], item[2], str(item[0])),
    )

    for item in order:
        key, start, end, _span = item
        child_lanes = [
            lane
            for other, lane in assigned_items
            if strictly_contains(item, other)
        ]
        max_allowed = min(child_lanes) - 1 if child_lanes else count - 1
        max_allowed = max(-1, min(count - 1, max_allowed))

        lane = next(
            (
                candidate
                for candidate in range(max_allowed, -1, -1)
                if not overlaps(candidate, start, end)
            ),
            None,
        )
        if lane is None:
            # If all strictly valid outer lanes are exhausted, prefer the lane
            # with the fewest geometric overlaps and then the nearest lane.
            # This is only a fallback for graphs deeper than the fixed rail can
            # represent without reusing a track.
            candidates = range(count)
            lane = min(
                candidates,
                key=lambda candidate: (
                    sum(
                        1
                        for other_start, other_end in occupied[candidate]
                        if start <= other_end + gap and end >= other_start - gap
                    ),
                    0 if candidate <= max_allowed else 1,
                    abs(candidate - max_allowed),
                    -candidate,
                ),
            )

        occupied[lane].append((start, end))
        assigned_items.append((item, lane))
        result[key] = lane

    return result


def connection_lane_conflicts(
    intervals: Iterable[tuple[K, int, int]],
    lanes: Mapping[K, int],
    *,
    gap: int = 0,
) -> bool:
    """Return True when overlapping intervals were forced onto one lane.

    This is intentionally the same geometric conflict definition used by
    :func:`assign_connection_lanes`.  It lets the UI grow the rail from the
    normal six tracks only when the current graph actually needs more room.
    """
    occupied: dict[int, list[tuple[int, int]]] = defaultdict(list)
    spacing = max(0, int(gap))
    for key, first, second in intervals:
        lane = lanes.get(key)
        if lane is None:
            return True
        start = min(int(first), int(second))
        end = max(int(first), int(second))
        for other_start, other_end in occupied[int(lane)]:
            if start <= other_end + spacing and end >= other_start - spacing:
                return True
        occupied[int(lane)].append((start, end))
    return False


def assign_connection_lanes_dynamic(
    intervals: Iterable[tuple[K, int, int]],
    *,
    min_lane_count: int = 6,
    max_lane_count: int = 15,
    gap: int = 0,
) -> tuple[dict[K, int], int]:
    """Grow the routing rail only when six tracks are insufficient.

    The first conflict-free assignment between ``min_lane_count`` and
    ``max_lane_count`` wins. Graphs deeper than the configured visual limit
    keep the best capped fallback returned by ``assign_connection_lanes``.
    """
    items = list(intervals)
    minimum = max(1, int(min_lane_count))
    maximum = max(minimum, int(max_lane_count))
    last: dict[K, int] = {}
    for count in range(minimum, maximum + 1):
        candidate = assign_connection_lanes(items, lane_count=count, gap=gap)
        last = candidate
        if not connection_lane_conflicts(items, candidate, gap=gap):
            return candidate, count
    return last, maximum


def assign_endpoint_offsets(
    endpoints: Iterable[tuple[K, G, float, float]],
    *,
    max_offset: float = 6.0,
    preferred_offsets: Mapping[K, float] | None = None,
) -> dict[K, float]:
    """Give every connection at a shared row its own visible endpoint.

    Each item is ``(edge_key, endpoint_group, own_y, opposite_y)``.  Connections
    sharing ``endpoint_group`` are spread vertically around the row centre.
    Their order is intentionally the reverse of the opposite endpoint order.
    For the common fan-out/fan-in case this turns the routes into nested U-shapes:
    the far connection starts/ends on the outer side and can use an outer lane,
    while the near connection stays on the inner lane without crossing it.

    The offsets are small enough to remain visually attached to the same flow
    row, but their centres are always distinct for groups with multiple edges.

    ``preferred_offsets`` may supply a route-level preference for each edge.
    This is used by the dependency rail to keep the endpoints of one route
    mirrored: an inner/local route prefers the bottom of its source row and
    the top of its target row; an outer route does the opposite.  Shared rows
    are still spread to unique points.
    """
    grouped: dict[G, list[tuple[K, float, float]]] = defaultdict(list)
    for key, group, own_y, opposite_y in endpoints:
        grouped[group].append((key, float(own_y), float(opposite_y)))

    result: dict[K, float] = {}
    limit = max(0.0, float(max_offset))
    preferences = preferred_offsets or {}
    for items in grouped.values():
        if limit == 0.0:
            for key, _own_y, _opposite_y in items:
                result[key] = 0.0
            continue

        if preferred_offsets is not None:
            if len(items) == 1:
                key, _own_y, _opposite_y = items[0]
                preferred = float(preferences.get(key, 0.0))
                result[key] = max(-limit, min(limit, preferred))
                continue

            # Use the route preference as the primary ordering.  Equal route
            # preferences are broken by the opposite endpoint, retaining the
            # old nesting rule.  Spreading over the full small endpoint band
            # guarantees that no two arrows share the same point.
            ordered = sorted(
                items,
                key=lambda item: (
                    float(preferences.get(item[0], 0.0)),
                    -item[2],
                    str(item[0]),
                ),
            )
            count = len(ordered)
            step = (2.0 * limit) / (count - 1)
            offsets = [-limit + step * index for index in range(count)]
            for (key, _own_y, _opposite_y), offset in zip(ordered, offsets):
                result[key] = float(offset)
            continue

        if len(items) == 1:
            key, _own_y, _opposite_y = items[0]
            result[key] = 0.0
            continue

        # Reverse the opposite-end ordering.  This is what makes multiple links
        # from one output (or into one input) nest instead of crossing directly
        # after leaving/just before reaching the shared row.
        ordered = sorted(items, key=lambda item: (-item[2], str(item[0])))
        count = len(ordered)
        half_span = min(limit, 3.0 * (count - 1))
        step = (2.0 * half_span) / (count - 1)
        offsets = [-half_span + step * index for index in range(count)]
        for (key, _own_y, _opposite_y), offset in zip(ordered, offsets):
            result[key] = float(offset)
    return result



def assign_source_endpoint_offsets(
    endpoints: Iterable[tuple[K, G, int]],
    *,
    max_offset: float = 6.0,
) -> dict[K, float]:
    """Order fan-out points from far/top to near/bottom.

    Each item is ``(edge_key, source_row_group, target_order)``.  The task
    order is deliberately used instead of pixel geometry so the endpoint order
    is rebuilt deterministically whenever the graph changes.  For a single
    local link the point sits at the bottom of the source row; with several
    links the farthest target gets the top point and the nearest gets the
    bottom point.
    """
    grouped: dict[G, list[tuple[K, int]]] = defaultdict(list)
    for key, group, target_order in endpoints:
        grouped[group].append((key, int(target_order)))

    result: dict[K, float] = {}
    limit = max(0.0, float(max_offset))
    for items in grouped.values():
        if not items:
            continue
        if len(items) == 1:
            result[items[0][0]] = limit
            continue
        # Larger target order means farther down the scenario.  Assign those
        # links first to the top of the endpoint band.
        ordered = sorted(items, key=lambda item: (-item[1], str(item[0])))
        step = (2.0 * limit) / (len(ordered) - 1) if limit else 0.0
        for index, (key, _target_order) in enumerate(ordered):
            result[key] = -limit + step * index
    return result


def assign_target_endpoint_positions(
    endpoints: Iterable[tuple[K, G, float, int]],
    *,
    max_offset: float = 6.0,
) -> dict[K, float]:
    """Rebuild incoming points globally for each target card.

    Each item is ``(edge_key, target_card_group, base_y, source_order)``.
    Existing input-row centres provide the available vertical slots, but the
    links are *reassigned* to those slots by source proximity: the nearest
    producer enters at the top and the farthest producer at the bottom.  This
    is the crucial global rerouting rule for stacked task cards.

    A small rank offset is added inside the slot band.  It gives a single local
    link the top edge of its entry row and makes duplicate base slots distinct.
    Consequently, when a new task/link appears, all incoming points for that
    target are rebuilt rather than preserving an obsolete earlier ordering.
    """
    grouped: dict[G, list[tuple[K, float, int]]] = defaultdict(list)
    for key, group, base_y, source_order in endpoints:
        grouped[group].append((key, float(base_y), int(source_order)))

    result: dict[K, float] = {}
    limit = max(0.0, float(max_offset))
    for items in grouped.values():
        if not items:
            continue
        # The current card layout supplies one slot per logical incoming edge.
        # Sorting the slots keeps them top-to-bottom even when the input list
        # itself was built in a different (semantic) order.
        slots = sorted(base_y for _key, base_y, _source_order in items)
        # Higher source order is closer to this downstream target in the normal
        # scenario direction, so it receives the first/top slot.
        ordered = sorted(
            items,
            key=lambda item: (-item[2], item[1], str(item[0])),
        )
        if len(ordered) == 1:
            key, _base_y, _source_order = ordered[0]
            result[key] = slots[0] - limit
            continue
        step = (2.0 * limit) / (len(ordered) - 1) if limit else 0.0
        for index, (key, _base_y, _source_order) in enumerate(ordered):
            result[key] = slots[index] + (-limit + step * index)
    return result


def assign_source_endpoint_positions_by_lane(
    endpoints: Iterable[tuple[K, G, float, int]],
    *,
    max_offset: float = 6.0,
) -> dict[K, float]:
    """Globally reorder every outgoing point of one producer by route lane.

    Each item is ``(edge_key, producer_card_group, base_y, lane)``.  Lower
    lane numbers are farther from the cards (outer routes).  All available
    output-row centres of the producer become a common pool of slots: outer
    routes receive the upper slots and inner/local routes the lower slots.

    This deliberately ignores the order in which outputs/edges were created.
    Without this global reassignment, a far route created after a local one can
    start below it and its long horizontal leg crosses the local route's
    vertical leg even though the two routes use different lanes.
    """
    grouped: dict[G, list[tuple[K, float, int]]] = defaultdict(list)
    for key, group, base_y, lane in endpoints:
        grouped[group].append((key, float(base_y), int(lane)))

    result: dict[K, float] = {}
    limit = max(0.0, float(max_offset))
    for items in grouped.values():
        if not items:
            continue
        slots = sorted(base_y for _key, base_y, _lane in items)
        # Outer lane (smaller lane number) leaves first/top.  The key is only a
        # deterministic tie-breaker; edges from one producer normally cannot
        # share a lane because their logical intervals overlap at the source.
        ordered = sorted(items, key=lambda item: (item[2], item[1], str(item[0])))
        if len(ordered) == 1:
            key, _base_y, _lane = ordered[0]
            result[key] = slots[0] + limit
            continue
        step = (2.0 * limit) / (len(ordered) - 1) if limit else 0.0
        for index, (key, _base_y, _lane) in enumerate(ordered):
            result[key] = slots[index] + (-limit + step * index)
    return result


def assign_target_endpoint_positions_by_lane(
    endpoints: Iterable[tuple[K, G, float, int]],
    *,
    max_offset: float = 6.0,
) -> dict[K, float]:
    """Globally reorder incoming points of one consumer by route lane.

    This mirrors :func:`assign_source_endpoint_positions_by_lane`: the
    innermost/local lane enters at the top, while outer routes enter lower.
    Thus a pair of nested routes has opposite endpoint order at source and
    target and cannot cross near either card merely because the semantic input
    or output rows were created in a different order.
    """
    grouped: dict[G, list[tuple[K, float, int]]] = defaultdict(list)
    for key, group, base_y, lane in endpoints:
        grouped[group].append((key, float(base_y), int(lane)))

    result: dict[K, float] = {}
    limit = max(0.0, float(max_offset))
    for items in grouped.values():
        if not items:
            continue
        slots = sorted(base_y for _key, base_y, _lane in items)
        # Inner lane (larger lane number) enters first/top; outer lane last/bottom.
        ordered = sorted(items, key=lambda item: (-item[2], item[1], str(item[0])))
        if len(ordered) == 1:
            key, _base_y, _lane = ordered[0]
            result[key] = slots[0] - limit
            continue
        step = (2.0 * limit) / (len(ordered) - 1) if limit else 0.0
        for index, (key, _base_y, _lane) in enumerate(ordered):
            result[key] = slots[index] + (-limit + step * index)
    return result

def lane_endpoint_preferences(
    lanes: Mapping[K, int],
    *,
    max_offset: float = 6.0,
) -> dict[K, float]:
    """Map route lanes to mirrored source endpoint preferences.

    Higher lane numbers are nearer the cards.  The nearest/local lane leaves
    from the bottom of its source row; the outermost used lane leaves from the
    top.  Target endpoints use the negated value, so a route that starts at the
    bottom enters at the top, while a route that starts at the top enters at
    the bottom.  This ordering makes nested orthogonal routes much less likely
    to cross at the cards.
    """
    if not lanes:
        return {}
    limit = max(0.0, float(max_offset))
    values = [int(lane) for lane in lanes.values()]
    inner = max(values)
    outer = min(values)
    if limit == 0.0:
        return {key: 0.0 for key in lanes}
    if inner == outer:
        return {key: limit for key in lanes}
    span = float(inner - outer)
    return {
        key: -limit + (2.0 * limit * (int(lane) - outer) / span)
        for key, lane in lanes.items()
    }
