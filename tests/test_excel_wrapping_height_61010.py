from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.excel_layout import (
    EXCEL_MAX_COLUMN_WIDTH, EXCEL_MAX_ROW_HEIGHT, fitted_column_width, row_layout, text_width_units,
    wrapped_line_count,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    data = tmp_path / 'data'
    paths = AppPaths(tmp_path, data, data / 'scenarios', data / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths,
        {'id': 'layout', 'name': 'Erste\nZweite\nDritte', 'steps': [], 'options': {}}, run_id='layout')
    try:
        yield instance
    finally:
        instance.close()


def export_frames(runner, frames, *, preview=False, rename=None):
    runner.preview_mode = preview
    runner.chunk_size = 127
    inputs, sheets = {}, []
    for index, frame in enumerate(frames):
        key = f'source_{index}'
        ref = runner._store().from_frame(frame, key)
        runner.values[key] = ref
        inputs[key] = key
        sheets.append({'input': key, 'sheet_name': f'Daten_{index}',
            'selected_columns': list(frame.columns), 'rename_columns': rename or {}})
    result = runner._excel_export({'id': 'export', 'type': 'excel_export', 'inputs': inputs,
        'output': 'result', 'settings': {'output_file_name': 'layout.xlsx', 'overwrite': True,
            'include_run_info': True, 'sheets': sheets}})
    return Path(result.result_file)


@pytest.mark.parametrize('text,count', [('', 1), ('abc', 1), ('a\nb', 2), ('a\r\nb', 2),
    ('a\rb', 2), ('a\n\nb', 3), ('\n', 2), ('a\n', 2), ('\na\n', 3),
    ('\r\n\r\n', 3), ('a\u2028b', 2)])
def test_explicit_line_breaks_and_empty_paragraphs(text, count):
    assert wrapped_line_count(text, 100) == count
    height, limited = row_layout([text], [100])
    assert height == count * 13.5 + 1.5
    assert limited == []


def test_word_boundaries_need_more_lines_than_simple_division():
    text = 'MMMMMM MMMMMM MMMMMM'
    assert math.ceil(text_width_units(text) / 21) == 2
    assert wrapped_line_count(text, 21) == 3


def test_unbroken_paths_and_wide_characters():
    assert wrapped_line_count('W' * 20, 12) == 4
    assert text_width_units('ШЩЖ') > text_width_units('111')
    assert text_width_units('漢字') > text_width_units('ii')
    path = 'D:\\Daten\\' + 'very_long_path_without_spaces_' * 25
    assert wrapped_line_count(path, 150) > 3
    assert wrapped_line_count('a' * 100, 20, bold=True) >= wrapped_line_count('a' * 100, 20)


def test_bounded_widths_and_invalid_inputs():
    assert fitted_column_width(0) == 10
    assert fitted_column_width(100_000) == 75
    with pytest.raises(ValueError):
        wrapped_line_count('abc', float('nan'))
    with pytest.raises(ValueError):
        row_layout(['a', 'b'], [10])


def test_height_is_maximum_across_columns_and_cap_is_reported():
    assert row_layout(['a', 'a\nb\nc', 17, None], [20] * 4) == (42.0, [])
    height, limited = row_layout(['z\n' * 40, 'ok', 'line\n' * 50], [100] * 3)
    assert height == EXCEL_MAX_ROW_HEIGHT == 409
    assert limited == [0, 2]


@pytest.mark.parametrize('preview', [False, True])
def test_real_export_assigns_heights_and_preserves_text_and_alignment(runner, preview):
    original = ['a\nb\nc', 'a\n\nb', 'a\r\nb\rc', 'a\n', '', None, '=1+1', 'Text ' * 200]
    frame = pd.DataFrame({'Text': original, 'Zahl': [1.5] * len(original)})
    path = export_frames(runner, [frame], preview=preview)
    book = import_openpyxl().load_workbook(path)
    try:
        sheet = book['Daten_0']
        assert sheet.row_dimensions[2].height == 42.0
        assert sheet.row_dimensions[3].height == 42.0
        assert sheet.row_dimensions[4].height == 42.0
        assert sheet.row_dimensions[5].height == 28.5
        assert sheet.row_dimensions[9].height > sheet.row_dimensions[8].height
        for row_number, source in enumerate(original, 2):
            expected = source.replace('\r\n', '\n').replace('\r', '\n') if isinstance(source, str) else source
            assert sheet.cell(row_number, 1).value == (None if expected == '' else expected)
            assert sheet.cell(row_number, 1).alignment.vertical == 'center'
            assert sheet.cell(row_number, 2).value == 1.5
            assert not sheet.cell(row_number, 2).alignment.wrap_text
        assert sheet['A8'].data_type == 's'
        assert sheet.freeze_panes == 'A2'
        assert sheet.auto_filter.ref == 'A1:B9'
        assert not sheet.merged_cells.ranges
        assert not sheet['A2'].alignment.shrink_to_fit
        assert not runner.warnings
    finally:
        book.close()


def test_all_rows_not_first_thousand_determine_width(runner):
    text = 'Last row with the full wide description ' * 30
    frame = pd.DataFrame({'ID': list(range(1001)), 'Text': ['x'] * 1000 + [text]})
    path = export_frames(runner, [frame])
    book = import_openpyxl().load_workbook(path)
    try:
        sheet = book['Daten_0']
        assert sheet.column_dimensions['B'].width == 75
        assert sheet.row_dimensions[1002].height > 15.0
        assert sheet['B1002'].value == text
        assert sheet.row_dimensions[129].height == 15.0
    finally:
        book.close()


def test_late_large_numeric_value_also_affects_width(runner):
    frame = pd.DataFrame({'N': [1] * 1000 + [98765432101234]})
    path = export_frames(runner, [frame])
    book = import_openpyxl().load_workbook(path)
    try:
        sheet = book['Daten_0']
        assert sheet.column_dimensions['A'].width >= 18
        assert sheet['A1002'].value == 98765432101234
        assert sheet['A1002'].data_type == 'n'
    finally:
        book.close()


def test_measurement_respects_native_date_display_format(runner):
    store = runner._store()
    table = store.new_name('dates')
    store.append_frame(table, pd.DataFrame({'D': [datetime(2026, 10, 3, 12, 15, 20)]}), create=True,
        logical_types={'D': 'datetime'}, display_formats={'D': '%d.%m.%Y um %H:%M:%S'})
    measured = runner._excel_measure_widths(store.ref(table), ['D'], ['D'])
    assert measured[0] == text_width_units('04.10.2026 um 12:15:20')
    assert runner._excel_display_width(date(2026, 10, 3), '%d.%m.%Y') >= 8


def test_multiple_sheets_headers_and_sysinfo_use_row_height(runner):
    header = 'A very long header ' * 30
    path = export_frames(runner, [pd.DataFrame({'Text': ['short']}), pd.DataFrame({'Text': ['x\ny\nz']})],
        rename={'Text': header})
    book = import_openpyxl().load_workbook(path)
    try:
        for name in ('Daten_0', 'Daten_1'):
            sheet = book[name]
            assert sheet['A1'].value == header
            assert sheet.row_dimensions[1].height > 15.0
            assert sheet['A1'].alignment.wrap_text
        assert book['Daten_0'].row_dimensions[2].height == 15.0
        assert book['Daten_1'].row_dimensions[2].height == 42.0
        info = book['SysInfo']
        assert info['A4'].value == 'Szenario'
        assert info.row_dimensions[4].height == 42.0
        assert info['A1'].font.bold
        assert info['A1'].alignment.horizontal == 'center'
        assert info['A4'].alignment.horizontal == 'left'
        assert info['A4'].border.bottom.style == 'thin'
    finally:
        book.close()


def test_header_only_export_gets_multiline_header_height(runner):
    path = export_frames(runner, [pd.DataFrame(columns=['A\nB\nC'])])
    book = import_openpyxl().load_workbook(path)
    try:
        assert book['Daten_0'].max_row == 1
        assert book['Daten_0'].row_dimensions[1].height == 42.0
    finally:
        book.close()


def test_excessive_height_generates_bounded_warning_without_truncating_cell(runner):
    text = 'Zeile\n' * 40 + 'ENDE'
    path = export_frames(runner, [pd.DataFrame({'Text': [text] * 8})])
    book = import_openpyxl().load_workbook(path)
    try:
        assert book['Daten_0']['A2'].value == text
        assert book['Daten_0'].row_dimensions[2].height == 409
        assert len(runner.warnings) == 1
        message = runner.warnings[0]
        assert '8 Zellen' in message and '409' in message and 'A2' in message and 'A6' in message
        assert 'A7' not in message
        assert not message.endswith('.')
        assert runner.current_step_warnings == runner.warnings
    finally:
        book.close()


def test_serialized_heights_survive_dimension_cleanup_and_memory_is_bounded(runner, monkeypatch):
    import_openpyxl()
    from openpyxl.worksheet._write_only import WriteOnlyWorksheet
    original = WriteOnlyWorksheet.append
    sizes = []
    def observe(sheet, row):
        sizes.append(len(sheet.row_dimensions))
        return original(sheet, row)
    monkeypatch.setattr(WriteOnlyWorksheet, 'append', observe)
    path = export_frames(runner, [pd.DataFrame({'Text': ['A\nB'] * 1500})])
    assert sizes and max(sizes) == 1
    ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with ZipFile(path) as archive:
        root = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        rows = root.findall('x:sheetData/x:row', ns)
        assert len(rows) == 1501
        assert all(row.get('ht') == '28.5' and row.get('customHeight') == '1' for row in rows[1:])
        styles = ET.fromstring(archive.read('xl/styles.xml')).find('x:cellXfs', ns)
        assert len(styles) < 15


def test_dimension_scan_checks_cancellation(runner, monkeypatch):
    ref = runner._store().from_frame(pd.DataFrame({'T': ['a']}), 'scan')
    class Cancelled(Exception):
        pass
    def stop():
        raise Cancelled()
    monkeypatch.setattr(runner, '_check_cancelled', stop)
    with pytest.raises(Cancelled):
        runner._excel_measure_widths(ref, ['T'], ['T'])


def test_reportflow_column_width_limit_is_exactly_75():
    assert EXCEL_MAX_COLUMN_WIDTH == 75.0
    assert fitted_column_width(0) == 10.0
    assert fitted_column_width(50) == 56.0
    assert fitted_column_width(66) == 74.0
    assert fitted_column_width(67) == 75.0
    assert fitted_column_width(68) == 75.0
    assert fitted_column_width(90) == 75.0
    assert fitted_column_width(150) == 75.0
    assert fitted_column_width(100_000) == 75.0


def test_width_75_recalculates_height_instead_of_reusing_width_100():
    text = 'Detailed text for export with wrapped words ' * 20
    height_75, limited_75 = row_layout([text], [75])
    height_100, limited_100 = row_layout([text], [100])
    assert height_75 > height_100 > 15.0
    assert not limited_75 and not limited_100


@pytest.mark.parametrize('preview', [False, True])
def test_export_width_cap_and_height_for_headers_data_and_sysinfo(runner, preview):
    text = 'Detailed text for export with wrapped words ' * 20
    header = 'Long exported column heading ' * 15
    runner.scenario['name'] = text
    path = export_frames(runner, [pd.DataFrame({'Text': [text, 'short']})],
        preview=preview, rename={'Text': header})
    book = import_openpyxl().load_workbook(path)
    try:
        for sheet in book.worksheets:
            assert all(10 <= dimension.width <= 75
                for dimension in sheet.column_dimensions.values())
        sheet = book['Daten_0']
        assert sheet.column_dimensions['A'].width == 75
        assert sheet.row_dimensions[1].height == row_layout([header], [75])[0]
        assert sheet.row_dimensions[2].height == row_layout([text], [75])[0]
        assert sheet.row_dimensions[2].height > row_layout([text], [100])[0]
        assert sheet.row_dimensions[3].height == 15.0
        assert sheet['A1'].value == header
        assert sheet['A2'].value == text
        assert sheet['A2'].alignment.wrap_text
        assert sheet['A2'].alignment.vertical == 'center'
        assert not sheet['A2'].alignment.shrink_to_fit
        info = book['SysInfo']
        assert info.column_dimensions['B'].width == 75
        assert info['B4'].value == text
        assert info.row_dimensions[4].height == row_layout(
            ['Szenario', text], [info.column_dimensions['A'].width, 75])[0]
        assert not runner.warnings
    finally:
        book.close()
