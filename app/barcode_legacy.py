from __future__ import annotations

from collections.abc import Callable, Iterator
from math import ceil

import numpy as np

from .barcode_damaged import (
    DamagedBarcode,
    _BITS,
    _CHARACTERS,
    _DARK_THRESHOLD,
    _LineMatch,
    _REVERSED_SYMBOLS,
    _Stripe,
    _could_be_framed,
    _position,
    _read_line,
)


_EDGE_ROW_DISTANCE = 6
_EDGE_COUNT_ROWS = 128
_MIN_BAND_HEIGHT = 32
_MIN_STABLE_EDGES = 48
_EDGES_PER_SYMBOL = 10
_SMALL_BAND_SPAN = 360
_CROP_MARGIN = 24
_SCAN_FRACTIONS = (0.25, 0.375, 0.5, 0.625, 0.75)
_MIN_AGREEING_ROWS = 3


def _stable_edge_counts(dark: np.ndarray, check_cancelled: Callable[[], None] | None) -> np.ndarray:
    row_count = dark.shape[0] - _EDGE_ROW_DISTANCE
    counts = np.empty(row_count, dtype=np.intp)
    for top in range(0, row_count, _EDGE_COUNT_ROWS):
        if check_cancelled is not None:
            check_cancelled()
        stop = min(top + _EDGE_COUNT_ROWS, row_count)
        edges = np.diff(dark[top:stop + _EDGE_ROW_DISTANCE], axis=1)
        counts[top:stop] = np.count_nonzero(edges[:-_EDGE_ROW_DISTANCE] & edges[_EDGE_ROW_DISTANCE:], axis=1)
    return counts


def _band_bounds(
    dark: np.ndarray, edge_counts: np.ndarray, min_edges: int,
) -> Iterator[tuple[int, int, int, int]]:
    changes = np.flatnonzero(np.diff(edge_counts >= min_edges, prepend=False, append=False))
    for top, stop in zip(changes[::2], changes[1::2], strict=True):
        bottom = stop + _EDGE_ROW_DISTANCE
        if bottom - top < _MIN_BAND_HEIGHT:
            continue
        middle = (top + stop) // 2
        stable_edges = np.diff(dark[middle]) & np.diff(dark[middle + _EDGE_ROW_DISTANCE])
        columns = np.flatnonzero(stable_edges)
        yield int(columns[0]), int(top), int(columns[-1] + 2), int(bottom)


def _read_pattern(transitions: np.ndarray) -> _LineMatch | None:
    if transitions.size < _EDGES_PER_SYMBOL or transitions.size % _EDGES_PER_SYMBOL:
        return None

    widths = np.diff(transitions)
    narrow, wide = np.percentile(widths, (50, 85))
    if not 1.65 * narrow <= wide <= 4 * narrow:
        return None

    wide_runs = widths > (narrow + wide) / 2
    symbol_runs = np.r_[wide_runs, False].reshape(-1, _EDGES_PER_SYMBOL)
    symbols = symbol_runs[:, :9]
    if np.any(symbol_runs[:, 9]) or np.any(symbols.sum(axis=1) != 3):
        return None

    forward = (symbols @ _BITS).tolist()
    backward = [_REVERSED_SYMBOLS.get(pattern, 0) for pattern in reversed(forward)]
    if _could_be_framed(forward) or _could_be_framed(backward):
        return None
    # The normalized widths map to standard Code 39 symbols, the same payload
    # that decoding the normalized row between two synthetic guards would yield.
    values = tuple(dict.fromkeys(
        "".join(_CHARACTERS[pattern] for pattern in reading)
        for reading in (forward, backward)
        if all(pattern in _CHARACTERS for pattern in reading)
    ))
    return _LineMatch(values, int(transitions[0]), int(transitions[-1]), float(narrow)) if values else None


