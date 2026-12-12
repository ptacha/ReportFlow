"""Streaming XLSX row layout using local Calibri 11 glyph metrics.

Each row is measured independently at its final column widths. This is not
Excel AutoFit: alternate viewer fonts and complex-script shaping can differ.
Unsupported/missing local fonts have a bounded estimate, never a download.
"""
from __future__ import annotations

import math
import re
import unicodedata
from functools import lru_cache
from typing import Any, Sequence

from .excel_font_metrics import FONT_SIZE_PT, POINTS_PER_PIXEL, get_font_metrics

EXCEL_MIN_COLUMN_WIDTH = 10.0
EXCEL_MAX_COLUMN_WIDTH = 75.0
EXCEL_MAX_ROW_HEIGHT = 409.0
EXCEL_MIN_ROW_HEIGHT = 15.0
EXCEL_ROW_PADDING = 1.5  # Two pixels for the entire row, not for each text line.

_LINE_BREAKS = re.compile(r'\r\n|[\n\r\u0085\u2028\u2029]')
_WORDS_AND_SPACES = re.compile(r'[ \t]+|[^ \t]+')


@lru_cache(maxsize=4096)
def _character_width_px(character: str, bold: bool = False) -> float:
    if character == '\t':
        return 4 * _character_width_px(' ', bold)
    category = unicodedata.category(character)
    if category in {'Mn', 'Me', 'Cf'}:
        return 0.0
    font = get_font_metrics(bold)
    advance = font.advance(character) if font else None
    if advance is not None:
        return advance / POINTS_PER_PIXEL
    # Only used for unavailable font/glyph metrics, not for normal Calibri text.
    if unicodedata.east_asian_width(character) in {'W', 'F'}:
        em = 1.0
    elif character in 'ilI.,:;!\'`| ':
        em = 0.25
    elif character in 'MWmw@%&ЖШЩЮФМжшщюфм':
        em = 0.85
    elif character.isupper():
        em = 0.60
    else:
        em = 0.51
    return em * FONT_SIZE_PT / POINTS_PER_PIXEL * (1.04 if bold else 1.0)


@lru_cache(maxsize=1)
def _maximum_digit_width_px() -> int:
    # Open XML defines column width in the Normal font, also for bold cells.
    return max(1, math.floor(max(_character_width_px(c) for c in '0123456789') + 0.5))


def _line_width_px(text: str, *, bold: bool = False) -> float:
    return sum(_character_width_px(character, bold) for character in text)


@lru_cache(maxsize=4096)
def _short_token_width_px(token: str, bold: bool) -> float:
    return _line_width_px(token, bold=bold)


def _token_width_px(token: str, bold: bool) -> float:
    # Do not retain full cells, paths or long paragraphs in a cache.
    if len(token) <= 64:
        return _short_token_width_px(token, bold)
    return _line_width_px(token, bold=bold)


def text_width_units(text: str, *, bold: bool = False) -> float:
    return max((_line_width_px(line, bold=bold) for line in _LINE_BREAKS.split(text)), default=0.0) / _maximum_digit_width_px()


def fitted_column_width(measured_width: float) -> float:
    """Preserve the 10..75 column policy and modest horizontal cell margins."""
    return min(EXCEL_MAX_COLUMN_WIDTH, max(EXCEL_MIN_COLUMN_WIDTH, math.ceil(measured_width * 1.08 + 2.0)))


def column_text_width_px(column_width: float) -> float:
    """Open XML width-to-pixels conversion, less the five pixel cell padding."""
    if not math.isfinite(column_width) or column_width <= 0:
        raise ValueError('Spaltenbreite muss eine positive endliche Zahl sein')
    digit_width = _maximum_digit_width_px()
    pixels = math.floor((256 * column_width + math.floor(128 / digit_width)) / 256 * digit_width)
    return max(1.0, pixels - 5.0)


def wrapped_line_count(text: str, column_width: float, *, bold: bool = False) -> int:
    """Wrap at measured word boundaries while preserving whitespace layout.

    Spaces between words are consumed by a soft break. Leading indentation,
    trailing whitespace and explicit newlines remain meaningful. The stored
    text is never stripped, replaced or truncated by this measurement function.
    """
    capacity = column_text_width_px(column_width)
    lines = 0
    for paragraph in _LINE_BREAKS.split(text):
        lines += 1
        used = 0.0
        pending_spaces = 0.0
        trailing_spaces = ""
        for match in _WORDS_AND_SPACES.finditer(paragraph):
            token = match.group(0)
            width = _token_width_px(token, bold)
            if token[0] in ' \t':
                pending_spaces += width
                trailing_spaces = token
                continue
            trailing_spaces = ""
            if used + pending_spaces + width <= capacity + 1e-9:
                used += pending_spaces + width
                pending_spaces = 0.0
                continue
            if used:
                lines += 1
                used = 0.0
                pending_spaces = 0.0  # The break replaces inter-word whitespace.
            # Leading indentation belongs to the first explicit line. It is
            # discarded only after a soft break, never by modifying cell text.
            used = min(pending_spaces, capacity)
            pending_spaces = 0.0
            for character in token:
                char_width = _character_width_px(character, bold)
                if used and used + char_width > capacity + 1e-9:
                    lines += 1
                    used = 0.0
                used += char_width
        # Wrapped trailing whitespace is part of Excel's centered text block.
        # Ignoring it can move the visible first line outside a too-short row.
        for character in trailing_spaces:
            char_width = _character_width_px(character, bold)
            if used and used + char_width > capacity + 1e-9:
                lines += 1
                used = 0.0
            used += char_width
    return max(1, lines)


@lru_cache(maxsize=2)
def line_height_points(bold: bool = False) -> float:
    font = get_font_metrics(bold)
    height = font.line_height if font else 13.5
    return math.ceil(height / POINTS_PER_PIXEL - 1e-9) * POINTS_PER_PIXEL


def row_layout(values: Sequence[Any], widths: Sequence[float], *, bold: bool = False) -> tuple[float, list[int]]:
    """Return this row's height, not a running maximum from preceding rows."""
    if len(values) != len(widths):
        raise ValueError('Anzahl der Zellwerte und Spaltenbreiten stimmt nicht überein')
    line_height = line_height_points(bold)
    max_lines = 1
    limited_columns: list[int] = []
    for index, (value, width) in enumerate(zip(values, widths)):
        if not isinstance(value, str):
            continue
        lines = wrapped_line_count(value, width, bold=bold)
        max_lines = max(max_lines, lines)
        if lines * line_height + EXCEL_ROW_PADDING > EXCEL_MAX_ROW_HEIGHT:
            limited_columns.append(index)
    required_height = max(EXCEL_MIN_ROW_HEIGHT, max_lines * line_height + EXCEL_ROW_PADDING)
    return min(EXCEL_MAX_ROW_HEIGHT, required_height), limited_columns
