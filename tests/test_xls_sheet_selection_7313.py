"""Saved Excel sheet selections must resolve before reading or appending rows."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    scenario = {"id": "sheet_selection", "name": "Sheet selection", "steps": [], "options": {}}
    instance = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="sheet_selection")
    try:
        yield instance
    finally:
        instance.close()


def _source(tmp_path, monkeypatch, suffix, names=("First", "Second")):
    path = tmp_path / ("source" + suffix)
    if suffix == ".xlsx":
        workbook = import_openpyxl().Workbook()
        workbook.remove(workbook.active)
        for name in names:
            sheet = workbook.create_sheet(name)
            sheet.append(["Value"])
            sheet.append([name + "-row"])
        workbook.save(path)
        workbook.close()
        return path, None

    path.write_bytes(b"xls fixture")
    sheets = []
    for name in names:
        rows = [["Value"], [name + "-row"]]
        sheets.append(SimpleNamespace(name=name, nrows=2, ncols=1, row_values=Mock(side_effect=rows.__getitem__)))
    workbook = SimpleNamespace(
        nsheets=len(sheets),
        sheet_names=lambda: list(names),
        sheet_by_index=Mock(side_effect=sheets.__getitem__),
        unload_sheet=Mock(),
        release_resources=Mock(),
    )
    monkeypatch.setitem(sys.modules, "xlrd", SimpleNamespace(open_workbook=Mock(return_value=workbook)))
    return path, workbook


def _step(path: Path, requested, *, all_sheets=False):
    return {
        "id": "excel",
        "type": "excel_load",
        "inputs": {},
        "output": "loaded",
        "settings": {
            "file": str(path),
            "sheet": requested,
            "all_sheets": all_sheets,
            "header_mode": "first_row",
            "add_source_sheet_column": False,
        },
    }


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("requested", ["Removed", "9", "-1"])
def test_missing_xls_sheet_is_rejected_before_reading_or_appending(runner, tmp_path, monkeypatch, preview, requested):
    path, workbook = _source(tmp_path, monkeypatch, ".xls")
    runner.preview_mode = preview
    store = runner._store()
    append = Mock(wraps=store.append_frame)
    monkeypatch.setattr(store, "append_frame", append)

    with pytest.raises(ValueError, match="Excel-Arbeitsblatt.*nicht vorhanden") as error:
        runner._excel_load(_step(path, requested))

    assert requested in str(error.value)
    assert "First, Second" in str(error.value)
    workbook.sheet_by_index.assert_not_called()
    append.assert_not_called()
    workbook.release_resources.assert_called_once_with()


def test_missing_xlsx_sheet_has_the_same_error_and_does_not_append(runner, tmp_path, monkeypatch):
    path, _ = _source(tmp_path, monkeypatch, ".xlsx")
    store = runner._store()
    append = Mock(wraps=store.append_frame)
    monkeypatch.setattr(store, "append_frame", append)

    with pytest.raises(ValueError, match="Excel-Arbeitsblatt.*nicht vorhanden"):
        runner._excel_load(_step(path, "Removed"))

    append.assert_not_called()


@pytest.mark.parametrize("suffix", [".xls", ".xlsx"])
@pytest.mark.parametrize("requested,expected", [
    ("", "First-row"),
    ("   ", "First-row"),
    ("Second", "Second-row"),
    ("  Second  ", "Second-row"),
    ("0", "First-row"),
    ("1", "Second-row"),
    (1, "Second-row"),
])
def test_xls_and_xlsx_resolve_saved_names_and_ordinals_consistently(
    runner, tmp_path, monkeypatch, suffix, requested, expected,
):
    path, _ = _source(tmp_path, monkeypatch, suffix)

    result = runner._excel_load(_step(path, requested))

    assert result.row_count == 1
    assert result.head(10)["Value"].tolist() == [expected]


@pytest.mark.parametrize("suffix", [".xls", ".xlsx"])
def test_all_sheets_ignores_a_stale_single_sheet_selection(runner, tmp_path, monkeypatch, suffix):
    path, _ = _source(tmp_path, monkeypatch, suffix)

    result = runner._excel_load(_step(path, "Removed", all_sheets=True))

    assert result.row_count == 2
    assert result.head(10)["Value"].tolist() == ["First-row", "Second-row"]


@pytest.mark.parametrize("suffix", [".xls", ".xlsx"])
def test_literal_numeric_sheet_name_takes_precedence_over_an_ordinal(runner, tmp_path, monkeypatch, suffix):
    path, _ = _source(tmp_path, monkeypatch, suffix, names=("First", "Second", "1"))

    result = runner._excel_load(_step(path, "1"))

    assert result.head(10)["Value"].tolist() == ["1-row"]
