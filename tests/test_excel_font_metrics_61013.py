from __future__ import annotations

import math
import struct

import pytest

from app import excel_font_metrics as fonts
from app import excel_layout as layout


def synthetic_font(path, *, format=4, range_offsets=False):
    """A metrics-only test fixture, not a redistributable font or font outlines."""
    if format == 12:
        cmap_subtable = struct.pack('>HHIII', 12, 0, 40, 0, 2)
        cmap_subtable += struct.pack('>IIIIII', 65, 67, 1, 0x1f600, 0x1f600, 3)
    else:
        length = 38 if range_offsets else 32
        cmap_subtable = struct.pack('>HHHHHHH', 4, length, 0, 4, 4, 1, 0)
        cmap_subtable += struct.pack('>HHHHHhhHH', 67, 65535, 0, 65, 65535,
            0 if range_offsets else -64, 1, 4 if range_offsets else 0, 0)
        if range_offsets:
            cmap_subtable += struct.pack('>HHH', 1, 0, 3)
    cmap = struct.pack('>HHHHI', 0, 1, 3, 10 if format == 12 else 1, 12) + cmap_subtable
    head = bytearray(54)
    struct.pack_into('>H', head, 18, 1000)
    hhea = bytearray(36)
    struct.pack_into('>hhh', hhea, 4, 800, -200, 100)
    struct.pack_into('>H', hhea, 34, 3)
    maxp = struct.pack('>IH', 0x10000, 4)
    hmtx = struct.pack('>HhHhHhh', 500, 0, 400, 0, 700, 0, 0)
    tables = [(b'head', head), (b'hhea', hhea), (b'maxp', maxp), (b'hmtx', hmtx), (b'cmap', cmap)]
    directory = bytearray(struct.pack('>IHHHH', 0x10000, len(tables), 0, 0, 0))
    offset = 12 + 16 * len(tables)
    payload = bytearray()
    for tag, data in tables:
        directory.extend(struct.pack('>4sIII', tag, 0, offset, len(data)))
        payload.extend(data)
        offset += len(data)
    path.write_bytes(directory + payload)
    return path


@pytest.mark.parametrize('fmt', [4, 12])
def test_reader_uses_unicode_glyph_mapping_and_repeated_last_advance(tmp_path, fmt):
    font = fonts.read_font_metrics(synthetic_font(tmp_path / 'metrics.ttf', format=fmt), 'Test')
    assert font.advance('A') == pytest.approx(4.4)
    assert font.advance('B') == pytest.approx(7.7)
    assert font.advance('C') == pytest.approx(7.7)
    assert font.advance('Z') is None
    assert font.line_height == pytest.approx(12.1)
    assert font.advance('\U0001f600') == (pytest.approx(7.7) if fmt == 12 else None)


def test_format_4_glyph_id_array_and_missing_glyph(tmp_path):
    font = fonts.read_font_metrics(synthetic_font(tmp_path / 'metrics.ttf', range_offsets=True), 'Test')
    assert font.advance('A') == pytest.approx(4.4)
    assert font.advance('B') is None
    assert font.advance('C') == pytest.approx(7.7)


@pytest.mark.parametrize('data', [b'', b'not a font', b'ttcf' + bytes(100), b'\x00\x01\x00\x00\xff\xff' + bytes(20)])
def test_invalid_font_fails_safely(tmp_path, data):
    path = tmp_path / 'bad.ttf'
    path.write_bytes(data)
    with pytest.raises((ValueError, KeyError, struct.error)):
        fonts.read_font_metrics(path, 'Invalid')


def test_oversized_font_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(fonts, 'MAX_FONT_BYTES', 12)
    path = tmp_path / 'large.ttf'
    path.write_bytes(bytes(20))
    with pytest.raises(ValueError):
        fonts.read_font_metrics(path, 'Invalid')


def test_unreadable_font_uses_next_candidate(tmp_path, monkeypatch):
    bad = tmp_path / 'bad.ttf'
    bad.write_bytes(b'not a font')
    good = synthetic_font(tmp_path / 'good.ttf')
    monkeypatch.setattr(fonts, '_font_candidates', lambda bold: [(bad, 'Bad'), (good, 'Good')])
    logged = []
    monkeypatch.setattr(fonts, 'log_ignored_exception', lambda *args: logged.append(args))
    fonts.get_font_metrics.cache_clear()
    try:
        assert fonts.get_font_metrics().name == 'Good'
        assert len(logged) == 1
    finally:
        fonts.get_font_metrics.cache_clear()


def clear_geometry_caches():
    layout._character_width_px.cache_clear()
    layout._maximum_digit_width_px.cache_clear()
    layout._short_token_width_px.cache_clear()
    layout.line_height_points.cache_clear()


