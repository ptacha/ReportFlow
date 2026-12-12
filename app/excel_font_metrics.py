"""Read only local OpenType metrics used by the fixed Calibri 11 export style.

No font outlines are rendered, bundled or downloaded. The small sfnt reader
supports Unicode cmap 4/12 and hmtx; unsupported fonts use an explicit fallback.
It needs no GUI, Excel process, native font library or additional dependency.
"""
from __future__ import annotations

import os
import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .core.diagnostics import log_ignored_exception

FONT_SIZE_PT = 11.0
POINTS_PER_PIXEL = 0.75  # Workbook geometry at 96 dpi, independent of screen DPI.
MAX_FONT_BYTES = 16 * 1024 * 1024


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from('>H', data, offset)[0]


def _i16(data: bytes, offset: int) -> int:
    return struct.unpack_from('>h', data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from('>I', data, offset)[0]


@dataclass(frozen=True)
class FontMetrics:
    name: str
    units_per_em: int
    line_units: int
    advances: tuple[int, ...]
    cmap: bytes
    cmap_format: int
    starts: tuple[int, ...]
    ends: tuple[int, ...]
    glyph_starts: tuple[int, ...] = ()

    def advance(self, character: str) -> float | None:
        """Glyph advance in points; None requests fallback for a missing glyph."""
        codepoint = ord(character)
        if self.cmap_format == 12:
            index = bisect_right(self.starts, codepoint) - 1
            if index < 0 or codepoint > self.ends[index]:
                return None
            glyph = self.glyph_starts[index] + codepoint - self.starts[index]
        else:
            index = bisect_left(self.ends, codepoint)
            if index >= len(self.ends) or codepoint < self.starts[index]:
                return None
            count = len(self.ends)
            delta = _i16(self.cmap, 16 + 4 * count + 2 * index)
            offset_pos = 16 + 6 * count + 2 * index
            offset = _u16(self.cmap, offset_pos)
            if offset:
                glyph_pos = offset_pos + offset + 2 * (codepoint - self.starts[index])
                if glyph_pos + 2 > len(self.cmap):
                    return None
                glyph = _u16(self.cmap, glyph_pos)
                if glyph:
                    glyph = (glyph + delta) & 0xffff
            else:
                glyph = (codepoint + delta) & 0xffff
        if not 0 < glyph < len(self.advances):
            return None
        return self.advances[glyph] * FONT_SIZE_PT / self.units_per_em

    @property
    def line_height(self) -> float:
        return self.line_units * FONT_SIZE_PT / self.units_per_em


def read_font_metrics(path: Path, name: str) -> FontMetrics:
    """Read bounded, validated metrics from a standalone TrueType/OpenType file."""
    with path.open('rb') as stream:
        data = stream.read(MAX_FONT_BYTES + 1)
    if len(data) > MAX_FONT_BYTES or len(data) < 12 or data[:4] not in (b'\x00\x01\x00\x00', b'OTTO', b'true'):
        raise ValueError('Nicht unterstützte lokale Schriftdatei')
    tables: dict[bytes, bytes] = {}
    count = _u16(data, 4)
    if count > 256 or 12 + 16 * count > len(data):
        raise ValueError('Ungültiges Schriftverzeichnis')
    for index in range(count):
        position = 12 + index * 16
        tag = data[position:position + 4]
        offset, size = struct.unpack_from('>II', data, position + 8)
        if offset + size > len(data):
            raise ValueError('Ungültige Schrifttabelle')
        if tag in (b'head', b'hhea', b'maxp', b'hmtx', b'cmap'):
            tables[tag] = data[offset:offset + size]
    head, hhea, maxp, hmtx, cmap = (tables[tag] for tag in (b'head', b'hhea', b'maxp', b'hmtx', b'cmap'))
    units = _u16(head, 18)
    ascent, descent, gap = struct.unpack_from('>hhh', hhea, 4)
    metric_count, glyph_count = _u16(hhea, 34), _u16(maxp, 4)
    if not 16 <= units <= 16384 or not 0 < metric_count <= glyph_count:
        raise ValueError('Ungültige Schriftmetriken')
    if len(hmtx) < 4 * metric_count + 2 * (glyph_count - metric_count):
        raise ValueError('Unvollständige Schriftmetriken')
    advances = tuple(_u16(hmtx, index * 4) for index in range(metric_count))
    advances += (advances[-1],) * (glyph_count - metric_count)
    line_units = ascent - descent + max(0, gap)
    if not units * 0.75 <= line_units <= units * 2.5:
        raise ValueError('Ungültige Schriftzeilenhöhe')
    candidates: list[tuple[int, int]] = []
    cmap_count = _u16(cmap, 2)
    if cmap_count > 256 or 4 + cmap_count * 8 > len(cmap):
        raise ValueError('Ungültige Zeichentabelle')
    for index in range(cmap_count):
        platform, encoding, offset = struct.unpack_from('>HHI', cmap, 4 + index * 8)
        if platform != 0 and (platform != 3 or encoding not in (1, 10)):
            continue
        fmt = _u16(cmap, offset)
        if fmt in (4, 12):
            candidates.append((fmt, offset))
    if not candidates:
        raise ValueError('Keine unterstützte Unicode-Zeichentabelle')
    fmt, offset = max(candidates)  # Prefer full Unicode cmap 12 over BMP cmap 4.
    length = _u32(cmap, offset + 4) if fmt == 12 else _u16(cmap, offset + 2)
    if offset + length > len(cmap):
        raise ValueError('Unvollständige Zeichentabelle')
    subtable = cmap[offset:offset + length]
    if fmt == 12:
        group_count = _u32(subtable, 12)
        if 16 + group_count * 12 > len(subtable):
            raise ValueError('Ungültige Unicode-Gruppen')
        groups = tuple(struct.unpack_from('>III', subtable, 16 + i * 12) for i in range(group_count))
        starts, ends, glyph_starts = (tuple(group[i] for group in groups) for i in range(3))
    else:
        segment_count = _u16(subtable, 6) // 2
        if not segment_count or 16 + segment_count * 8 > len(subtable):
            raise ValueError('Ungültige Unicode-Segmente')
        ends = tuple(_u16(subtable, 14 + 2 * i) for i in range(segment_count))
        starts = tuple(_u16(subtable, 16 + 2 * segment_count + 2 * i) for i in range(segment_count))
        glyph_starts = ()
    previous_end = -1
    for start, end in zip(starts, ends):
        if not previous_end < start <= end <= 0x10ffff:
            raise ValueError('Ungültige Unicode-Bereiche')
        previous_end = end
    return FontMetrics(name, units, line_units, advances, subtable, fmt, starts, ends, glyph_starts)


def _font_candidates(bold: bool) -> list[tuple[Path, str]]:
    filename = 'calibrib.ttf' if bold else 'calibri.ttf'
    result: list[tuple[Path, str]] = []
    if os.name == 'nt':
        windows = os.environ.get('WINDIR', r'C:\Windows')
        result.append((Path(windows) / 'Fonts' / filename, 'Calibri'))
        local = os.environ.get('LOCALAPPDATA')
        if local:
            result.append((Path(local) / 'Microsoft' / 'Windows' / 'Fonts' / filename, 'Calibri'))
    else:
        result.extend((Path(root) / filename, 'Calibri') for root in (
            '/Library/Fonts/Microsoft', '/Library/Fonts', '/usr/share/fonts/truetype/msttcorefonts',
        ))
        carlito = 'Carlito-Bold.ttf' if bold else 'Carlito-Regular.ttf'
        result.extend((Path(root) / carlito, 'Carlito') for root in (
            '/usr/share/fonts/truetype/crosextra', '/usr/share/fonts/truetype/carlito',
            '/usr/share/fonts/truetype/google-crosextra-carlito',
        ))
    return result


@lru_cache(maxsize=2)
def get_font_metrics(bold: bool = False) -> FontMetrics | None:
    for path, name in _font_candidates(bold):
        try:
            if path.is_file():
                return read_font_metrics(path, name)
        except (OSError, ValueError, KeyError, struct.error) as exc:
            log_ignored_exception('Lokale Schriftmetriken konnten nicht gelesen werden', exc)
    return None
