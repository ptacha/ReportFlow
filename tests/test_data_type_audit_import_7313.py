"""Reader boundaries preserve Excel error literals as source text."""
from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest
import xlrd

from app.disk_table import RunTableStore
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.tasks.excel_input_runtime import _read_xls_row_values


@pytest.mark.parametrize('code,literal', sorted(xlrd.error_text_from_code.items()))
def test_xls_reader_decodes_excel_error_cells(code, literal):
    sheet = SimpleNamespace(ncols=1, cell=lambda row, col: xlrd.sheet.Cell(xlrd.XL_CELL_ERROR, code))
    assert _read_xls_row_values(sheet, 0, xlrd_module=xlrd) == [literal]


def test_xls_reader_rejects_an_unknown_error_code_instead_of_importing_a_number():
    sheet = SimpleNamespace(ncols=1, cell=lambda row, col: xlrd.sheet.Cell(xlrd.XL_CELL_ERROR, 255))
    with pytest.raises(ValueError, match='Excel-Fehlercode'):
        _read_xls_row_values(sheet, 0, xlrd_module=xlrd)


def test_xls_and_xlsx_error_literals_reach_the_stored_text_table_unchanged(tmp_path):
    expected = list(xlrd.error_text_from_code.values())
    cells = [xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, 'Value'),
             *(xlrd.sheet.Cell(xlrd.XL_CELL_ERROR, code) for code in xlrd.error_text_from_code)]
    sheet = SimpleNamespace(name='Data', ncols=1, nrows=len(cells),
                            cell=lambda row, col: cells[row])
    book = SimpleNamespace(nsheets=1, sheet_names=lambda: ['Data'],
                           sheet_by_index=lambda index: sheet, datemode=0,
                           unload_sheet=lambda index: None, release_resources=lambda: None)
    xls = tmp_path / 'source.xls'
    xls.write_bytes(b'xlrd-reader-boundary-fixture')
    xlsx = tmp_path / 'source.xlsx'
    workbook = import_openpyxl().Workbook()
    workbook.active.title = 'Data'
    workbook.active.append(['Value'])
    for literal in expected:
        workbook.active.append([literal])
    workbook.save(xlsx)
    workbook.close()
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    runner = ScenarioRunner(repository, paths, repository.create_scenario('Excel error text'), run_id='excel_errors')
    try:
        for source in (xls, xlsx):
            settings = copy.deepcopy(STEP_TEMPLATES['excel_load'])
            settings.update(file=str(source), sheet='Data', add_source_sheet_column=False)
            with patch('xlrd.open_workbook', return_value=book):
                result = runner._excel_load({'inputs': {}, 'output': source.suffix, 'settings': settings})
            assert result.logical_types['Value'] == 'text'
            assert result.head(20)['Value'].tolist() == expected
    finally:
        runner.close()


@pytest.mark.parametrize('dtype', ['datetime64[ns]', object])
def test_storage_rejects_timestamp_nanoseconds_instead_of_silently_truncating_them(tmp_path, dtype):
    stamp = pd.Timestamp('2026-11-01 12:34:56.123456789')
    frame = pd.DataFrame({'Stamp': pd.Series([stamp, pd.NaT], dtype=dtype)})
    store = RunTableStore(tmp_path / 'nanoseconds.sqlite')
    try:
        with pytest.raises(ValueError, match='Nanosekunden'):
            store.from_frame(frame, 'nanos')
        pd.testing.assert_frame_equal(frame, pd.DataFrame({'Stamp': pd.Series([stamp, pd.NaT], dtype=dtype)}))
    finally:
        store.close()


@pytest.mark.parametrize('dtype', ['datetime64[ns]', object])
def test_storage_keeps_timestamp_microseconds_and_missing_values_exactly(tmp_path, dtype):
    stamp = pd.Timestamp('2026-11-01 12:34:56.123456')
    frame = pd.DataFrame({'Stamp': pd.Series([stamp, pd.NaT], dtype=dtype)})
    store = RunTableStore(tmp_path / 'microseconds.sqlite')
    try:
        result = store.from_frame(frame, 'microseconds')
        assert result.logical_types['Stamp'] == 'datetime'
        assert result.head(5)['Stamp'].iloc[0] == stamp
        assert pd.isna(result.head(5)['Stamp'].iloc[1])
    finally:
        store.close()


@pytest.mark.parametrize('datemode', [0, 1])
@pytest.mark.parametrize('serial', [0, 0.5, 0.99999, 1, 45000.5])
def test_xls_time_only_and_date_serials_match_xlsx_reader_values(serial, datemode):
    sheet = SimpleNamespace(ncols=1, cell=lambda row, col: xlrd.sheet.Cell(xlrd.XL_CELL_DATE, serial))
    workbook = SimpleNamespace(datemode=datemode)
    dates = import_openpyxl().utils.datetime
    epoch = dates.CALENDAR_MAC_1904 if datemode else dates.CALENDAR_WINDOWS_1900
    assert _read_xls_row_values(sheet, 0, workbook, xlrd)[0] == dates.from_excel(serial, epoch=epoch)


def test_xls_time_only_fallback_handles_the_zero_date_tuple():
    from datetime import time
    module = SimpleNamespace(XL_CELL_DATE=3, xldate_as_tuple=lambda value, datemode: (0, 0, 0, 12, 34, 56))
    sheet = SimpleNamespace(ncols=1, cell=lambda row, col: SimpleNamespace(ctype=3, value=0.5))
    assert _read_xls_row_values(sheet, 0, xlrd_module=module) == [time(12, 34, 56)]
