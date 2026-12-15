from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from math import ceil
from statistics import median
from typing import ClassVar

import numpy as np


DAMAGED_BARCODE_FORMAT = "damaged_code128"

# Code 39 encodes a character as nine alternating runs, with three wide runs.
# Each bit below records the width of one run, from the first bar to the last.
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-. $/+%"
_SYMBOLS = (
    0x034, 0x121, 0x061, 0x160, 0x031, 0x130, 0x070, 0x025, 0x124, 0x064,
    0x109, 0x049, 0x148, 0x019, 0x118, 0x058, 0x00D, 0x10C, 0x04C, 0x01C,
    0x103, 0x043, 0x142, 0x013, 0x112, 0x052, 0x007, 0x106, 0x046, 0x016,
    0x181, 0x0C1, 0x1C0, 0x091, 0x190, 0x0D0, 0x085, 0x184, 0x0C4, 0x0A8,
    0x0A2, 0x08A, 0x02A,
)
_CHARACTERS = dict(zip(_SYMBOLS, _ALPHABET, strict=True))
_STAR = 0x094
_BITS = tuple(1 << bit for bit in range(8, -1, -1))
_REVERSED_SYMBOLS = {int(f"{symbol:09b}"[::-1], 2): symbol for symbol in (*_SYMBOLS, _STAR)}
_SCAN_STEP = 3
_MIN_SAMPLES = 3
_DARK_THRESHOLD = 140
_QUIET_MODULES = 8
_WIDTH_MARGIN_MODULES = 0.125
_SHORT_STRIPE_MODULES = 12


@dataclass(frozen=True)
class _Point:
    x: int
    y: int


@dataclass(frozen=True)
class _Position:
    top_left: _Point
    top_right: _Point
    bottom_right: _Point
    bottom_left: _Point


@dataclass(frozen=True)
class DamagedBarcode:
    text: str
    position: _Position
    format: ClassVar[str] = DAMAGED_BARCODE_FORMAT


@dataclass(frozen=True)
class _LineMatch:
    text: str
    left: int
    right: int
    module: float


@dataclass
class _Stripe:
    line: _LineMatch
    top: int
    bottom: int
    last_left: int
    samples: int = 1

    def contains(self, other: _LineMatch) -> bool:
        overlap = min(self.line.right, other.right) - max(self.line.left, other.left)
        span = max(self.line.right - self.line.left, other.right - other.left)
        return self.line.text == other.text and overlap >= 0.8 * span

    def is_barcode(self, image: np.ndarray) -> bool:
        height = self.bottom - self.top + _SCAN_STEP
        if self.samples < _MIN_SAMPLES or height < 5 * self.line.module:
            return False
        return height >= _SHORT_STRIPE_MODULES * self.line.module or self._has_even_bar_heights(image)

    def _has_even_bar_heights(self, image: np.ndarray) -> bool:
        # A few scanlines through unrelated vertical rules can have valid widths.
        # Check how far their bar centers continue beyond the shared pattern.
        row = image[self.top, self.line.left:self.line.right] < _DARK_THRESHOLD
        edges = np.flatnonzero(np.diff(row, prepend=False, append=False))
        centers = self.line.left + (edges[::2] + edges[1::2] - 1) // 2
        padding = ceil(_SHORT_STRIPE_MODULES * self.line.module)
        drift = (self.last_left - self.line.left) / (self.bottom - self.top)

        above = np.arange(self.top - 1, max(-1, self.top - padding - 1), -1)
        below = np.arange(self.bottom + 1, min(image.shape[0], self.bottom + padding + 1))

        def extra_bar_lengths(rows: np.ndarray) -> np.ndarray:
            shifts = np.rint((rows - self.top) * drift).astype(np.intp)
            columns = np.clip(centers + shifts[:, None], 0, image.shape[1] - 1)
            dark = image[rows[:, None], columns] < _DARK_THRESHOLD
            return np.logical_and.accumulate(dark, axis=0).sum(axis=0)

        extensions = extra_bar_lengths(above) + extra_bar_lengths(below)
        return bool(np.ptp(extensions) <= max(3, 3 * self.line.module))


def _could_be_framed(patterns: list[int]) -> bool:
    has_start = int(patterns[0] == _STAR)
    has_stop = int(patterns[-1] == _STAR)
    if not (has_start or has_stop):
        return False
    # Treat a lone star or a pair with an empty body as framing, too.
    payload = patterns[has_start:len(patterns) - has_stop]
    return all(pattern in _CHARACTERS for pattern in payload)


