"""Excel source previews preserve the import runtime's native error literals."""
from __future__ import annotations

import copy
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.excel_snapshot import open_excel_snapshot, read_excel_source_frame
from app.source_text import source_frame_as_text
from structure_gui_wait import wait_for_structure


def _workbook(path, *, header=True, all_sheets=False):
    workbook = import_openpyxl().Workbook()
    workbook.active.title = "Data"
    stamp = datetime(2026, 11, 1, 12, 34, 56, 123000)
    for sheet in [workbook.active, *([workbook.create_sheet("Other")] if all_sheets else [])]:
        if header:
            sheet.append(["Value", "Flag", "When"])
        for index, value in enumerate(["#DIV/0!", "#N/A", "00123"]):
            sheet.append([value, bool(index % 2), stamp])
    workbook.save(path)
    workbook.close()
    return stamp


def test_source_reader_uses_immutable_snapshot_and_preserves_error_literals(tmp_path):
    source = tmp_path / "source.xlsx"
    stamp = _workbook(source)
    with open_excel_snapshot(source) as snapshot:
        source.unlink()
        raw = read_excel_source_frame(snapshot, sheet_name="Data", nrows=3)
    assert raw["Value"].tolist() == ["#DIV/0!", "#N/A", "00123"]
    assert raw["Flag"].tolist() == [False, True, False]
    assert raw["When"].tolist() == [stamp] * 3
    text = source_frame_as_text(raw)
    assert text["Value"].tolist() == ["#DIV/0!", "#N/A", "00123"]
    assert text["Flag"].tolist() == ["False", "True", "False"]
    assert text["When"].tolist() == [stamp.isoformat(sep=" ")] * 3


def test_xls_source_reader_uses_runtime_error_boolean_and_date_normalization():
    import xlrd

    cells = [SimpleNamespace(ctype=xlrd.XL_CELL_ERROR, value=7),
             SimpleNamespace(ctype=xlrd.XL_CELL_BOOLEAN, value=1),
             SimpleNamespace(ctype=xlrd.XL_CELL_DATE, value=46000.25)]
    sheet = SimpleNamespace(nrows=1, ncols=3, cell=lambda row, col: cells[col])
    workbook = SimpleNamespace(datemode=0, sheet_by_name=lambda name: sheet)
    snapshot = SimpleNamespace(engine="xlrd", book=workbook, sheet_names=["Data"])

    result = read_excel_source_frame(snapshot, header=None, names=["Error", "Flag", "When"], nrows=1)

    assert result.loc[0, "Error"] == "#DIV/0!"
    assert result.loc[0, "Flag"] is True
    assert result.loc[0, "When"] == xlrd.xldate_as_datetime(46000.25, 0)


def test_styled_trailing_blank_rows_do_not_extend_source_preview(tmp_path):
    source = tmp_path / "styled.xlsx"
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    sheet.append(["A", "B"])
    sheet.append(["00123", 1])
    sheet["A40"].number_format = "0"
    workbook.save(source)
    workbook.close()

    with open_excel_snapshot(source) as snapshot:
        result = read_excel_source_frame(snapshot, nrows=50)

    assert result.to_dict("list") == {"A": ["00123"], "B": [1]}


def test_source_preview_preserves_internal_blanks_and_physical_row_limit(tmp_path):
    source = tmp_path / "internal_blanks.xlsx"
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    sheet.append(["A", "B"])
    sheet.append(["00123", 1])
    sheet.append([None, None])
    sheet.append(["00456", 2])
    sheet["A40"].number_format = "0"
    workbook.save(source)
    workbook.close()

    with open_excel_snapshot(source) as snapshot:
        result = read_excel_source_frame(snapshot, nrows=50)
        limited = read_excel_source_frame(snapshot, nrows=2)

    assert result.to_dict("list") == {"A": ["00123", None, "00456"], "B": [1, None, 2]}
    assert limited.to_dict("list") == {"A": ["00123"], "B": [1]}


@pytest.mark.parametrize("all_sheets", [False, True])
@pytest.mark.parametrize("header", [False, True])
def test_excel_discovery_preview_matches_runtime_error_text_contract(
    tmp_path, monkeypatch, all_sheets, header,
):
    from PySide6.QtWidgets import QApplication
    from app.task_catalog import STEP_TEMPLATES
    from app.ui import dialogs

    application = QApplication.instance() or QApplication(["excel-error-preview"])
    source = tmp_path / "source.xlsx"
    stamp = _workbook(source, header=header, all_sheets=all_sheets)
    original_bytes = source.read_bytes()
    captured = []

    class Preview:
        def __init__(self, title, frame, *args):
            captured.append(frame)

        def show(self):
            return 0

    monkeypatch.setattr(dialogs, "SourceTablePreviewDialog", Preview)
    settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
    settings.update(file=str(source), sheet="Data", all_sheets=all_sheets,
                    header_mode="first_row" if header else "no_header",
                    custom_columns=[] if header else ["Value", "Flag", "When"])
    page = dialogs.SettingsPage("excel_load", settings)
    target = dialogs.DiscoveredColumnViewer([])
    try:
        page._queue_csv_structure(show_preview=True)
        wait_for_structure(page)
        assert len(captured) == 1
        frame = captured[0]
        assert frame["Value"].tolist() == ["#DIV/0!", "#N/A", "00123"]
        assert frame["Flag"].tolist() == ["False", "True", "False"]
        assert frame["When"].tolist() == [stamp.isoformat(sep=" ")] * 3
        assert all(isinstance(dtype, pd.StringDtype) for dtype in frame.dtypes)
        assert source.read_bytes() == original_bytes
    finally:
        target.close()
        target.deleteLater()
        page.close()
        page.deleteLater()
        application.processEvents()
