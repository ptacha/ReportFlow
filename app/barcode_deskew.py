from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import zip_longest
from math import atan2, ceil, cos, degrees, hypot, radians, sin, sqrt

import numpy as np


_PROBE_PIXEL_LIMIT = 1_500_000
_WINDOW_SIZE = 56
_WINDOW_STRIDE = 36
_CROP_PIXEL_LIMIT = 900_000
_TOTAL_PIXELS_LIMIT = 3_000_000


@dataclass(frozen=True)
class DeskewedBarcodeCrop:
    image: np.ndarray = field(repr=False, compare=False)
    bounds: tuple[int, int, int, int]
    angle: float
    scale: float

    def original_point(self, x: float, y: float) -> tuple[float, float]:
        """Map a point in the deskewed image back to the source raster."""
        height, width = self.image.shape
        left, top, right, bottom = self.bounds
        x = (x - (width - 1) / 2) / self.scale
        y = (y - (height - 1) / 2) / self.scale
        angle = radians(self.angle)
        return (
            (left + right - 1) / 2 + cos(angle) * x - sin(angle) * y,
            (top + bottom - 1) / 2 + sin(angle) * x + cos(angle) * y,
        )


@dataclass(frozen=True)
class _EdgeWindow:
    angle: float
    score: float
    vertical: bool


def _window_starts(length: int) -> list[int]:
    last = max(0, length - _WINDOW_SIZE)
    starts = list(range(0, last + 1, _WINDOW_STRIDE))
    if starts[-1] != last:
        starts.append(last)
    return starts


def _edge_window(
    dx: np.ndarray, dy: np.ndarray, strong: np.ndarray, *, wider_angles: bool = False,
) -> _EdgeWindow | None:
    count = int(np.count_nonzero(strong))
    if count < max(16, dx.size * 0.065):
        return None

    x = dx[strong].astype(np.int32)
    y = dy[strong].astype(np.int32)
    xx = float(np.sum(x * x))
    yy = float(np.sum(y * y))
    xy = float(np.sum(x * y))
    coherence = hypot(xx - yy, 2 * xy) / (xx + yy)
    if coherence < 0.55:
        return None

    direction = degrees(atan2(2 * xy, xx - yy)) / 2
    angle = (direction + 45) % 90 - 45
    if not wider_angles and not 4 <= abs(angle) <= 35:
        return None
    return _EdgeWindow(angle, count * coherence**2, abs(direction) > 45)


def _smooth_orientation_probe(image: np.ndarray, probe: np.ndarray, step: int) -> np.ndarray:
    if step > 1:
        adjacent = image[1::step, 1::step]
        height, width = adjacent.shape
        probe = (
            probe[:height, :width] + adjacent
            + image[1::step, ::step][:, :width] + image[::step, 1::step][:height, :]
        ) // 4

    # Smooth only the orientation probe to suppress fine scanner or display patterns.
    horizontal = np.pad(probe, ((0, 0), (1, 1)), mode="edge")
    probe = (horizontal[:, :-2] + 2 * probe + horizontal[:, 2:]) // 4
    vertical = np.pad(probe, ((1, 1), (0, 0)), mode="edge")
    return (vertical[:-2, :] + 2 * probe + vertical[2:, :]) // 4


def _skew_windows(
    image: np.ndarray, *, wider_angles: bool = False, smooth: bool = False,
) -> tuple[int, list[int], list[int], dict[tuple[int, int], _EdgeWindow]]:
    step = max(1, ceil(sqrt(image.size / _PROBE_PIXEL_LIMIT)))
    probe = image[::step, ::step].astype(np.int16)
    if smooth:
        probe = _smooth_orientation_probe(image, probe, step)
    dx = probe[1:-1, 2:] - probe[1:-1, :-2]
    dy = probe[2:, 1:-1] - probe[:-2, 1:-1]
    # Neighboring windows overlap, so classify gradient pixels just once.
    strong = (np.abs(dx) >= 20) | (np.abs(dy) >= 20)
    height, width = dx.shape
    x_starts = _window_starts(width)
    y_starts = _window_starts(height)
    windows = {}
    for row, y in enumerate(y_starts):
        for column, x in enumerate(x_starts):
            patch = np.s_[y:y + _WINDOW_SIZE, x:x + _WINDOW_SIZE]
            window = _edge_window(dx[patch], dy[patch], strong[patch], wider_angles=wider_angles)
            if window is not None:
                windows[row, column] = window
    return step, x_starts, y_starts, windows


def _candidate_regions(
    image: np.ndarray, *, wider_angles: bool = False, smooth: bool = False,
) -> list[tuple[float, float, tuple[int, int, int, int]]]:
    step, x_starts, y_starts, windows = _skew_windows(image, wider_angles=wider_angles, smooth=smooth)
    height, width = image.shape
    candidates = []
    for cell in sorted(windows, key=lambda item: windows[item].score, reverse=True):
        if cell not in windows:
            continue
        window = windows.pop(cell)
        members = [cell]
        score = window.score
        weighted_angle = window.angle * score
        for row, column in members:
            for dy, dx in ((-1, 0), (0, -1), (0, 1), (1, 0)):
                neighbor = (row + dy, column + dx)
                adjacent = windows.get(neighbor)
                if adjacent is None or adjacent.vertical != window.vertical or abs(adjacent.angle - window.angle) > 8:
                    continue
                members.append(neighbor)
                score += adjacent.score
                weighted_angle += adjacent.score * adjacent.angle
                del windows[neighbor]

        x_positions = [x_starts[column] for _, column in members]
        y_positions = [y_starts[row] for row, _ in members]
        long_margin = 56
        short_margin = 19
        margin_x, margin_y = (short_margin, long_margin) if window.vertical else (long_margin, short_margin)
        left = max(0, (min(x_positions) - margin_x) * step)
        top = max(0, (min(y_positions) - margin_y) * step)
        right = min(width, (max(x_positions) + _WINDOW_SIZE + margin_x + 1) * step)
        bottom = min(height, (max(y_positions) + _WINDOW_SIZE + margin_y + 1) * step)
        candidates.append((score, weighted_angle / score, (left, top, right, bottom)))
    return sorted(candidates, key=lambda item: item[0], reverse=True)


