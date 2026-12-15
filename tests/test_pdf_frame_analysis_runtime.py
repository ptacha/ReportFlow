"""Verify the black-frame result through the existing PDF analysis task."""
from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pymupdf
import pytest

from app.core.execution import ScenarioCancelled, StepOutcome
from app.paths import AppPaths
from app.pdf_analysis_levels import pdf_result_columns
from app.pdf_page_inventory import PDF_PAGE_CONTENT
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, PDF_PAGE_COUNT_SCHEMA, PDF_TITEL,
    SEITENANZAHL, VOLLSTAENDIGER_PFAD, service_column_name,
)
from app.zip_pdf_source import virtual_zip_path


FRAME_COLUMN = service_column_name("Seiten mit schwarzem Rahmen")


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    directory = tmp_path / "pdfs"
    directory.mkdir()
    path = directory / "mixed.pdf"
    with pymupdf.open() as pdf:
        pdf.set_metadata({"title": "Synthetic frame test"})
        for framed in (False, True, True):
            page = pdf.new_page(width=216, height=288)
            if framed:
                page.draw_rect(page.rect, color=None, fill=(0, 0, 0))
                page.draw_rect(pymupdf.Rect(12, 12, 204, 276), color=None, fill=(1, 1, 1))
            page.insert_text((53, 144), "SYNTHETIC PAGE", fontsize=11)
        pdf.save(path)
    return path


@pytest.fixture
def runner(tmp_path: Path):
    root = tmp_path / "application"
    paths = AppPaths(root, root / "data", root / "data/scenarios", root / "logs", True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "pdf_frame_regression", "name": "PDF frame checks", "steps": [], "options": {},
    }, run_id="pdf_frame_regression")
    instance.parallel_workers = 1
    try:
        yield instance
    finally:
        instance.close()


def analysis_step(source: Path, **settings) -> dict:
    return {
        "id": "analysis", "name": "PDF analysis", "type": "pdf_page_count",
        "output": "pdf_result", "inputs": {},
        "settings": {"source_directory": str(source.parent), "recursive": False, **settings},
    }


def read_result(runner, step):
    result = runner._pdf_page_count(step)
    if isinstance(result, StepOutcome):
        result = result.value
    return runner._store().head(result, 1)


@pytest.mark.parametrize(
    ("scope_settings", "expected"),
    [
        ({}, "2 von 3"),
        ({"pdf_frame_scan_scope": "first"}, "0 von 1"),
        ({"pdf_frame_scan_scope": "all"}, "2 von 3"),
        ({"pdf_frame_scan_scope": "range", "pdf_frame_page_start": 2, "pdf_frame_page_end": 5}, "2 von 2"),
    ],
)
def test_frame_scope_counts_only_selected_existing_pages(sample_pdf, runner, scope_settings, expected):
    step = analysis_step(sample_pdf, pdf_check_black_frame=True, **scope_settings)
    result = read_result(runner, step)

    assert list(result.columns) == infer_step_schema(step, {})
    assert result.loc[0, FRAME_COLUMN] == expected
    assert result.loc[0, SEITENANZAHL] == 3
    assert result.loc[0, LESESTATUS] == "Erfolgreich"


@pytest.mark.parametrize("settings", [{}, {"pdf_analysis_depth": 1, "pdf_check_black_frame": False}])
def test_off_preserves_legacy_schema_without_frame_rendering(sample_pdf, runner, monkeypatch, settings):
    def forbidden(*args, **kwargs):
        pytest.fail("Frame check rendered a page despite being disabled")

    monkeypatch.setattr(pymupdf.Page, "get_displaylist", forbidden)
    step = analysis_step(sample_pdf, **settings)
    result = read_result(runner, step)

    assert list(result.columns) == pdf_result_columns(step["settings"]) == PDF_PAGE_COUNT_SCHEMA
    assert FRAME_COLUMN not in result.columns
    assert result.loc[0, PDF_TITEL] == "Synthetic frame test"