def _read_band_row(row: np.ndarray, left: int) -> Iterator[_LineMatch]:
    transitions = np.flatnonzero(np.diff(row, prepend=False, append=False)) + left
    if transitions.size < _EDGES_PER_SYMBOL:
        return
    combined = _read_pattern(transitions)
    if combined is not None:
        yield combined
        return

    widths = np.diff(transitions)
    # A stable band may contain more than one barcode at the same height.
    cuts = np.flatnonzero(widths[1::2] > 4 * np.median(widths)) + 1
    if not cuts.size:
        return
    first = 0
    for stop in (*cuts, transitions.size // 2):
        match = _read_pattern(transitions[2 * first:2 * stop])
        if match is not None:
            yield match
        first = stop


def _vote_on_band(
    dark: np.ndarray, bounds: tuple[int, int, int, int], *, short_only: bool,
) -> Iterator[_Stripe]:
    left, top, right, bottom = bounds
    left = max(0, left - _CROP_MARGIN)
    right = min(dark.shape[1], right + _CROP_MARGIN)
    stripes: list[_Stripe] = []
    for fraction in _SCAN_FRACTIONS:
        y = top + round((bottom - top - 1) * fraction)
        strict_matches = None
        for match in _read_band_row(dark[y, left:right], left):
            short = len(match.candidate_values[0]) * _EDGES_PER_SYMBOL < _MIN_STABLE_EDGES
            if short_only and not short:
                continue
            if short:
                # Similar clusters of strokes occur in text. Require strict
                # widths and quiet zones on the complete, uncropped scanline
                # so any short payload, including one symbol, can qualify.
                if strict_matches is None:
                    strict_matches = _read_line(dark[y].tobytes())
                if not any(
                    line.left == match.left and line.right == match.right
                    and line.candidate_values == match.candidate_values
                    for line in strict_matches
                ):
                    continue
            stripe = next((item for item in stripes if item.bottom != y and item.contains(match)), None)
            if stripe is None:
                stripes.append(_Stripe(match, y, y, match.left))
            else:
                stripe.bottom = y
                stripe.last_left = match.left
                stripe.samples += 1

    yield from (stripe for stripe in stripes if stripe.samples >= _MIN_AGREEING_ROWS)


def _band_detection(
    stripe: _Stripe, image: np.ndarray, *, transposed: bool, dark_threshold: int,
) -> DamagedBarcode:
    if len(stripe.line.candidate_values) > 1:
        return stripe.detection(image, transposed=transposed, dark_threshold=dark_threshold)

    _, above, below = stripe._bar_extensions(image, ceil(16 * stripe.line.module), dark_threshold)
    top = stripe.top - int(np.median(above))
    bottom = stripe.bottom + int(np.median(below))
    return DamagedBarcode(
        stripe.line.candidate_values[0], _position(stripe.line, top, bottom, transposed), stripe.line.candidate_values,
    )


def read_legacy_damaged_bands(
    image: np.ndarray, *, check_cancelled: Callable[[], None] | None = None, dark_threshold: int = _DARK_THRESHOLD,
) -> tuple[list[DamagedBarcode], bool]:
    """Read both directions from stable bands and report whether any band is small."""
    if check_cancelled is not None:
        check_cancelled()
    dark = image < dark_threshold
    detections = []
    small_band = False
    for transposed, oriented_dark, oriented_image in ((False, dark, image), (True, dark.T, image.T)):
        if oriented_dark.shape[0] < _MIN_BAND_HEIGHT or oriented_dark.shape[1] <= _EDGES_PER_SYMBOL:
            continue
        edge_counts = _stable_edge_counts(oriented_dark, check_cancelled)
        for min_edges in (_MIN_STABLE_EDGES, _EDGES_PER_SYMBOL):
            short_only = min_edges < _MIN_STABLE_EDGES
            for bounds in _band_bounds(oriented_dark, edge_counts, min_edges):
                if check_cancelled is not None:
                    check_cancelled()
                left, _top, right, _bottom = bounds
                narrow_band = right - left < _SMALL_BAND_SPAN
                if not short_only:
                    small_band = small_band or narrow_band
                for stripe in _vote_on_band(oriented_dark, bounds, short_only=short_only):
                    # The relaxed edge count alone also accepts some text bands.
                    small_band = small_band or narrow_band
                    detections.append(_band_detection(
                        stripe, oriented_image, transposed=transposed, dark_threshold=dark_threshold,
                    ))
    return list(dict.fromkeys(detections)), small_band
