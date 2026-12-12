from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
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
_BITS = 1 << np.arange(8, -1, -1)
_SCAN_STEP = 3
_MIN_SAMPLES = 3
_DARK_THRESHOLD = 140
_QUIET_MODULES = 4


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
    samples: int = 1

    def contains(self, other: _LineMatch) -> bool:
        overlap = min(self.line.right, other.right) - max(self.line.left, other.left)
        span = max(self.line.right - self.line.left, other.right - other.left)
        return self.line.text == other.text and overlap >= 0.8 * span

    def is_barcode(self) -> bool:
        height = self.bottom - self.top + _SCAN_STEP
        return self.samples >= _MIN_SAMPLES and height >= 5 * self.line.module


def _could_be_framed(patterns: np.ndarray) -> bool:
    has_start = int(patterns[0] == _STAR)
    has_stop = int(patterns[-1] == _STAR)
    if not (has_start or has_stop):
        return False
    # Treat a lone star or a pair with an empty body as framing, too.
    payload = patterns[has_start:len(patterns) - has_stop]
    return all(pattern in _CHARACTERS for pattern in payload)


def _read_widths(widths: np.ndarray) -> tuple[str, float] | None:
    symbols = np.lib.stride_tricks.sliding_window_view(widths, 9)[::10]
    ordered = np.sort(symbols, axis=1)
    narrow = float(np.median(ordered[:, :6]))
    wide = float(np.median(ordered[:, 6:]))
    if not 1.65 * narrow <= wide <= 3.8 * narrow:
        return None

    separator = (narrow + wide) / 2
    wide_runs = symbols > separator
    if np.any(wide_runs.sum(axis=1) != 3) or np.any(widths[9::10] > separator):
        return None
    if np.any(widths < 0.45 * narrow) or np.any(ordered[:, 6:] > 1.55 * wide):
        return None

    forward = wide_runs @ _BITS
    backward = wide_runs[::-1, ::-1] @ _BITS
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
    return tuple(matches)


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
            elif stripe.is_barcode():
                yield stripe
        active = recent

        for match in read_line((image[y] < _DARK_THRESHOLD).tobytes()):
            stripe = next((item for item in active if item.bottom != y and item.contains(match)), None)
            if stripe is None:
                active.append(_Stripe(match, y, y))
            else:
                stripe.bottom = y
                stripe.samples += 1
    yield from (stripe for stripe in active if stripe.is_barcode())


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
