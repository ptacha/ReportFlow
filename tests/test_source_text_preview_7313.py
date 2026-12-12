"""The source preview shows the same text representation as external import."""
from __future__ import annotations

import copy
from datetime import datetime

import pandas as pd
import pytest
from PySide6.QtWidgets import QApplication, QTableWidget

from app.excel_compat import import_openpyxl
from app.task_catalog import STEP_TEMPLATES
from app.ui import dialogs
from structure_gui_wait import wait_for_structure


@pytest.fixture
def application():
    app = QApplication.instance() or QApplication(["source-text-preview"])
    yield app
    app.processEvents()


def test_source_preview_distinguishes_missing_cells_from_literal_na_text(application):
    frame = pd.DataFrame({"Value": pd.Series(["00123", pd.NA, "<NA>", float("nan")], dtype=object)})
    preview = dialogs.SourceTablePreviewDialog("Preview", frame, "source.xlsx")
    try:
        table = preview.findChild(QTableWidget)
        assert [table.item(row, 0).text() for row in range(4)] == ["00123", "", "<NA>", ""]
    finally:
        preview.close()
        preview.deleteLater()


@pytest.mark.parametrize("all_sheets", [False, True])
def test_excel_discovery_preview_preserves_scientific_text_and_canonical_dates(
    application, tmp_path, monkeypatch, all_sheets
):
    source = tmp_path / "source.xlsx"
    stamp = datetime(2026, 10, 20, 12, 34, 56, 123000)
    workbook = import_openpyxl().Workbook()
    workbook.active.title = "Data"
    workbook.active.append(["Code", "When", "Number", "Empty"])
    workbook.active.append(["1,23E+15", stamp, 1.5, None])
    workbook.active.append(["00123", stamp, 2.5, None])
    if all_sheets:
        other = workbook.create_sheet("Other")
        other.append(["Code", "When", "Number", "Empty"])
        other.append(["unchanged", stamp, 3.5, None])
    workbook.save(source)
    workbook.close()
    original_bytes = source.read_bytes()
    captured = []

    class Preview:
        def __init__(self, title, frame, *args):
            captured.append(frame)

        def show(self):
            return 0

    monkeypatch.setattr(dialogs, "SourceTablePreviewDialog", Preview)
    settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
    settings.update(file=str(source), sheet="Data", all_sheets=all_sheets)
    page = dialogs.SettingsPage("excel_load", settings)
    target = dialogs.DiscoveredColumnViewer([])
    try:
        page._queue_csv_structure(show_preview=True)
        wait_for_structure(page)
        assert len(captured) == 1
        frame = captured[0]
        assert frame["Code"].tolist() == ["1,23E+15", "00123"]
        assert frame["When"].tolist() == [stamp.isoformat(sep=" ")] * 2
        assert frame["Number"].tolist() == ["1.5", "2.5"]
        assert all(isinstance(dtype, pd.StringDtype) for dtype in frame.dtypes)
        assert source.read_bytes() == original_bytes
    finally:
        target.close()
        target.deleteLater()
        page.close()
        page.deleteLater()