def _read_widths(widths: np.ndarray) -> tuple[str, float] | None:
    runs = widths.tolist()
    symbols = [runs[start:start + 9] for start in range(0, len(runs), 10)]
    ordered = [sorted(symbol) for symbol in symbols]
    widest_narrow = max(symbol[5] for symbol in ordered)
    narrowest_wide = min(symbol[6] for symbol in ordered)
    # A common threshold must leave exactly three wide runs in every symbol.
    if widest_narrow >= narrowest_wide:
        return None

    narrow = float(median([run for symbol in ordered for run in symbol[:6]]))
    wide = float(median([run for symbol in ordered for run in symbol[6:]]))
    if not 1.65 * narrow <= wide <= 3.8 * narrow:
        return None

    separator = (narrow + wide) / 2
    # A threshold barely clearing a run also fits clusters of ordinary text strokes.
    margin = _WIDTH_MARGIN_MODULES * narrow
    if not widest_narrow + margin <= separator <= narrowest_wide - margin:
        return None
    if any(run > separator for run in runs[9::10]):
        return None
    if min(runs) < 0.45 * narrow or max(symbol[-1] for symbol in ordered) > 1.55 * wide:
        return None

    forward = [sum(bit for run, bit in zip(symbol, _BITS) if run > separator) for symbol in symbols]
    # Zero is neither a data symbol nor a framing mark.
    backward = [_REVERSED_SYMBOLS.get(pattern, 0) for pattern in reversed(forward)]
    # A reversed star looks like P. A reading with boundary P is ambiguous
    # if the opposite reading has a guard and a compatible body. If that
    # opposite body contains another star, it cannot be a framed Code 39.
    if _could_be_framed(forward) or _could_be_framed(backward):
        return None
    # When both readings are valid, use the raster's left-to-right or top-to-bottom order.
    for patterns in (forward, backward):
        if all(pattern in _CHARACTERS for pattern in patterns):
            return "".join(_CHARACTERS[pattern] for pattern in patterns), narrow
    return None


def _read_line(line: bytes) -> tuple[_LineMatch, ...]:
    dark = np.frombuffer(line, dtype=np.bool_)
    transitions = np.flatnonzero(np.diff(dark, prepend=False, append=False))
    if transitions.size < 10:
        return ()

    starts, ends = transitions[::2], transitions[1::2]
    bars = ends - starts
    gaps = starts[1:] - ends[:-1]
    separators = np.flatnonzero(gaps >= np.maximum(6, 4 * np.minimum(bars[:-1], bars[1:]))) + 1
    matches = []
    first = 0
    for stop in (*separators, len(starts)):
        run_count = 2 * (stop - first) - 1
        if run_count >= 9 and (run_count + 1) % 10 == 0:
            widths = np.diff(transitions[2 * first:2 * stop])
            decoded = _read_widths(widths)
            if decoded is not None:
                value, module = decoded
                left, right = int(starts[first]), int(ends[stop - 1])
                quiet_left = left - (int(ends[first - 1]) if first else 0)
                quiet_right = (int(starts[stop]) if stop < len(starts) else dark.size) - right
                if min(quiet_left, quiet_right) >= _QUIET_MODULES * module:
                    matches.append(_LineMatch(value, left, right, module))
        first = stop
    if matches or not separators.size or transitions.size % 10:
        return tuple(matches)

    # A thin bar next to a wide data space can split one isolated barcode.
    left, right = int(starts[0]), int(ends[-1])
    quiet = min(left, dark.size - right)
    if quiet < _QUIET_MODULES:
        return ()
    decoded = _read_widths(np.diff(transitions))
    if decoded is None:
        return ()
    value, module = decoded
    return (_LineMatch(value, left, right, module),) if quiet >= _QUIET_MODULES * module else ()


def _stripes(image: np.ndarray, check_cancelled: Callable[[], None] | None) -> Iterator[_Stripe]:
    read_line = lru_cache(maxsize=64)(_read_line)
    active: list[_Stripe] = []
    for y in range(0, image.shape[0], _SCAN_STEP):
        if check_cancelled is not None and y % (64 * _SCAN_STEP) == 0:
            check_cancelled()
        recent = []
        for stripe in active:
            if y - stripe.bottom <= 2 * _SCAN_STEP:
                recent.append(stripe)
            elif stripe.is_barcode(image):
                yield stripe
        active = recent

        for match in read_line((image[y] < _DARK_THRESHOLD).tobytes()):
            stripe = next((item for item in active if item.bottom != y and item.contains(match)), None)
            if stripe is None:
                active.append(_Stripe(match, y, y, match.left))
            else:
                stripe.bottom = y
                stripe.last_left = match.left
                stripe.samples += 1
    yield from (stripe for stripe in active if stripe.is_barcode(image))


def _position(stripe: _Stripe, transposed: bool) -> _Position:
    corners = (
        (stripe.line.left, stripe.top), (stripe.line.right, stripe.top),
        (stripe.line.right, stripe.bottom), (stripe.line.left, stripe.bottom),
    )
    if transposed:
        return _Position(*(_Point(y, x) for x, y in corners))
    return _Position(*(_Point(x, y) for x, y in corners))


def read_damaged_code128(
    image: np.ndarray, *, check_cancelled: Callable[[], None] | None = None,
) -> list[DamagedBarcode]:
    """Find repeated Code 39 scanlines with both framing marks absent."""
    return [
        DamagedBarcode(stripe.line.text, _position(stripe, transposed))
        for transposed, oriented in ((False, image), (True, image.T))
        for stripe in _stripes(oriented, check_cancelled)
    ]