def test_missing_fonts_keep_export_possible_without_download(monkeypatch):
    monkeypatch.setattr(layout, 'get_font_metrics', lambda bold=False: None)
    clear_geometry_caches()
    try:
        assert layout.row_layout(['a'], [75]) == (15.0, [])
        height, limited = layout.row_layout(['a\nb\nc'], [75])
        assert height == 42 and limited == []
        assert layout.text_width_units('W' * 10) > layout.text_width_units('i' * 10)
    finally:
        clear_geometry_caches()


def test_local_font_metrics_match_independent_font_engine_when_available():
    available = next(((p, name) for p, name in fonts._font_candidates(False) if p.is_file()), None)
    if available is None:
        pytest.skip('No local Calibri/Carlito file for independent metrics test')
    pymupdf = pytest.importorskip('pymupdf')
    path, name = available
    font = fonts.read_font_metrics(path, name)
    independent = pymupdf.Font(fontfile=str(path))
    for char in 'aAZ0189MWil .,:;äößЖшяФ':
        assert font.advance(char) == pytest.approx(independent.glyph_advance(ord(char)) * 11, abs=0.001)
    # PyMuPDF exposes normalized ascender/descender values for text layout, not
    # the OpenType hhea ascent/descent/lineGap used by ReportFlow for Excel row
    # spacing. Comparing those values would reject valid Calibri installations
    # (for example, 13.4277 pt hhea line height vs. 11 pt normalized metrics).
    # The hhea line-height calculation itself is covered by the synthetic font
    # test above, which includes a non-zero lineGap and has an exact expectation.
    assert font.line_height > 0


def test_openxml_width_conversion_uses_normal_font_even_for_bold():
    digit = layout._maximum_digit_width_px()
    expected = math.floor((256 * 75 + math.floor(128 / digit)) / 256 * digit) - 5
    assert layout.column_text_width_px(75) == expected
    assert layout.wrapped_line_count('A' * 120, 75, bold=True) >= layout.wrapped_line_count('A' * 120, 75)


@pytest.mark.parametrize('width', [0, -1, float('inf'), float('nan')])
def test_invalid_column_width_rejected(width):
    with pytest.raises(ValueError):
        layout.column_text_width_px(width)


@pytest.mark.parametrize('tail', [' ', '  ', ' ' * 1000, '\t' * 50])
def test_trailing_whitespace_remains_part_of_centered_text_layout(tail):
    text = 'word ' * 60 + 'END'
    assert layout.wrapped_line_count(text + tail, 75) >= layout.wrapped_line_count(text, 75)
    assert layout.wrapped_line_count('a' + ' ' * 1000, 75) > 1


def test_blank_explicit_lines_are_not_removed_with_whitespace():
    assert layout.wrapped_line_count('a  \n\n  b\n', 75) == 4
    assert layout.row_layout(['a  \n\n  b\n'], [75])[0] == 55.5


def test_exact_boundary_space_does_not_add_line_for_next_full_word(monkeypatch):
    # Unit-width font: ten columns minus five pixels = five visible characters.
    monkeypatch.setattr(layout, '_character_width_px', lambda char, bold=False: 1.0)
    monkeypatch.setattr(layout, '_maximum_digit_width_px', lambda: 1)
    layout._short_token_width_px.cache_clear()
    try:
        assert layout.wrapped_line_count('aaaaa bbbbb', 10) == 2
        assert layout.wrapped_line_count('aaaaa      bbbbb', 10) == 2
        assert layout.wrapped_line_count('aaaaa ', 10) == 2
    finally:
        layout._short_token_width_px.cache_clear()


def test_height_is_not_accumulated_after_tall_rows():
    short = layout.row_layout(['Text'], [75])
    tall = layout.row_layout(['line\n' * 15], [75])
    assert tall[0] > short[0]
    for _ in range(5):
        assert layout.row_layout(['Text'], [75]) == short
        assert layout.row_layout(['line\n' * 15], [75]) == tall


def test_height_depends_on_widest_cell_in_this_row_not_sum():
    assert layout.row_layout(['a\nb', 'c\nd\ne', 'short'], [75] * 3)[0] == 42


def test_proportional_letters_no_longer_use_blanket_width_multiplier():
    assert layout.row_layout(['i' * 100], [75])[0] == 15
    assert layout.row_layout(['W' * 100], [75])[0] > 15
    text = 'Detailed text for export with wrapped words ' * 20
    # The former coarse estimator allocated excessive height here. Real glyph advances need fewer lines.
    assert 100 <= layout.row_layout([text], [75])[0] <= 177


def test_cache_sizes_do_not_grow_with_number_of_exported_cells():
    for index in range(5000):
        layout.wrapped_line_count(f'row_{index}', 75)
    assert layout._short_token_width_px.cache_info().currsize <= 4096
    assert layout._character_width_px.cache_info().currsize <= 4096
