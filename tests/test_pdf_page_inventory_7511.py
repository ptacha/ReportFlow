"""PDF analysis can optionally publish a typed table with one row per page."""
from __future__ import annotations

from collections import Counter
import csv
from pathlib import Path
import zipfile

import pandas as pd
import pymupdf
import pytest

from app.core.execution import ScenarioCancelled, StepOutcome
from app.dependencies import preview_dependency_steps, step_outputs
from app.paths import AppPaths
from app.pdf_analysis_levels import PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT, pdf_result_columns
from app.pdf_page_inventory import (
    PDF_PAGE_CONTENT, PDF_PAGE_ORIENTATION, page_blank_status,
    pdf_page_inventory_columns, pdf_page_inventory_output, read_pdf_page_inventory,
)
from app.runner import ScenarioRunner
from app.schema import infer_step_schema, output_schemas_for_step
from app.storage import ScenarioRepository
from app.system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, SEITE, SEITENANZAHL,
    TEXTSCHICHT_VORHANDEN, VOLLSTAENDIGER_PFAD,
)
from app.zip_member_identity import zip_member_references
from app.zip_pdf_source import pdf_source


@pytest.fixture
def example_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "Seiten im Überblick.pdf"
    with pymupdf.open() as document:
        document.new_page(width=595, height=842)
        white_scan = document.new_page(width=595, height=842)
        scan = pymupdf.Pixmap(pymupdf.csGRAY, 48, 64, bytes([248]) * 48 * 64, False)
        white_scan.insert_image(white_scan.rect, pixmap=scan, keep_proportion=False)
        hidden = document.new_page(width=595, height=842)
        hidden.insert_text((140, 200), "Verborgene Textschicht", render_mode=3)
        cropped = document.new_page(width=595, height=842)
        cropped.set_cropbox(pymupdf.Rect(3, 4, 591, 838))
        cropped.set_rotation(90)
        cropped.insert_text((100, 100), "Haupttext")
        logo = document.new_page(width=842, height=1191)
        logo.draw_circle((300, 700), 8, color=None, fill=(0.1, 0.4, 0.8))
        stamp = document.new_page(width=595, height=842)
        stamp.add_stamp_annot(pymupdf.Rect(100, 200, 200, 246))
        faint = document.new_page(width=167, height=842)
        faint.draw_line((50, 51), (57, 54), width=0.7, color=(0.86,))
        document.new_page(width=150, height=150)
        document.save(path)
    return path


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "pdf_pages", "name": "Seiten", "steps": [], "options": {},
    }, run_id="pdf_pages")
    instance.parallel_workers = 1
    instance.chunk_size = 2
    try:
        yield instance
    finally:
        instance.close()


def _step(path: Path, **settings) -> dict:
    return {
        "type": "pdf_page_count", "output": "PDFs", "inputs": {},
        "settings": {"source_directory": str(path.parent), "recursive": False, **settings},
    }


def test_inventory_is_optional_and_keeps_file_result_schema(example_pdf, runner):
    original_step = _step(example_pdf)
    original = runner._pdf_page_count(original_step)
    assert not isinstance(original, StepOutcome)
    assert pdf_page_inventory_output(original_step) == ""
    assert list(original.columns) == pdf_result_columns(original_step["settings"])

    detail_step = _step(example_pdf, pdf_include_page_overview=True)
    detail = runner._pdf_page_count(detail_step)
    assert isinstance(detail, StepOutcome)
    pd.testing.assert_frame_equal(runner._store().head(original, 1), runner._store().head(detail.value, 1))
    assert pdf_page_inventory_output(detail_step) == "PDFs__Seiten"
    assert list(detail.extras) == ["PDFs__Seiten"]
    assert list(detail.extras["PDFs__Seiten"].columns) == pdf_page_inventory_columns(detail_step["settings"])
    assert PDF_PAGE_CONTENT not in detail.extras["PDFs__Seiten"].columns


def test_blank_status_differs_from_text_and_geometry_respects_crops_and_rotation(example_pdf, runner):
    report = runner._pdf_page_count(_step(example_pdf, pdf_check_blank_pages=True))
    ref = report.extras["PDFs__Seiten"]
    assert report.value.row_count == 1 and ref.row_count == 8
    pages = runner._store().head(ref, 8)
    assert list(pages[SEITE]) == list(range(1, 9))
    assert list(pages[SEITENANZAHL]) == [8] * 8
    assert ref.logical_types[SEITE] == "integer" and str(pages[SEITE].dtype) == "Int64"
    assert ref.logical_types[TEXTSCHICHT_VORHANDEN] == "boolean"
    assert list(pages[DATEINAME]) == [example_pdf.name] * 8
    assert list(pages[VOLLSTAENDIGER_PFAD]) == [str(example_pdf)] * 8
    assert list(pages[PDF_PAGE_CONTENT]) == [
        "Leer", "Leer", "Leer", "Inhalt vorhanden", "Inhalt vorhanden", "Inhalt vorhanden", "Unklar", "Leer",
    ]
    assert list(pages[TEXTSCHICHT_VORHANDEN]) == [False, False, True, True, False, True, False, False]
    assert pages.loc[3, PDF_PAGE_CM_SIZE] == "29,4 × 20,7"
    assert pages.loc[3, PDF_PAGE_FORMAT] == "A4"
    assert pages.loc[3, PDF_PAGE_ORIENTATION] == "Querformat"
    assert pages.loc[4, PDF_PAGE_FORMAT] == "A3"
    assert pages.loc[6, PDF_PAGE_FORMAT] == "Sonderformat"
    assert pages.loc[7, PDF_PAGE_ORIENTATION] == "Quadratisch"
    assert set(pages[LESESTATUS]) == {"Erfolgreich"}


