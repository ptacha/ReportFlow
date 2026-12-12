"""Integer barcode/page preview regression: nullable counts must never show .0."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.barcode_pdf import BarcodePageResult, BarcodeScanResult
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.preview_data import prepare_preview_frame, preview_cell_text
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository
from app.system_columns import ANZAHL_BARCODES, BARCODE_NR, SEITE, SEITENANZAHL


def test_preview_nullable_int64_preserves_barcodenr_and_page_without_decimal():
    original = pd.DataFrame({
        BARCODE_NR: pd.Series([1, pd.NA, 2], dtype="Int64"),
        SEITE: pd.Series([1, 2, pd.NA], dtype="Int64"),
        ANZAHL_BARCODES: pd.Series([2, 0, 0], dtype="Int64"),
        "Dezimalzahl": pd.Series([1.5, pd.NA, 3.25], dtype="Float64"),
        "Aktenbarcode": ["00123", "", "000123"],
    })
    preview = prepare_preview_frame(original, 10)
    rendered = {
        column: [preview_cell_text(value) for value in preview[column]]
        for column in preview.columns
    }
    assert rendered[BARCODE_NR] == ["1", "", "2"]
    assert rendered[SEITE] == ["1", "2", ""]
    assert rendered[ANZAHL_BARCODES] == ["2", "0", "0"]
    assert rendered["Dezimalzahl"] == ["1.5", "", "3.25"]
    assert rendered["Aktenbarcode"] == ["00123", "", "000123"]
    assert str(original[BARCODE_NR].dtype) == "Int64"  # the source remains untouched
    assert all(value is None or isinstance(value, int) for value in preview[BARCODE_NR])
    assert preview.loc[1, BARCODE_NR] is None
    assert preview.loc[2, SEITE] is None


def test_nullable_barcode_and_page_numbers_in_live_preview_checkpoint_and_excel(tmp_path: Path):
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    for filename in ("a.pdf", "b.pdf", "c.pdf"):
        (pdf_dir / filename).write_bytes(b"dummy PDF for mocked barcode scanner")
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "nullable_preview", "name": "Barcode Vorschau", "steps": [], "options": {}}
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="nullable_preview")
    try:
        def fake_scan(filename, _settings):
            name = Path(filename).name
            if name == "a.pdf":
                return BarcodeScanResult(2, [BarcodePageResult(1, [
                    {"type": "Code 39", "value": "00123"},
                    {"type": "Code 39", "value": "12345"},
                ])])
            if name == "b.pdf":
                return BarcodeScanResult(2, [BarcodePageResult(2, [])])
            return BarcodeScanResult(3, [])  # missing page as well as barcode number

        step_settings = {**STEP_TEMPLATES["pdf_barcode_scan"], "source_directory": str(pdf_dir)}
        step = {
            "id": "barcodes", "type": "pdf_barcode_scan", "name": "Barcodes", "output": "barcodes",
            "inputs": {}, "settings": step_settings,
        }
        with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
            ref = runner._pdf_barcode_scan(step)
        assert ref.row_count == 4
        for column in (BARCODE_NR, SEITE, ANZAHL_BARCODES, SEITENANZAHL):
            assert ref.logical_types[column] == "integer"
        raw = runner._store().head(ref, 10)
        assert str(raw[BARCODE_NR].dtype) == "Int64"
        assert str(raw[SEITE].dtype) == "Int64"
        preview = runner._table_head(ref, 10)
        text = lambda column: [preview_cell_text(value) for value in preview[column]]
        assert text(BARCODE_NR) == ["1", "2", "", ""]
        assert text(SEITE) == ["1", "1", "2", ""]
        assert text(ANZAHL_BARCODES) == ["2", "2", "0", "0"]
        assert text(SEITENANZAHL) == ["2", "2", "2", "3"]

        # Completed-run previews use the saved SQLite checkpoint too.
        checkpoint = runner._store().ref(ref.table_name)
        completed = prepare_preview_frame(runner._store().head(checkpoint, 10), 10)
        assert [preview_cell_text(value) for value in completed[SEITE]] == ["1", "1", "2", ""]
        assert [preview_cell_text(value) for value in completed[BARCODE_NR]] == ["1", "2", "", ""]

        runner.values["barcodes"] = ref
        outcome = runner._excel_export({
            "id": "excel", "type": "excel_export", "name": "Excel", "output": "saved",
            "inputs": {"source": "barcodes"},
            "settings": {
                **STEP_TEMPLATES["excel_export"], "output_file_name": "barcode-numbers.xlsx",
                "overwrite": True, "include_run_info": False,
                "sheets": [{
                    "input": "source", "sheet_name": "Barcodes",
                    "selected_columns": [SEITE, BARCODE_NR, ANZAHL_BARCODES, SEITENANZAHL],
                    "rename_columns": {},
                }],
            },
        })
        workbook = import_openpyxl().load_workbook(outcome.result_file, data_only=False)
        try:
            sheet = workbook["Barcodes"]
            assert sheet["A2"].value == 1 and sheet["A2"].number_format == "0"
            assert sheet["B2"].value == 1 and sheet["B2"].number_format == "0"
            assert sheet["A4"].value == 2 and sheet["A4"].number_format == "0"
            assert sheet["B4"].value is None and sheet["B4"].number_format == "0"
            assert sheet["A5"].value is None and sheet["A5"].number_format == "0"
        finally:
            workbook.close()
    finally:
        runner.close()
