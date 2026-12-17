"""Measure dark strips on the visible edges of a PDF page."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from math import ceil, isfinite, sqrt
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    import pymupdf


_MM_PER_POINT = 25.4 / 72
_PIXELS_PER_MM = 12
_MAX_EDGE_PIXELS = 10_000
_MAX_CROP_PIXELS = 2_400_000
_SEARCH_DEPTH_MM = 20
_MEASUREMENT_DEPTH_MM = 40
_DARK_THRESHOLD = 80
_MIN_WIDTH_MM = 0.8
_MIN_LENGTH_MM = 6
_LONG_COVERAGE = 80
_MISSING_FRACTION = 1 - _LONG_COVERAGE / 100
_SHORT_GAP_MM = 0.8
_CONTACT_TOLERANCE_MM = 0.35
_MIN_CROSSING_EXTENSION_MM = 2
_ROUNDING_TOLERANCE = 1e-4


@dataclass(frozen=True)
class PdfEdgeStrip:
    kind: str
    side: str
    position: str
    width_mm: float
    length_mm: float
    edge_offset_mm: float
    start_mm: float
    coverage_percent: float


@dataclass(frozen=True)
class _Candidate:
    strip: PdfEdgeStrip
    runs: tuple[tuple[float, float], ...]

    @property
    def is_long(self) -> bool:
        return self.strip.coverage_percent + _ROUNDING_TOLERANCE >= _LONG_COVERAGE


def _runs(values: np.ndarray) -> Iterator[tuple[int, int]]:
    import numpy as np

    boundaries = np.flatnonzero(np.diff(values, prepend=False, append=False))
    for start, stop in boundaries.reshape(-1, 2):
        yield int(start), int(stop)


def _edge_pixels(
    display: pymupdf.DisplayList, rect: pymupdf.Rect, side: str, scale: float,
) -> np.ndarray:
    import numpy as np
    import pymupdf

    if side in ("top", "bottom"):
        depth = min(_MEASUREMENT_DEPTH_MM / _MM_PER_POINT, rect.height / 2)
        y = rect.y0 if side == "top" else rect.y1 - depth
        clip = pymupdf.Rect(rect.x0, y, rect.x1, y + depth)
    else:
        depth = min(_MEASUREMENT_DEPTH_MM / _MM_PER_POINT, rect.width / 2)
        x = rect.x0 if side == "left" else rect.x1 - depth
        clip = pymupdf.Rect(x, rect.y0, x + depth, rect.y1)

    # Align to the clip grid: view coordinates include CropBox and PDF rotation.
    matrix = pymupdf.Matrix(scale, 0, 0, scale, -clip.x0 * scale, -clip.y0 * scale)
    raster = display.get_pixmap(matrix=matrix, colorspace=pymupdf.csGRAY, alpha=False, clip=clip)
    pixels = np.frombuffer(raster.samples_mv, dtype=np.uint8).reshape(raster.height, raster.stride)
    dark = pixels[:, :raster.width] <= _DARK_THRESHOLD
    if side == "bottom":
        return dark[::-1, :]
    if side == "right":
        return dark[:, ::-1].T
    return dark.T if side == "left" else dark


def _candidate(
    side: str, near: int, far: int, runs: list[tuple[int, int]],
    side_mm: float, pixels_per_mm: float,
) -> _Candidate | None:
    visible = tuple((start / pixels_per_mm, min(side_mm, stop / pixels_per_mm))
                    for start, stop in runs if start / pixels_per_mm < side_mm)
    if not visible:
        return None
    width = (far - near) / pixels_per_mm
    length = sum(stop - start for start, stop in visible)
    if length < max(_MIN_LENGTH_MM, 2 * width):
        return None
    result = PdfEdgeStrip("strip", side, "", width, length, near / pixels_per_mm, visible[0][0],
                          min(100.0, length / side_mm * 100))
    return _Candidate(result, visible)


def _strip_runs(dark: np.ndarray, occupied: np.ndarray, far: int, pixels_per_mm: float) -> list[tuple[int, int]]:
    import numpy as np

    visible = list(_runs(occupied))
    if len(visible) <= 1:
        return visible

    # A crossing stroke at a detached corner can fill the band for its own
    # thickness without continuing along it. Separate such strokes from actual
    # fragments by checking that the dark region goes farther inward than along
    # the edge. A joined corner belongs to the continuous run and survives.
    accepted = []
    minimum_extension = ceil(_MIN_CROSSING_EXTENSION_MM * pixels_per_mm)
    for start, stop in visible:
        extent = stop - start
        inward = max(extent + 1, minimum_extension)
        if far + inward <= dark.shape[0]:
            crosses = np.all(dark[far:far + inward, start:stop], axis=0)
            if 4 * np.count_nonzero(crosses) >= 3 * extent:
                continue
        accepted.append((start, stop))
    return accepted


def _aligned_groups(
    dark: np.ndarray, supported: np.ndarray, side: str, side_mm: float, pixels_per_mm: float,
) -> Iterator[_Candidate]:
    import numpy as np

    min_width = ceil(_MIN_WIDTH_MM * pixels_per_mm)
    for near, far in _runs(supported):
        if near / pixels_per_mm > _SEARCH_DEPTH_MM + _ROUNDING_TOLERANCE:
            break
        # A band cut by the inner raster boundary has no measurable thickness.
        if far - near < min_width or far == dark.shape[0]:
            continue
        # A visible column needs at least 75% of the band thickness. The sum of
        # visible columns represents coverage; a white gap adds no length.
        height = far - near
        occupied = np.count_nonzero(dark[near:far], axis=0) >= (3 * height + 3) // 4
        visible = _strip_runs(dark, occupied, far, pixels_per_mm)
        combined = _candidate(side, near, far, visible, side_mm, pixels_per_mm)
        if combined is not None and combined.is_long:
            yield combined
            continue

        fragments: list[tuple[int, int]] = []
        for start, stop in visible:
            if fragments and start - fragments[-1][1] > _SHORT_GAP_MM * pixels_per_mm:
                segment = _candidate(side, near, far, fragments, side_mm, pixels_per_mm)
                if segment is not None:
                    yield segment
                fragments = []
            fragments.append((start, stop))
        segment = _candidate(side, near, far, fragments, side_mm, pixels_per_mm)
        if segment is not None:
            yield segment


def _measure_cross_section(
    candidate: _Candidate, dark: np.ndarray, residual: np.ndarray, pixels_per_mm: float,
) -> _Candidate | None:
    import numpy as np

    strip = candidate.strip
    near = round(strip.edge_offset_mm * pixels_per_mm)
    far = near + round(strip.width_mm * pixels_per_mm)
    visible = np.zeros(dark.shape[1], dtype=bool)
    for start, stop in candidate.runs:
        visible[round(start * pixels_per_mm):ceil(stop * pixels_per_mm - _ROUNDING_TOLERANCE)] = True

    # Measure cross-sections along the established strip. Pixels reachable
    # without crossing white are part of the same strip at that position.
    outer = np.logical_and.accumulate(dark[:near][::-1], axis=0)
    inner = np.logical_and.accumulate(dark[far:], axis=0)
    outer &= visible & dark[near]
    inner &= visible & dark[far - 1]
    residual[:near][::-1][outer] = False
    residual[far:][inner] = False
    residual[near:far, visible] = False

    outside = np.count_nonzero(outer, axis=0)[visible]
    inside = np.count_nonzero(inner, axis=0)[visible]
    clipped = np.count_nonzero(inside == dark.shape[0] - far)
    if 2 * clipped >= len(inside):
        return None

    width = np.median((far - near) + outside + inside) / pixels_per_mm
    offset = np.median(near - outside) / pixels_per_mm
    return replace(candidate, strip=replace(strip, width_mm=float(width), edge_offset_mm=float(offset)))


def _short_rows(dark: np.ndarray, pixels_per_mm: float) -> np.ndarray:
    import numpy as np

    positions = np.arange(1, dark.shape[1] + 1, dtype=np.int32)
    since_white = positions - np.maximum.accumulate(np.where(dark, 0, positions), axis=1)
    return since_white.max(axis=1) >= ceil(_MIN_LENGTH_MM * pixels_per_mm)


def _short_core_rows(dark: np.ndarray, supported: np.ndarray, pixels_per_mm: float) -> np.ndarray:
    import numpy as np

    core = supported.copy()
    occupied = np.count_nonzero(dark, axis=1)
    for near, far in _runs(supported):
        counts = occupied[near:far]
        # A strip can be narrower along part of its length. Start from the
        # rows that see its full span, then measure their connected shoulders.
        core[near:far] = counts >= counts.max() - ceil(pixels_per_mm)
    return core


def _edge_candidates(
    dark: np.ndarray, side: str, side_mm: float, pixels_per_mm: float,
) -> list[_Candidate]:
    import numpy as np

    if not dark.size:
        return []
    # Find the wide projections before testing short runs. A thick perpendicular
    # strip ends inside this crop and can otherwise fill the depth projection.
    needed_pixels = side_mm * pixels_per_mm * (_LONG_COVERAGE - _ROUNDING_TOLERANCE) / 100
    long_rows = np.count_nonzero(dark, axis=1) >= needed_pixels
    residual = dark.copy()
    candidates = []
    for candidate in _aligned_groups(dark, long_rows, side, side_mm, pixels_per_mm):
        measured = _measure_cross_section(candidate, dark, residual, pixels_per_mm)
        if measured is not None:
            candidates.append(measured)

    short_rows = _short_rows(residual, pixels_per_mm)
    core = _short_core_rows(residual, short_rows, pixels_per_mm)
    if not np.array_equal(core, short_rows):
        short_source = residual.copy()
        for candidate in _aligned_groups(short_source, core, side, side_mm, pixels_per_mm):
            measured = _measure_cross_section(candidate, short_source, residual, pixels_per_mm)
            if measured is not None:
                candidates.append(measured)
        short_rows = _short_rows(residual, pixels_per_mm)
    candidates.extend(_aligned_groups(residual, short_rows, side, side_mm, pixels_per_mm))
    return candidates


_CORNERS = (
    ("top_left", "top", "left"), ("top_right", "top", "right"),
    ("bottom_left", "bottom", "left"), ("bottom_right", "bottom", "right"),
)


def _cross_span(strip: PdfEdgeStrip, width: float, height: float) -> tuple[float, float]:
    near, far = strip.edge_offset_mm, strip.edge_offset_mm + strip.width_mm
    if strip.side == "right":
        return width - far, width - near
    if strip.side == "bottom":
        return height - far, height - near
    return near, far


def _overlaps(runs: tuple[tuple[float, float], ...], span: tuple[float, float], margin: float) -> bool:
    low, high = span
    return any(stop + margin >= low and start - margin <= high for start, stop in runs)


def _corners_touch(horizontal: _Candidate, vertical: _Candidate, width: float, height: float) -> bool:
    return (_overlaps(horizontal.runs, _cross_span(vertical.strip, width, height), _CONTACT_TOLERANCE_MM)
            and _overlaps(vertical.runs, _cross_span(horizontal.strip, width, height), _CONTACT_TOLERANCE_MM))


def _matching_frame(
    by_side: dict[str, list[_Candidate]], joins: Callable[[_Candidate, _Candidate], bool],
) -> dict[str, _Candidate]:
    for top in by_side["top"]:
        left_choices = [left for left in by_side["left"] if joins(top, left)]
        right_choices = [right for right in by_side["right"] if joins(top, right)]
        if not left_choices or not right_choices:
            continue
        for bottom in by_side["bottom"]:
            left = next((candidate for candidate in left_choices if joins(bottom, candidate)), None)
            right = next((candidate for candidate in right_choices if joins(bottom, candidate)), None)
            if left is not None and right is not None:
                return {"top": top, "right": right, "bottom": bottom, "left": left}
    return {}


def _unbroken(candidate: _Candidate) -> bool:
    return all(next_start - stop <= _CONTACT_TOLERANCE_MM
               for (_, stop), (next_start, _) in zip(candidate.runs, candidate.runs[1:]))


def _frame_members(
    by_side: dict[str, list[_Candidate]], width: float, height: float,
) -> tuple[dict[str, _Candidate], str]:
    long = {side: sorted((item for item in candidates if item.is_long), key=lambda item: item.strip.edge_offset_mm)
            for side, candidates in by_side.items()}
    if not all(long.values()):
        return {}, ""

    continuous = {side: [candidate for candidate in candidates if _unbroken(candidate)]
                  for side, candidates in long.items()}
    members = _matching_frame(continuous, lambda across, upright: _corners_touch(across, upright, width, height))
    if members:
        return members, "closed_frame"

    def near_corner(across: _Candidate, upright: _Candidate) -> bool:
        # Erasure can reach a corner. An extrapolated end can miss its
        # intersection by at most the unoccupied fraction of the full side.
        return (_overlaps(across.runs, _cross_span(upright.strip, width, height), width * _MISSING_FRACTION)
                and _overlaps(upright.runs, _cross_span(across.strip, width, height), height * _MISSING_FRACTION))

    members = _matching_frame(long, near_corner)
    return (members, "interrupted_frame") if members else ({}, "")


def _classify(
    by_side: dict[str, list[_Candidate]], width: float, height: float,
) -> list[PdfEdgeStrip]:
    members, frame_kind = _frame_members(by_side, width, height)
    assigned = {member: (frame_kind, "") for member in members.values()}
    for position, horizontal, vertical in _CORNERS:
        for across in by_side[horizontal]:
            if across.is_long or across in assigned:
                continue
            for upright in by_side[vertical]:
                if not upright.is_long and upright not in assigned and _corners_touch(across, upright, width, height):
                    assigned[across] = assigned[upright] = ("corner", position)
                    break

    results = []
    for candidates in by_side.values():
        for candidate in sorted(candidates, key=lambda item: (item.strip.edge_offset_mm, item.strip.start_mm)):
            kind, position = assigned.get(candidate, ("strip", ""))
            results.append(replace(candidate.strip, kind=kind, position=position))
    return results


def detect_page_edge_strips(page: pymupdf.Page, check_cancelled: Callable[[], None]) -> list[PdfEdgeStrip]:
    """Measure and classify strips, with lengths relative to the visible page."""
    rect = page.rect
    width, height = rect.width * _MM_PER_POINT, rect.height * _MM_PER_POINT
    if not all(isfinite(dimension) and dimension > 0 for dimension in (width, height)):
        raise ValueError("Sichtbare Seitengröße ungültig")

    longest_side = max(width, height)
    pixels_per_mm = min(
        _PIXELS_PER_MM, _MAX_EDGE_PIXELS / longest_side,
        sqrt(_MAX_CROP_PIXELS / longest_side / _MEASUREMENT_DEPTH_MM),
    )
    display = page.get_displaylist(annots=True)
    by_side = {}
    for side in ("top", "right", "bottom", "left"):
        check_cancelled()
        dark = _edge_pixels(display, rect, side, pixels_per_mm * _MM_PER_POINT)
        side_mm = width if side in ("top", "bottom") else height
        by_side[side] = _edge_candidates(dark, side, side_mm, pixels_per_mm)
    check_cancelled()
    return _classify(by_side, width, height)
