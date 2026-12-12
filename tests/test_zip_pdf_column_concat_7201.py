"""7.2.0.2 - ZIP virtual PDF references, selectable source columns, integer output and concatenation."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import zipfile

import pandas as pd
import pytest
from pypdf import PdfReader, PdfWriter

from app.barcode_pdf import BarcodePageResult, BarcodeScanResult
from app.paths import AppPaths
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.system_columns import (
    ANZAHL_BARCODES, BARCODE_NR, DATEINAME, PDF_BARCODE_SCHEMA, SEITE, SEITENANZAHL,
    VOLLSTAENDIGER_PFAD, ZIP_CONTENT_SCHEMA, ARCHIVPFAD, PFAD_IM_ARCHIV,
)
from app.tasks.column_concat_runtime import concat_columns_options
from app.zip_pdf_source import pdf_source, open_pdf_source, virtual_zip_path


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths, {"id": "zip_7201", "name": "ZIP", "steps": [], "options": {}}, run_id="zip_7201")
    try:
        yield instance
    finally:
        instance.close()


def pdf_bytes():
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=150)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def make_archive(tmp_path):
    archive = tmp_path / "Archiv.zip"
    pdf = pdf_bytes()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Verzeichnis/Belege/A.pdf", pdf)
        z.writestr("Verzeichnis/Belege/B.PDF", pdf)
        z.writestr("Info.txt", "not a PDF")
    return archive, pdf


def zip_step(tmp_path):
    return {"type": "zip_content", "inputs": {}, "settings": {"source_directory": str(tmp_path), "recursive": False}, "output": "ziplist"}


def pdf_step(kind="pdf_page_count", column=""):
    return {"type": kind, "inputs": {"source": "ziplist"}, "output": "pdfresult", "settings": {**STEP_TEMPLATES[kind], "path_column": column}}


def test_zip_list_only_adds_one_column_and_uses_complete_absolute_pdf_reference(runner, tmp_path):
    archive, data = make_archive(tmp_path)
    rows = runner._zip_content(zip_step(tmp_path))
    assert list(rows.columns) == ZIP_CONTENT_SCHEMA
    assert len(ZIP_CONTENT_SCHEMA) == 10
    assert ZIP_CONTENT_SCHEMA[-1] == VOLLSTAENDIGER_PFAD  # previous nine columns remain in the same order
    assert list(rows.columns).count(VOLLSTAENDIGER_PFAD) == 1
    frame = runner._store().head(rows, 10)
    pdfrow = frame[frame[PFAD_IM_ARCHIV].eq("Verzeichnis/Belege/A.pdf")].iloc[0]
    assert pdfrow[ARCHIVPFAD] == str(archive)
    assert pdfrow[VOLLSTAENDIGER_PFAD] == virtual_zip_path(archive, "Verzeichnis/Belege/A.pdf")
    assert pdf_source(pdfrow[VOLLSTAENDIGER_PFAD]).archive == str(archive)
    with open_pdf_source(pdf_source(pdfrow[VOLLSTAENDIGER_PFAD])) as handle:
        assert handle.read() == data
    assert infer_step_schema(zip_step(tmp_path), {}) == ZIP_CONTENT_SCHEMA


def test_pdf_analysis_directly_after_zip_list_and_renamed_path_column(runner, tmp_path):
    archive, _ = make_archive(tmp_path)
    rows = runner._zip_content(zip_step(tmp_path))
    runner.values["ziplist"] = rows
    analyzed = runner._pdf_page_count(pdf_step())
    assert analyzed.row_count == 2
    table = runner._store().head(analyzed, 10)
    assert table[SEITENANZAHL].tolist() == [1, 1]
    assert analyzed.logical_types[SEITENANZAHL] == "integer"
    assert all(str(item).startswith(str(archive)) for item in table[VOLLSTAENDIGER_PFAD])
    # Any user-defined path column can be selected instead of default name.
    custom = runner._store().from_frame(
        pd.DataFrame({"Archiv-PDF": [virtual_zip_path(archive, "Verzeichnis/Belege/A.pdf")]}),
        "custompaths",
    )
    runner.values["custompaths"] = custom
    result = runner._pdf_page_count({"type": "pdf_page_count", "inputs": {"source": "custompaths"},
                                     "output": "customresult", "settings": {"path_column": "Archiv-PDF"}})
    assert result.row_count == 1
    assert runner._store().head(result, 1).iloc[0][SEITENANZAHL] == 1


def test_legacy_archive_members_without_new_path_column_still_work(runner, tmp_path):
    archive, _ = make_archive(tmp_path)
    legacy = runner._store().from_frame(pd.DataFrame({
        ARCHIVPFAD: [str(archive)], PFAD_IM_ARCHIV: ["Verzeichnis/Belege/A.pdf"]
    }), "old_zip_output")
    runner.values["ziplist"] = legacy
    result = runner._pdf_page_count(pdf_step())
    assert result.row_count == 1
    assert runner._store().head(result, 1).iloc[0][SEITENANZAHL] == 1


def test_barcode_scanning_zip_uses_original_reference_and_nullable_integers(runner, tmp_path):
    archive, pdf = make_archive(tmp_path)
    rows = runner._zip_content(zip_step(tmp_path))
    runner.values["ziplist"] = rows
    inspected = []

    def fake_scan(source, settings):
        assert isinstance(source, Path)
        assert source.read_bytes() == pdf
        inspected.append(True)
        if len(inspected) == 1:
            return BarcodeScanResult(1, [BarcodePageResult(1, [
                {"type": "Code 39", "value": "ABC12345"},
                {"type": "Code 39", "value": "ABC12346"},
            ])])
        return BarcodeScanResult(1, [BarcodePageResult(1, [])])

    with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
        result = runner._pdf_barcode_scan(pdf_step("pdf_barcode_scan"))
    assert len(inspected) == 2
    table = runner._store().head(result, 10)
    assert result.row_count == 3
    for column in (SEITE, SEITENANZAHL, ANZAHL_BARCODES, BARCODE_NR):
        assert result.logical_types[column] == "integer"
    assert list(table[BARCODE_NR].dropna()) == [1, 2]
    # Barcode data is assigned to a mock's first invocation, which may be any
    # file when the new default three workers run concurrently.
    assert sorted(table[ANZAHL_BARCODES].tolist()) == [0, 2, 2]
    assert all(str(x).startswith(str(archive)) for x in table[VOLLSTAENDIGER_PFAD])


def test_barcode_missing_page_number_stays_empty_not_decimal(runner, tmp_path):
    archive, _ = make_archive(tmp_path)
    rows = runner._zip_content(zip_step(tmp_path))
    runner.values["ziplist"] = rows

    with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", return_value=BarcodeScanResult(1, [])):
        result = runner._pdf_barcode_scan(pdf_step("pdf_barcode_scan"))
    assert result.logical_types[BARCODE_NR] == "integer"
    assert result.logical_types[SEITE] == "integer"
    frame = runner._store().head(result, 10)
    assert frame[BARCODE_NR].isna().all()
    assert frame[SEITE].isna().all()
    assert frame[SEITENANZAHL].tolist() == [1, 1]
    assert frame[ANZAHL_BARCODES].tolist() == [0, 0]


def test_concat_values_multiple_sources_separator_and_empty_policy(runner):
    frame = pd.DataFrame({"Ordner": ["C:\\Daten", "D:\\Archiv", ""], "Unterordner": ["2026", None, "2024"], "Datei": ["A.pdf", "B.pdf", "C.pdf"]})
    runner.values["input"] = runner._store().from_frame(frame, "columns_input")
    step = {"type": "concat_column_values", "inputs": {"source": "input"}, "output": "combined", "settings": {
        "columns": ["Ordner", "Unterordner", "Datei"], "target_column": "Pfad",
        "separator_mode": "backslash", "empty_value_mode": "skip", "keep_source_columns": True,
    }}
    result = runner._concat_column_values(step)
    output = runner._store().head(result, 10)
    assert output["Pfad"].tolist() == ["C:\\Daten\\2026\\A.pdf", "D:\\Archiv\\B.pdf", "2024\\C.pdf"]
    assert result.logical_types["Pfad"] == "text"
    assert list(result.columns) == ["Ordner", "Unterordner", "Datei", "Pfad"]
    step["settings"].update({"separator_mode": "custom", "custom_separator": "; ", "keep_source_columns": False, "empty_value_mode": "keep"})
    result2 = runner._concat_column_values(step)
    assert list(result2.columns) == ["Pfad"]
    assert runner._store().head(result2, 10)["Pfad"].tolist() == ["C:\\Daten; 2026; A.pdf", "D:\\Archiv; ; B.pdf", "; 2024; C.pdf"]
    assert infer_step_schema(step, {"input": list(frame.columns)}) == ["Pfad"]


def test_concat_validation_rejects_reused_target_or_missing_columns(runner):
    with pytest.raises(ValueError, match="Mindestens zwei"):
        concat_columns_options({"columns": ["A"], "target_column": "C"})
    with pytest.raises(ValueError, match="Zielspalte"):
        concat_columns_options({"columns": ["A", "B"], "target_column": "A"})
    runner.values["input"] = runner._store().from_frame(pd.DataFrame({"A": ["x"], "B": ["y"]}), "two_columns")
    with pytest.raises(KeyError, match="Fehlende Spalten"):
        runner._concat_column_values({"inputs": {"source": "input"}, "output": "c",
                                      "settings": {"columns": ["A", "Wrong"], "target_column": "C"}})


def test_pdf_zip_path_rejects_traversal(tmp_path):
    archive = tmp_path / "data.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("safe.pdf", pdf_bytes())
    with pytest.raises(ValueError, match="Ungültiger"):
        pdf_source("", archive=str(archive), member="../evil.pdf")
    with pytest.raises(ValueError, match="Ungültiger"):
        pdf_source(str(archive) + "/../evil.pdf")


def test_scenario_check_recognizes_new_task_and_pdf_custom_column():
    from app.core.scenario_analysis import analyze_scenario
    from app.core.scenario_validation import validate_scenario
    from app.core.schema_state import find_schema_reference_issues

    steps = [
        {"id": "a", "type": "zip_content", "name": "Archive", "inputs": {}, "output": "z",
         "settings": {"source_directory": "C:/ZIP"}},
        {"id": "b", "type": "pdf_page_count", "name": "PDF", "inputs": {"source": "z"},
         "output": "p", "settings": {"path_column": VOLLSTAENDIGER_PFAD}},
    ]
    assert validate_scenario({"id": "x", "name": "S", "steps": steps}, require_export=False) == []
    assert find_schema_reference_issues(
        "pdf_page_count", {"path_column": "Nicht vorhanden"}, {"source": "z"}, {"z": ZIP_CONTENT_SCHEMA}
    )
    concat = {"id": "c", "type": "concat_column_values", "name": "Verbindung",
              "inputs": {"source": "p"}, "output": "combined",
              "settings": {"columns": [DATEINAME, VOLLSTAENDIGER_PFAD],
                           "target_column": "Referenz", "separator_mode": "space"}}
    steps.append(concat)
    assert validate_scenario({"id": "x", "name": "S", "steps": steps}, require_export=False) == []
    assert infer_step_schema(concat, {"p": PDF_BARCODE_SCHEMA})[-1] == "Referenz"
    assert validate_scenario({"id": "x", "name": "S", "steps": steps[:-1] + [{**concat, "settings": {"columns": [DATEINAME], "target_column": "X"}}]}, require_export=False)
