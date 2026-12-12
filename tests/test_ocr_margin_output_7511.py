from __future__ import annotations

import csv

import pandas as pd
import pymupdf
import pytest

from app import ocr_text_search
from app.core.filter_metadata import declared_filter_metadata
from app.excel_compat import import_openpyxl
from app.models import new_scenario, new_step
from app.ocr_backends import LocalOcr, TextLine
from app.ocr_text_margin import (
    BETROFFENE_RAENDER, OCR_TEXT_MARGIN_COLUMNS, OCR_TEXT_MARGIN_TYPES, RANDABSTAND_MM, TEXT_AM_RAND,
    MarginGeometry, ocr_text_margin_output, text_margin_finding,
)
from app.ocr_text_orientation import ORIENTATION_STATUS, RECOMMENDED_ROTATION, ocr_orientation_output
from app.ocr_text_search import ANZAHL_TREFFER, TEXTAUSSCHNITT, TEXTQUELLE, validate_ocr_settings
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, LESESTATUS, SEITE


def test_text_margin_respects_physical_axes_inclusive_limit_and_visible_intersection():
    geometry = MarginGeometry(100, 100, 2, 4)
    text = TextLine("Der Rand links", (2, 25, 60, 35), (
        TextLine("Der", (2, 25, 5, 35)),
        TextLine("Rand links", (10, 25, 60, 35)),
    ))
    lines = (text, TextLine("Unten", (20, 85, 34, 96)), TextLine("Außen", (-23, 5, -1, 15)))
    finding = text_margin_finding(geometry, lines, 1.0, lambda: None)
    assert finding.edges == ("Links", "Unten")
    assert finding.distance_mm == 1.0
    assert finding.excerpt == "Der | Unten"
    narrow = text_margin_finding(geometry, lines, 0.9, lambda: None)
    assert narrow.edges == () and narrow.distance_mm == 1.0
    clipped = text_margin_finding(geometry, (TextLine("Teil", (95, -2, 103, 16)),), 0.1, lambda: None)
    assert clipped.edges == ("Rechts", "Oben") and clipped.distance_mm == 0.0


@pytest.mark.parametrize("settings", [
    {"ocr_text_margin_mm": 5.01}, {"ocr_text_margin_mm": 0.0},
    {"ocr_margin_image_dpi": 2401}, {"ocr_margin_image_dpi": 300.5},
])
def test_invalid_active_margin_settings_are_rejected_but_disabled_settings_are_ignored(settings):
    validate_ocr_settings({**settings, "ocr_search_terms": "Rechnung"})
    with pytest.raises(ValueError):
        validate_ocr_settings({**settings, "ocr_check_text_margins": True})


def test_margin_output_is_typed_and_can_be_exported_without_search_terms(tmp_path):
    inputs = tmp_path / "incoming"
    inputs.mkdir()
    with pymupdf.open() as document:
        document.new_page().insert_text((1, 120), "Randwort", fontsize=14)
        document.new_page().insert_text((95, 140), "Innen", fontsize=14)
        document.save(inputs / "Seiten.pdf")
    (inputs / "defekt.pdf").write_bytes(b"no PDF")

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    repository = ScenarioRepository(paths)
    scenario = new_scenario("Randpruefung")
    ocr = new_step("ocr_text_search", {
        "source_directory": str(inputs), "ocr_text_mode": "native", "ocr_check_text_margins": True,
    })
    ocr.update(name="Randprüfung", output="Text")
    margin_output = ocr_text_margin_output(ocr)
    export = new_step("csv_table_export", {"output_file_name": "Rand.csv"})
    export.update(name="Prüfergebnis", inputs={"source": margin_output})
    scenario["steps"] = [ocr, export]
    assert declared_filter_metadata(scenario["steps"])[margin_output]["logical_types"] == OCR_TEXT_MARGIN_TYPES

    runner = ScenarioRunner(repository, paths, scenario)
    runner.chunk_size = 2
    try:
        run = runner.run()
        assert run["status"] == "warning", run.get("error")
        result = runner.values[margin_output]
        assert result.columns == OCR_TEXT_MARGIN_COLUMNS
        assert {column: result.logical_types[column] for column in OCR_TEXT_MARGIN_TYPES} == OCR_TEXT_MARGIN_TYPES
        frame = result.head(5)
        good = frame[frame[DATEINAME] == "Seiten.pdf"].sort_values(SEITE)
        assert good[TEXT_AM_RAND].tolist() == [True, False]
        assert good[BETROFFENE_RAENDER].tolist() == ["Links", ""]
        assert 0 < good[RANDABSTAND_MM].iloc[0] <= 1
        assert good[TEXTAUSSCHNITT].iloc[0] == "Randwort"
        failed = frame[frame[DATEINAME] == "defekt.pdf"].iloc[0]
        assert failed[LESESTATUS] == "Fehler" and pd.isna(failed[TEXT_AM_RAND])
        with (repository.results_dir(scenario["id"]) / "Rand.csv").open(encoding="utf-8-sig", newline="") as stream:
            records = list(csv.DictReader(stream, delimiter=";"))
        assert len(records) == 3
        assert [row[BETROFFENE_RAENDER] for row in records].count("Links") == 1
    finally:
        runner.close()