def _rotate_crop(
    image: np.ndarray, bounds: tuple[int, int, int, int], angle: float, remaining: int,
) -> DeskewedBarcodeCrop:
    left, top, right, bottom = bounds
    patch = image[top:bottom, left:right]
    height, width = patch.shape
    cosine, sine = cos(radians(angle)), sin(radians(angle))
    rotated_width = (width + 1) * abs(cosine) + (height + 1) * abs(sine)
    rotated_height = (height + 1) * abs(cosine) + (width + 1) * abs(sine)
    scale = min(2.0, sqrt(0.98 * min(remaining, _CROP_PIXEL_LIMIT) / (rotated_width * rotated_height)))
    new_width = max(1, ceil(rotated_width * scale))
    new_height = max(1, ceil(rotated_height * scale))
    delta_x = (np.arange(new_width, dtype=np.float32) - (new_width - 1) / 2) / scale
    result = np.full((new_height, new_width), 255, dtype=np.uint8)

    # Interpolate a few rows at a time so rotation uses bounded scratch memory.
    for first_row in range(0, new_height, 64):
        last_row = min(new_height, first_row + 64)
        delta_y = (np.arange(first_row, last_row, dtype=np.float32)[:, None] - (new_height - 1) / 2) / scale
        x = (width - 1) / 2 + cosine * delta_x - sine * delta_y
        y = (height - 1) / 2 + sine * delta_x + cosine * delta_y
        inside = (x >= 0) & (x <= width - 1) & (y >= 0) & (y <= height - 1)
        x = x[inside]
        y = y[inside]
        x0, y0 = x.astype(np.intp), y.astype(np.intp)
        x1, y1 = np.minimum(x0 + 1, width - 1), np.minimum(y0 + 1, height - 1)
        wx, wy = x - x0, y - y0
        above = (1 - wx) * patch[y0, x0] + wx * patch[y0, x1]
        below = (1 - wx) * patch[y1, x0] + wx * patch[y1, x1]
        output_rows = result[first_row:last_row]
        output_rows[inside] = np.rint((1 - wy) * above + wy * below).astype(np.uint8)

    return DeskewedBarcodeCrop(result, bounds, angle, scale)


def deskew_barcode_crop(image: np.ndarray, angle: float) -> DeskewedBarcodeCrop:
    """Correct a known skew angle in a newly rasterized crop."""
    height, width = image.shape
    return _rotate_crop(image, (0, 0, width, height), angle, _CROP_PIXEL_LIMIT)


def _deskew_regions(
    image: np.ndarray, *, wider_angles: bool = False, smooth: bool = False,
) -> Iterator[tuple[float, tuple[int, int, int, int]]]:
    regions = _candidate_regions(image, wider_angles=wider_angles, smooth=smooth)
    for index, (_, angle, bounds) in enumerate(regions):
        left, top, right, bottom = bounds
        area = (right - left) * (bottom - top)
        if index < 2 and image.size > _PROBE_PIXEL_LIMIT and area >= 225_000:
            # Refine broad hits from the subsampled page before allocating a rotated image.
            region = image[top:bottom, left:right]
            local = _candidate_regions(region, wider_angles=wider_angles, smooth=smooth)
            for _, local_angle, (x0, y0, x1, y1) in local[:3]:
                if (x1 - x0) * (y1 - y0) <= area / 2:
                    yield local_angle, (x0 + left, y0 + top, x1 + left, y1 + top)
        yield angle, bounds


def _rescue_regions(image: np.ndarray) -> Iterator[tuple[float, tuple[int, int, int, int]]]:
    raw = _deskew_regions(image, wider_angles=True)
    smoothed = _deskew_regions(image, wider_angles=True, smooth=True)
    seen = set()
    for pair in zip_longest(raw, smoothed):
        for region in pair:
            if region is None:
                continue
            angle, bounds = region
            key = round(angle), bounds
            if key not in seen:
                seen.add(key)
                yield region


def iter_deskewed_barcode_crops(
    image: np.ndarray, *, max_crops: int = 8, rescue: bool = False,
) -> Iterator[DeskewedBarcodeCrop]:
    """Find local patterns of parallel edges and retry them after correcting skew."""
    if min(image.shape) < 12 or max_crops < 1:
        return
    remaining = _TOTAL_PIXELS_LIMIT
    regions = _rescue_regions(image) if rescue else _deskew_regions(image)
    for index, (angle, bounds) in enumerate(regions, start=1):
        crop = _rotate_crop(image, bounds, angle, remaining)
        yield crop
        remaining -= crop.image.size
        if index == max_crops or remaining < 40_000:
            return
