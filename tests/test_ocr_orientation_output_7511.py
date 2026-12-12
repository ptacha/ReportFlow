from __future__ import annotations

import csv

import pandas as pd
import pymupdf

from app.models import new_scenario, new_step
from app.ocr_backends import OcrPage, TextLine
from app.ocr_text_margin import BETROFFENE_RAENDER, ocr_text_margin_output
from app.ocr_text_orientation import (
    OCR_TEXT_ORIENTATION_COLUMNS, ORIENTATION_STATUS, RECOMMENDED_ROTATION, ocr_orientation_output,
)
from app.ocr_text_search import TEXTQUELLE, read_document
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, SEITE


_TEXT = "Bitte die Rechnung und die Lieferung pruefen"


def test_orientation_report_uses_visible_pdf_direction_and_exports_without_search_terms(tmp_path, monkeypatch):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    with pymupdf.open() as pdf:
        for angle in (0, 90, 180, 270):
            page = pdf.new_page()
            page.insert_text((1, 100), _TEXT)
            page.set_rotation(angle)
        page = pdf.new_page()
        page.insert_text((50, 100), _TEXT, render_mode=3)
        pdf.save(incoming / "Bericht.pdf")
    (incoming / "Defekt.pdf").write_bytes(b"invalid PDF")

    trace = pymupdf.Page.get_texttrace
    traced_pages = []

    def track_trace(page):
        traced_pages.append(page.number)
        return trace(page)

    monkeypatch.setattr(pymupdf.Page, "get_texttrace", track_trace)

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    repo = ScenarioRepository(paths)
    scenario = new_scenario("Textausrichtung")
    ocr = new_step("ocr_text_search", {
        "source_directory": str(incoming), "ocr_text_mode": "native", "ocr_result_mode": "occurrence",
        "ocr_check_text_orientation": True, "ocr_check_text_margins": True,
    })
    ocr.update(name="Textausrichtung", output="Text")
    orientation_output = ocr_orientation_output(ocr)
    export = new_step("csv_table_export", {"output_file_name": "Ausrichtung.csv"})
    export.update(name="Prüfergebnis", inputs={"source": orientation_output})
    scenario["steps"] = [ocr, export]

    runner = ScenarioRunner(repo, paths, scenario)
    runner.chunk_size = 2
    try:
        run = runner.run()
        assert run["status"] == "warning", run.get("error")
        result = runner.values[orientation_output]
        assert result.columns == OCR_TEXT_ORIENTATION_COLUMNS
        assert result.logical_types[RECOMMENDED_ROTATION] == "integer"
        frame = result.head(6)
        pages = frame[frame[DATEINAME] == "Bericht.pdf"].sort_values(SEITE)
        assert pages[ORIENTATION_STATUS].tolist() == ["Aufrecht", *(["Drehung empfohlen"] * 3), "Unklar"]
        assert pages[RECOMMENDED_ROTATION].iloc[:4].tolist() == [0, 270, 180, 90]
        assert pd.isna(pages[RECOMMENDED_ROTATION].iloc[4])
        assert pages[TEXTQUELLE].iloc[:4].tolist() == ["PDF-Textschicht"] * 4
        assert frame.loc[frame[DATEINAME] == "Defekt.pdf", ORIENTATION_STATUS].item() == "Nicht geprüft"

        margins = runner.values[ocr_text_margin_output(ocr)].head(6)
        checked = margins[margins[DATEINAME] == "Bericht.pdf"].sort_values(SEITE)
        assert checked[BETROFFENE_RAENDER].tolist() == ["Links", "Oben", "Rechts", "Unten", ""]
        assert traced_pages == [0, 1, 2, 3, 4]
        with (repo.results_dir(scenario["id"]) / "Ausrichtung.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
        assert len(rows) == 6
        assert sorted(row[RECOMMENDED_ROTATION] for row in rows) == ["", "", "0", "180", "270", "90"]
    finally:
        runner.close()


def test_hidden_scan_layer_does_not_decide_orientation_or_replace_search_text(tmp_path):
    source = tmp_path / "Scan.pdf"
    work = tmp_path / "work"
    work.mkdir()
    with pymupdf.open() as raster:
        original = raster.new_page(width=160, height=190)
        original.insert_text((10, 25), "Die Rechnung")
        scan = original.get_pixmap().tobytes("png")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=160, height=190)
        page.insert_image(page.rect, stream=scan)
        for y in (25, 80, 140):
            page.insert_text((10, y), _TEXT, render_mode=3)
        pdf.save(source)

    class Engine:
        max_side = 800

        def recognize(self, images):
            assert not images
            return []

        def recognize_orientation(self, images):
            assert len(images) == 4
            assert all(image.path.is_file() for image in images)
            good = TextLine(_TEXT, (1, 1, 90, 10))
            return [OcrPage(source="Windows OCR", language="de-DE"),
                    OcrPage((good,), "Windows OCR", "de-DE"),
                    OcrPage(source="Windows OCR", language="de-DE"),
                    OcrPage(source="Windows OCR", language="de-DE")]

    pages = list(read_document(source, ".pdf", {"ocr_check_text_orientation": True}, Engine(), work, lambda: None))
    page = pages[0]
    assert page.result.source == "PDF-Textschicht"
    assert len(page.result.lines) == 3
    assert page.orientation.source == "Windows OCR"
    assert page.orientation.finding.rotation == 90

    native, = read_document(source, ".pdf", {
        "ocr_text_mode": "native", "ocr_check_text_orientation": True,
    }, Engine(), work, lambda: None)
    assert native.result.source == "PDF-Textschicht"
    assert native.orientation.source == "PDF-Textschicht (mit unsichtbarem Text)"
    assert native.orientation.finding.rotation == 0
    assert "eingebettete PDF-Textschicht" in native.orientation.finding.reason