def test_page_checks_only_skips_document_content_and_external_inspection(sample_pdf, runner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Page-only analysis performed a document-level inspection")

    for function in (
        "metadata_value", "attachment_names", "extract_xmp_pairs", "declared_pdf_standard",
        "detect_text_and_ocr_layers", "analyse_attachments", "selected_pdf_tools", "examine_pdf_externally",
    ):
        monkeypatch.setattr(f"app.tasks.pdf_runtime.{function}", forbidden)

    step = analysis_step(sample_pdf, pdf_analysis_depth=0, pdf_check_black_frame=True, pdf_frame_scan_scope="all")
    result = read_result(runner, step)

    assert list(result.columns) == infer_step_schema(step, {})
    assert PDF_TITEL not in result.columns
    assert service_column_name("QPDF-Prüfstatus") not in result.columns
    assert result.loc[0, FRAME_COLUMN] == "2 von 3"
    assert result.loc[0, SEITENANZAHL] == 3
    assert result.loc[0, LESESTATUS] == "Erfolgreich"


def test_pdf_analysis_reads_frame_result_from_normal_zip_input(sample_pdf, runner, tmp_path):
    archive = tmp_path / "incoming.zip"
    member = "import/nested/mixed.pdf"
    with ZipFile(archive, "w", ZIP_DEFLATED) as zip_file:
        zip_file.write(sample_pdf, member)
        zip_file.writestr("ignore.txt", "not a PDF")
    listing = {
        "id": "zip", "name": "ZIP", "type": "zip_content", "output": "members", "inputs": {},
        "settings": {"source_directory": str(tmp_path), "recursive": False},
    }
    step = analysis_step(sample_pdf, pdf_analysis_depth=0, pdf_check_black_frame=True, pdf_frame_scan_scope="all")
    step["inputs"]["source"] = "members"
    runner.scenario["steps"] = [listing, step]

    result = runner.preview("analysis")

    assert result["status"] == "success", result
    assert result["rows"] == 1
    row = result["preview_frame"].iloc[0]
    assert row[DATEINAME] == "mixed.pdf"
    assert row[VOLLSTAENDIGER_PFAD] == virtual_zip_path(archive, member)
    assert row[FRAME_COLUMN] == "2 von 3"


def test_page_checks_only_retains_the_existing_blank_page_output(sample_pdf, runner):
    step = analysis_step(sample_pdf, pdf_analysis_depth=0, pdf_check_blank_pages=True)
    outcome = runner._pdf_page_count(step)

    assert isinstance(outcome, StepOutcome)
    document = outcome.value.head(1).iloc[0]
    assert document[SEITENANZAHL] == 3
    assert FRAME_COLUMN not in document.index
    pages = outcome.extras["pdf_result__Seiten"].head(3)
    assert len(pages) == 3
    assert pages[PDF_PAGE_CONTENT].tolist() == ["Inhalt vorhanden"] * 3


@pytest.mark.parametrize(("settings", "expected"), [
    ({"pdf_analysis_depth": 0}, "mindestens eine Seitenprüfung"),
    ({"pdf_check_black_frame": True, "pdf_frame_page_start": 5, "pdf_frame_page_end": 1}, "letzte Seite"),
])
def test_scenario_rejects_an_empty_page_check_or_inverted_range(sample_pdf, runner, settings, expected):
    step = analysis_step(sample_pdf, **settings)
    runner.scenario["steps"] = [step]

    errors = runner.validate(runner.scenario, require_export=False)
    assert any(expected in error for error in errors), errors
    with pytest.raises(ValueError, match=expected):
        runner._pdf_page_count(step)


def test_range_without_existing_pages_reports_blank_with_reason(sample_pdf, runner):
    step = analysis_step(
        sample_pdf, pdf_check_black_frame=True, pdf_frame_scan_scope="range",
        pdf_frame_page_start=4, pdf_frame_page_end=5,
    )
    row = read_result(runner, step).iloc[0]

    assert row[FRAME_COLUMN] == ""
    assert row[SEITENANZAHL] == 3
    assert str(row[FEHLERMELDUNG]).strip()


@pytest.mark.parametrize(("failed_pages", "expected"), [({1}, "1 von 2"), ({0, 1, 2}, "")])
def test_unrenderable_pages_are_not_in_the_denominator(sample_pdf, runner, monkeypatch, failed_pages, expected):
    original = pymupdf.Page.get_displaylist

    def render(page, *args, **kwargs):
        if page.number in failed_pages:
            raise OSError("QA: Raster nicht lesbar")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_displaylist", render)
    step = analysis_step(sample_pdf, pdf_check_black_frame=True, pdf_frame_scan_scope="all")
    row = read_result(runner, step).iloc[0]

    assert row[FRAME_COLUMN] == expected
    assert row[SEITENANZAHL] == 3
    assert row[LESESTATUS] == "Teilweise"
    assert "QA: Raster nicht lesbar" in row[FEHLERMELDUNG]


def test_cancellation_during_frame_render_is_not_reported_as_a_page_error(sample_pdf, runner, monkeypatch):
    def cancel(*args, **kwargs):
        raise ScenarioCancelled("Rahmenprüfung abgebrochen")

    monkeypatch.setattr(pymupdf.Page, "get_displaylist", cancel)
    step = analysis_step(sample_pdf, pdf_check_black_frame=True, pdf_frame_scan_scope="all")

    with pytest.raises(ScenarioCancelled, match="Rahmenprüfung abgebrochen"):
        read_result(runner, step)