def test_native_scanned_pdf_checks_export_hidden_layer_geometry_without_new_ocr(tmp_path, monkeypatch):
    inputs = tmp_path / "incoming"
    inputs.mkdir()
    lines = ((55, "Rechnung für die Lieferung"), (145, "Der Gesamtbetrag steht unten"),
             (235, "Bitte prüfen Sie die Angaben"), (325, "Danke für Ihre Bestellung"))
    with pymupdf.open() as document:
        for index in range(3):
            positions = [(4 if index == 0 and y == 55 else 52, y, text) for y, text in lines]
            with pymupdf.open() as visible:
                original = visible.new_page(width=360, height=420)
                for x, y, text in positions:
                    original.insert_text((x, y), text, fontsize=11)
                image = original.get_pixmap(dpi=150).tobytes("png")
            page = document.new_page(width=360, height=420)
            page.insert_image(page.rect, stream=image)
            if index < 2:
                for x, y, text in positions:
                    page.insert_text((x, y), text, fontsize=11, render_mode=3)
        document.save(inputs / "Scan.pdf")

    def unexpected_raster(*args, **kwargs):
        pytest.fail("Nur PDF-Textschicht must not rasterize the document or call the OCR engine")

    monkeypatch.setattr(ocr_text_search, "_pdf_raster", unexpected_raster)
    monkeypatch.setattr(LocalOcr, "recognize", unexpected_raster)
    monkeypatch.setattr(LocalOcr, "recognize_with_orientation_metadata", unexpected_raster)
    monkeypatch.setattr(LocalOcr, "recognize_orientation", unexpected_raster)

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    repository = ScenarioRepository(paths)
    scenario = new_scenario("PDF-Textschicht prüfen")
    search = new_step("ocr_text_search", {
        "source_directory": str(inputs), "ocr_text_mode": "native", "ocr_check_text_margins": True,
        "ocr_check_text_orientation": True, "ocr_text_margin_mm": 5.0, "ocr_search_terms": "Vorblatt",
    })
    search["output"] = "Text"
    margin_columns = [SEITE, TEXT_AM_RAND, BETROFFENE_RAENDER, RANDABSTAND_MM, TEXTAUSSCHNITT, TEXTQUELLE, LESESTATUS]
    orientation_columns = [SEITE, ORIENTATION_STATUS, RECOMMENDED_ROTATION, TEXTQUELLE, LESESTATUS]
    export = new_step("excel_export", {
        "output_file_name": "Prüfergebnisse.xlsx", "include_run_info": False, "sheets": [
            {"input": "margins", "sheet_name": "Textrand", "selected_columns": margin_columns},
            {"input": "orientation", "sheet_name": "Textausrichtung", "selected_columns": orientation_columns},
        ],
    })
    export["inputs"] = {"margins": ocr_text_margin_output(search), "orientation": ocr_orientation_output(search)}
    scenario["steps"] = [search, export]
    source = "PDF-Textschicht (mit unsichtbarem Text)"

    runner = ScenarioRunner(repository, paths, scenario)
    try:
        run = runner.run()
        assert run["status"] == "warning", run.get("error")
        matches = runner.values["Text"].head(3).sort_values(SEITE)
        assert matches[TEXTQUELLE].iloc[:2].tolist() == ["PDF-Textschicht", "PDF-Textschicht"]
        assert matches[ANZAHL_TREFFER].fillna(0).tolist() == [0, 0, 0]
    finally:
        runner.close()

    path = repository.results_dir(scenario["id"]) / "Prüfergebnisse.xlsx"
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        margin_headers, *margin_data = workbook["Textrand"].values
        orientation_headers, *orientation_data = workbook["Textausrichtung"].values
        margins = [dict(zip(margin_headers, row)) for row in margin_data]
        orientation = [dict(zip(orientation_headers, row)) for row in orientation_data]
    finally:
        workbook.close()
    assert [row[SEITE] for row in margins] == [1, 2, 3]
    assert [row[SEITE] for row in orientation] == [1, 2, 3]
    assert [row[TEXT_AM_RAND] for row in margins] == [True, False, None]
    assert margins[0][BETROFFENE_RAENDER] == "Links"
    assert margins[0][RANDABSTAND_MM] == pytest.approx(1.411)
    assert margins[0][TEXTAUSSCHNITT] == "Rechnung"
    assert [row[ORIENTATION_STATUS] for row in orientation] == ["Aufrecht", "Aufrecht", "Nicht geprüft"]
    assert [row[RECOMMENDED_ROTATION] for row in orientation] == [0, 0, None]
    for rows in (margins, orientation):
        assert [row[TEXTQUELLE] for row in rows[:2]] == [source, source]
        assert rows[2][LESESTATUS] == "Nicht geprüft"
