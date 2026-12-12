"""Regression: an Excel ListObject may coexist with variable-width streamed rows."""
from __future__ import annotations

import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.worksheet.table import Table

from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def _create_table_book(path: Path, *, regular: bool) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "Daten"
    if regular:
        for row in (("ID", "Name", "Wert"), ("01", "Anna", 3), ("02", "Berta", 4)):
            sheet.append(row)
        table_range = "A1:C3"
    else:
        # The actual Excel table covers A:B; the worksheet contains additional
        # data beyond that rectangle and its serialized row lengths vary.
        for row in (
            ("ID", "Name"),
            ("01", "Anna", "extra-1"),
            ("02", "Berta"),
            ("03", "Cora", "extra-3", "extra-4"),
        ):
            sheet.append(row)
        table_range = "A1:B4"
    sheet.add_table(Table(displayName="Datensaetze", ref=table_range))
    book.save(path)
    book.close()
    if regular:
        return
    # A valid OOXML sheet can omit its optional <dimension> element.  In
    # read-only mode openpyxl then yields rows with their actual widths.
    pending = path.with_suffix(".temp")
    with ZipFile(path) as source, ZipFile(pending, "w", compression=ZIP_DEFLATED) as result:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                data, count = re.subn(rb'<dimension ref="[^"]+"\s*/>', b"", data, count=1)
                assert count == 1
            result.writestr(item, data)
    pending.replace(path)


def _import(path: Path, root: Path, *, chunk_size: int = 2):
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "excel_table_7311", "name": "Table Test", "steps": [], "options": {}}
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="excel_table_7311")
    runner.chunk_size = chunk_size
    step = {
        "id": "excel_import", "name": "Import einer Excel-Datei", "type": "excel_load",
        "output": "imported", "inputs": {},
        "settings": {**STEP_TEMPLATES["excel_load"], "file": str(path), "sheet": "Daten",
                     "all_sheets": False, "header_mode": "first_row", "add_source_sheet_column": False},
    }
    try:
        ref = runner._excel_load(step)
        frame = drop_internal_provenance(ref.head(10))
        return frame
    finally:
        runner.close()


def test_excel_smart_table_with_complete_header_imports(tmp_path: Path):
    book = tmp_path / "smart_normal.xlsx"
    _create_table_book(book, regular=True)
    frame = _import(book, tmp_path / "regular")
    assert list(frame.columns) == ["ID", "Name", "Wert"]
    assert frame["ID"].tolist() == ["01", "02"]
    assert frame["Wert"].tolist() == ["3", "4"]


def test_excel_smart_table_variable_streaming_width_no_typeerror_and_no_data_loss(tmp_path: Path):
    book = tmp_path / "smart_variable.xlsx"
    _create_table_book(book, regular=False)
    frame = _import(book, tmp_path / "variable")
    assert list(frame.columns) == ["ID", "Name", "Spalte_3", "Spalte_4"]
    assert frame["ID"].tolist() == ["01", "02", "03"]
    assert frame["Name"].tolist() == ["Anna", "Berta", "Cora"]
    assert frame["Spalte_3"].iloc[0] == "extra-1"
    assert frame["Spalte_3"].iloc[2] == "extra-3"
    assert frame["Spalte_4"].iloc[2] == "extra-4"