def test_blank_check_error_keeps_page_and_file_information(example_pdf, runner, monkeypatch):
    original = page_blank_status

    def fail_one_page(page):
        if page.number == 2:
            raise OSError("Raster nicht lesbar")
        return original(page)

    monkeypatch.setattr("app.pdf_page_inventory.page_blank_status", fail_one_page)
    report = runner._pdf_page_count(_step(example_pdf, pdf_check_blank_pages=True))
    files = runner._store().head(report.value, 1)
    pages = runner._store().head(report.extras["PDFs__Seiten"], 8)
    assert files.loc[0, LESESTATUS] == "Teilweise"
    assert "Unvollständig geprüfte Seiten: 1" in files.loc[0, FEHLERMELDUNG]
    assert pages.loc[2, PDF_PAGE_CONTENT] == "Fehler"
    assert bool(pages.loc[2, TEXTSCHICHT_VORHANDEN])
    assert pages.loc[2, LESESTATUS] == "Teilweise"
    assert "Raster nicht lesbar" in pages.loc[2, FEHLERMELDUNG]


def test_duplicate_zip_members_keep_identity_and_are_materialized_once(example_pdf, runner, tmp_path, monkeypatch):
    archive = tmp_path / "Unterlagen Ä.zip"
    pdf = example_pdf.read_bytes()
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("Abteilung/rechnung.pdf", pdf)
            handle.writestr("Abteilung/rechnung.pdf", pdf)
    with zipfile.ZipFile(archive) as handle:
        sources = [
            pdf_source("", archive=str(archive), member=member)
            for _info, member in zip_member_references(handle)
        ]
    runner._pdf_sources = lambda _step: sources
    member_opens = Counter()
    original = zipfile.ZipFile.open

    def open_member(self, name, *args, **kwargs):
        if self.filename and Path(self.filename) == archive:
            member_opens[name.header_offset] += 1
        return original(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", open_member)
    report = runner._pdf_page_count(_step(example_pdf, pdf_include_page_overview=True))
    pages = runner._store().head(report.extras["PDFs__Seiten"], 16)
    assert [*pages[VOLLSTAENDIGER_PFAD]] == [sources[0].path] * 8 + [sources[1].path] * 8
    assert len(member_opens) == 2 and set(member_opens.values()) == {1}


def test_page_inventory_honors_cancel_and_limits_preview(example_pdf, runner):
    seen = 0

    def check():
        nonlocal seen
        seen += 1
        if seen == 4:
            raise ScenarioCancelled("Prüfung abgebrochen")

    with pytest.raises(ScenarioCancelled):
        read_pdf_page_inventory(example_pdf, pdf_source(str(example_pdf)), {}, check)
    runner.preview_mode = True
    runner.preview_row_limit = 3
    result = runner._pdf_page_count(_step(example_pdf, pdf_include_page_overview=True))
    pages = runner._store().head(result.extras["PDFs__Seiten"], 8)
    assert list(pages[SEITE]) == [1, 2, 3]
    assert list(pages[SEITENANZAHL]) == [8, 8, 8]


def test_page_inventory_output_can_feed_grouped_counts_in_a_scenario(example_pdf, runner):
    pdf_step = {
        **_step(example_pdf, pdf_include_page_overview=True), "id": "reading", "name": "PDF-Analyse",
    }
    aggregation = {
        "id": "counts", "name": "Seiten nach Format", "type": "table_group", "output": "Seitensummen",
        "inputs": {"source": "PDFs__Seiten"},
        "settings": {
            "group_columns": [PDF_PAGE_FORMAT, PDF_PAGE_ORIENTATION],
            "aggregations": [{"operation": "count_rows", "output": "Anzahl Seiten"}],
        },
    }
    export = {
        "id": "export", "name": "Seitensummen speichern", "type": "csv_table_export", "output": "",
        "inputs": {"source": "Seitensummen"}, "settings": {"output_file_name": "Seitenübersicht.csv"},
    }
    steps = [pdf_step, aggregation, export]
    assert step_outputs(pdf_step) == {"PDFs", "PDFs__Seiten"}
    first_schema = infer_step_schema(pdf_step, {})
    assert output_schemas_for_step(pdf_step, first_schema, {})["PDFs__Seiten"] == pdf_page_inventory_columns(
        pdf_step["settings"],
    )
    assert preview_dependency_steps(steps, "counts") == steps[:2]
    runner.scenario["steps"] = steps
    run = runner.run()
    assert run["status"] == "success", run
    assert run["steps"][0]["additional_output_rows"] == {"PDFs__Seiten": 8}
    result = runner._store().head(runner.values["Seitensummen"], 10)
    totals = result.set_index([PDF_PAGE_FORMAT, PDF_PAGE_ORIENTATION])["Anzahl Seiten"].to_dict()
    assert totals == {
        ("A4", "Hochformat"): 4, ("A4", "Querformat"): 1, ("A3", "Hochformat"): 1,
        ("Sonderformat", "Hochformat"): 1, ("Sonderformat", "Quadratisch"): 1,
    }
    with (runner.repository.results_dir(runner.scenario_id) / "Seitenübersicht.csv").open(
        encoding="utf-8-sig", newline="",
    ) as stream:
        exported = csv.DictReader(stream, delimiter=";")
        assert {(row[PDF_PAGE_FORMAT], row[PDF_PAGE_ORIENTATION]): int(row["Anzahl Seiten"])
                for row in exported} == totals
