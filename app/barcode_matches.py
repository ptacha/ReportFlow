from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from math import hypot, isfinite
from typing import Any

from .pdf_barcode_options import DAMAGED_BARCODE_LABEL


_Point = tuple[float, float]
_Position = tuple[_Point, _Point, _Point, _Point]
_PointProjection = Callable[[float, float], _Point]
_POSITION_CORNERS = ("top_left", "top_right", "bottom_right", "bottom_left")
_MAX_THIN_STRIP_POINTS = 2.0
_MAX_STRIP_GAP_POINTS = 0.75
_PROJECTION_ROUNDING_POINTS = 0.1


def _page_position(barcode: Any, project: _PointProjection) -> _Position | None:
    position = getattr(barcode, "position", None)
    if position is None:
        return None
    try:
        corners = [getattr(position, name) for name in _POSITION_CORNERS]
        points = [(float(corner.x), float(corner.y)) for corner in corners]
    except (AttributeError, TypeError, ValueError):
        return None
    top_left, top_right, bottom_right, bottom_left = (project(x, y) for x, y in points)
    projected = top_left, top_right, bottom_right, bottom_left
    if not all(isfinite(coordinate) for point in projected for coordinate in point):
        return None
    return projected


def _reading_axis(position: _Position) -> _Point:
    top_left, top_right, bottom_right, bottom_left = position
    x = top_right[0] - top_left[0] + bottom_right[0] - bottom_left[0]
    y = top_right[1] - top_left[1] + bottom_right[1] - bottom_left[1]
    length = hypot(x, y)
    return (x / length, y / length) if length else (1.0, 0.0)


def _projection_overlap(first: _Position, second: _Position, axis: _Point) -> tuple[float, float]:
    x, y = axis
    first_points = [px * x + py * y for px, py in first]
    second_points = [px * x + py * y for px, py in second]
    first_start, first_end = min(first_points), max(first_points)
    second_start, second_end = min(second_points), max(second_points)
    return (
        min(first_end, second_end) - max(first_start, second_start),
        min(first_end - first_start, second_end - second_start),
    )


def _same_location(first: _Position, second: _Position, *, linear: bool) -> bool:
    for x, y in (_reading_axis(first), _reading_axis(second)):
        along_overlap, along_span = _projection_overlap(first, second, (x, y))
        if along_overlap < along_span / 2:
            return False
        across_overlap, across_span = _projection_overlap(first, second, (-y, x))
        minimum_overlap = across_span / 2
        if linear and across_span <= _MAX_THIN_STRIP_POINTS:
            # ZXing can report only separated strips through one linear barcode.
            minimum_overlap = -_MAX_STRIP_GAP_POINTS
        elif linear and along_overlap >= 0.9 * along_span:
            # Corrected crops can shift the projected strip boundary by a fraction of a pixel.
            minimum_overlap -= _PROJECTION_ROUNDING_POINTS
        if across_overlap < minimum_overlap:
            return False
    return True


def _matched_location(
    position: _Position | None, known: Iterable[tuple[int, _Position | None]], used: set[int], *, linear: bool,
) -> int | None:
    unlocated = None
    for index, previous in known:
        if position is None or previous is None:
            if unlocated is None and index not in used:
                unlocated = index
        elif _same_location(position, previous, linear=linear):
            return index
    return unlocated


class BarcodeMatches:
    """Keep barcode occurrences in first-detection order across passes on one page."""

    def __init__(self, format_labels: Mapping[Any, str]):
        self._format_labels = format_labels
        self._locations: dict[tuple[str, str], list[_Position | None]] = {}
        self.results: list[dict[str, str]] = []

    def add(self, decoded: Iterable[Any], project: _PointProjection) -> None:
        """Add one decode pass, projecting its pixel positions into page coordinates."""
        used_locations: dict[tuple[str, str], set[int]] = {}
        for barcode in decoded:
            if not bool(getattr(barcode, "valid", True)):
                continue
            label = self._format_labels.get(getattr(barcode, "format", None))
            if not label:
                continue
            value = str(getattr(barcode, "text", "") or "")
            key = (label, value)
            position = _page_position(barcode, project)
            known = self._locations.setdefault(key, [])
            used = used_locations.setdefault(key, set())
            index = _matched_location(
                position, enumerate(known), used, linear=label in {"Code 39", "Code 128", DAMAGED_BARCODE_LABEL},
            )
            if index is None:
                index = len(known)
                known.append(position)
                self.results.append({"type": label, "value": value})
            elif known[index] is None:
                known[index] = position
            used.add(index)


@dataclass
class _DamagedOccurrence:
    position: _Position | None
    candidates: set[str] = field(default_factory=set)
    resolved: set[str] = field(default_factory=set)


class DamagedBarcodeMatches:
    """Keep distinct physical occurrences and combine direction evidence across scans."""

    def __init__(self) -> None:
        self._occurrences: list[_DamagedOccurrence] = []

    def __bool__(self) -> bool:
        return bool(self._occurrences)

    @property
    def has_unresolved(self) -> bool:
        return any(len(match.resolved) != 1 for match in self._occurrences)

    @property
    def results(self) -> list[dict[str, str]]:
        results = []
        for match in self._occurrences:
            if len(match.resolved) == 1:
                results.append({"type": DAMAGED_BARCODE_LABEL, "value": next(iter(match.resolved))})
            else:
                results.append({
                    "type": DAMAGED_BARCODE_LABEL,
                    "value": "",
                    "orientation_candidates": " / ".join(sorted(match.candidates)),
                })
        return results

    def add(self, decoded: Iterable[Any], project: _PointProjection) -> None:
        used: set[int] = set()
        for barcode in decoded:
            if not bool(getattr(barcode, "valid", True)):
                continue
            value = str(getattr(barcode, "text", "") or "")
            candidates = set(getattr(barcode, "candidate_values", ()))
            if value:
                candidates.add(value)
            if not candidates:
                continue

            position = _page_position(barcode, project)
            compatible = (
                (index, match.position) for index, match in enumerate(self._occurrences)
                if match.candidates & candidates
            )
            index = _matched_location(position, compatible, used, linear=True)
            if index is None:
                index = len(self._occurrences)
                self._occurrences.append(_DamagedOccurrence(position))
            occurrence = self._occurrences[index]
            if occurrence.position is None:
                occurrence.position = position
            occurrence.candidates.update(candidates)
            if value:
                occurrence.resolved.add(value)
            used.add(index)
