from __future__ import annotations


import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.excel_layout import row_layout
from test_excel_wrapping_height_61010 import runner, export_frames


@pytest.mark.parametrize('preview', [False, True])
@pytest.mark.parametrize('chunk_size', [1, 127, 1000])
def test_late_rows_short_after_tall_and_chunk_boundaries(runner, preview, chunk_size, monkeypatch):
    text = 'Detailed text for export with wrapped words ' * 20
    values = ['short', text, 'short', 'a\nb\nc', 'i' * 100, 'Text ' * 10 + ' ' * 80] * 210
    values += [text, 'last short']
    # export_frames sets 127. Override the store iteration so real chunk edges vary.
    original = runner._store().iter_chunks
    def chunks(*args, **kwargs):
        kwargs['chunk_size'] = chunk_size
        return original(*args, **kwargs)
    monkeypatch.setattr(runner._store(), 'iter_chunks', chunks)
    path = export_frames(runner, [pd.DataFrame({'Text': values, 'N': range(len(values))})], preview=preview)
    book = import_openpyxl().load_workbook(path)
    try:
        sheet = book['Daten_0']
        widths = [sheet.column_dimensions[c].width for c in ('A', 'B')]
        assert widths[0] == 75
        for offset, text_value in enumerate(values):
            row = offset + 2
            assert sheet.row_dimensions[row].height == row_layout([text_value, offset], widths)[0]
            assert sheet.cell(row, 1).value == text_value
            assert sheet.cell(row, 1).alignment.wrap_text
            assert sheet.cell(row, 1).alignment.vertical == 'center'
        assert sheet.row_dimensions[len(values) + 1].height == 15
        assert sheet.row_dimensions[1004].height == sheet.row_dimensions[8].height
    finally:
        book.close()


def test_rows_preserve_trailing_spaces_and_reserve_their_centered_layout(runner):
    text = '1234 ' * 50
    path = export_frames(runner, [pd.DataFrame({'T': [text, text + ' ' * 900]})])
    book = import_openpyxl().load_workbook(path)
    try:
        sheet = book['Daten_0']
        assert sheet['A3'].value == text + ' ' * 900
        assert sheet.row_dimensions[2].height < sheet.row_dimensions[3].height
        assert sheet.row_dimensions[3].height == row_layout([text + ' ' * 900], [75])[0]
    finally:
        book.close()


def test_missing_local_metrics_is_reported_but_export_succeeds(runner, monkeypatch):
    import app.tasks.excel_runtime as runtime
    monkeypatch.setattr(runtime, 'get_font_metrics', lambda *args: None)
    path = export_frames(runner, [pd.DataFrame({'T': ['test']})])
    assert path.is_file()
    assert len(runner.warnings) == 1
    assert 'näherungsweise' in runner.warnings[0]
