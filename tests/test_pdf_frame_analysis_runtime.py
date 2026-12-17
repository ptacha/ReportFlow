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


@pytest.mark.parametrize(("right_length", "kind"), [(234, "strip"), (240, "interrupted_frame")])
def test_perpendicular_bands_do_not_inflate_coverage_at_erased_ends(right_length, kind):
    from app.pdf_edge_strips import detect_page_edge_strips

    mm = 72 / 25.4
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=210 * mm, height=297 * mm)
        for box in ((4, 4, 206, 5.8), (4, 291, 206, 293), (4, 4, 5.8, 293), (204, 8, 206, 8 + right_length)):
            page.draw_rect(pymupdf.Rect(*(coordinate * mm for coordinate in box)), color=None, fill=(0, 0, 0))
        strips = detect_page_edge_strips(page, lambda: None)

    right = max((strip for strip in strips if strip.side == "right"), key=lambda strip: strip.length_mm)
    assert right.kind == kind
    assert right.length_mm == pytest.approx(right_length, abs=0.15)
    assert right.coverage_percent == pytest.approx(right_length / 297 * 100, abs=0.1)


def test_measures_the_full_width_of_a_strip_starting_inside_the_edge_zone():
    from app.pdf_edge_strips import detect_page_edge_strips

    mm = 72 / 25.4
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=210 * mm, height=297 * mm)
        for box in ((32, 19.5, 178, 21.3), (32, 23, 178, 24.8)):
            page.draw_rect(pymupdf.Rect(*(coordinate * mm for coordinate in box)), color=None, fill=(0, 0, 0))
        strips = detect_page_edge_strips(page, lambda: None)

    strip, = strips
    assert strip.side == "top"
    assert strip.width_mm == pytest.approx(1.8, abs=0.15)
    assert strip.edge_offset_mm == pytest.approx(19.5, abs=0.15)
    assert strip.length_mm == pytest.approx(146, abs=0.15)


@pytest.mark.parametrize("length", [142, 206])
def test_a_step_in_strip_thickness_does_not_create_a_separate_strip(length):
    from app.pdf_edge_strips import detect_page_edge_strips

    mm = 72 / 25.4
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=210 * mm, height=297 * mm)
        midpoint = 2 + length / 2
        for box in ((2, 4, midpoint, 6), (midpoint, 4, 2 + length, 5), (40, 8, 120, 9.5)):
            page.draw_rect(pymupdf.Rect(*(coordinate * mm for coordinate in box)), color=None, fill=(0, 0, 0))
        strips = detect_page_edge_strips(page, lambda: None)

    continuous, separate = [strip for strip in strips if strip.side == "top"]
    assert continuous.start_mm == pytest.approx(2, abs=0.15)
    assert continuous.length_mm == pytest.approx(length, abs=0.15)
    assert separate.edge_offset_mm == pytest.approx(8, abs=0.15)
    assert separate.length_mm == pytest.approx(80, abs=0.15)


def test_closed_frame_is_found_beside_a_separate_long_strip():
    from app.pdf_edge_strips import detect_page_edge_strips

    mm = 72 / 25.4
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=210 * mm, height=297 * mm)
        for box in (
            (12, 2, 192, 3.8), (6, 6, 204, 7.8), (6, 289.2, 204, 291),
            (6, 6, 7.8, 291), (202.2, 6, 204, 291),
        ):
            page.draw_rect(pymupdf.Rect(*(coordinate * mm for coordinate in box)), color=None, fill=(0, 0, 0))
        strips = detect_page_edge_strips(page, lambda: None)

    assert len(strips) == 5
    assert {strip.side for strip in strips if strip.kind == "closed_frame"} == {"top", "right", "bottom", "left"}
    independent, = [strip for strip in strips if strip.kind == "strip"]
    assert independent.side == "top"
    assert independent.edge_offset_mm == pytest.approx(2, abs=0.15)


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


def test_edge_shapes_and_measured_dimensions_reach_the_excel_report(tmp_path, runner):
    from app.document_outputs import document_outputs
    from app.excel_compat import import_openpyxl
    from app.pdf_analysis_levels import (
        PDF_FRAME_COVERAGE_PERCENT, PDF_FRAME_DETAIL_COLUMNS, PDF_FRAME_DETAIL_TYPES,
        PDF_FRAME_EDGE_OFFSET_MM, PDF_FRAME_FINDING, PDF_FRAME_LENGTH_MM, PDF_FRAME_POSITION,
        PDF_FRAME_START_MM, PDF_FRAME_WIDTH_MM,
    )
    from app.system_columns import SEITE

    mm = 72 / 25.4
    source = tmp_path / "frames.pdf"
    output = tmp_path / "measurements.xlsx"

    def draw(page, bounds, *, gray=0):
        page.draw_rect(pymupdf.Rect(*(point * mm for point in bounds)), color=None, fill=(gray,))

    with pymupdf.open() as pdf:
        for interrupted in (False, True):
            page = pdf.new_page(width=210 * mm, height=297 * mm)
            for bounds in (
                (2, 3, 205, 4.8), (203, 3, 205, 293),
                (2, 291, 205, 293), (2, 3, 3.8, 293),
            ):
                draw(page, bounds)
            if interrupted:
                # Erase parts of the bands both at their junctions and away from them.
                for bounds in (
                    (0, 0, 8, 8), (202, 0, 210, 8),
                    (0, 288, 8, 297), (202, 288, 210, 297),
                    (80, 2, 97, 6), (126, 290, 142, 294),
                    (1, 100, 5, 120), (202, 160, 206, 177),
                ):
                    draw(page, bounds, gray=1)

        page = pdf.new_page(width=210 * mm, height=297 * mm)
        draw(page, (200.7, 11, 202.5, 279))
        draw(page, (199, 140, 204, 150), gray=1)

        page = pdf.new_page(width=210 * mm, height=297 * mm)
        draw(page, (2, 3, 16, 5))
        draw(page, (2, 3, 3.8, 17))
        draw(page, (105, 290, 141, 292))
        draw(page, (80, 1, 81, 2))

        page = pdf.new_page(width=210 * mm, height=297 * mm)
        draw(page, (2, 3, 167, 4.8))
        draw(page, (203, 6, 205, 293))
        draw(page, (2, 291, 205, 293))
        draw(page, (2, 3, 3.8, 293))
        pdf.save(source)

    original = source.read_bytes()
    analysis = analysis_step(source, pdf_analysis_depth=0, pdf_check_black_frame=True, pdf_frame_scan_scope="all")
    detail_output = "pdf_result__Rahmendetails"
    assert (detail_output, list(PDF_FRAME_DETAIL_COLUMNS), "Rahmendetails") in document_outputs(analysis)
    runner.chunk_size = 2
    runner.scenario["steps"] = [analysis, {
        "id": "export", "type": "excel_export", "name": "Excel", "output": "exported",
        "inputs": {"source": "pdf_result", "sheet_2": detail_output},
        "settings": {
            "output_file_name": str(output), "overwrite": True, "include_run_info": False,
            "sheets": [
                {"input": "source", "sheet_name": "PDFs", "selected_columns": [FRAME_COLUMN]},
                {"input": "sheet_2", "sheet_name": "Rahmendetails", "selected_columns": list(PDF_FRAME_DETAIL_COLUMNS)},
            ],
        },
    }]
    result = runner.run()
    assert result["status"] == "success", result
    assert result["steps"][0]["additional_outputs"] == [detail_output]
    saved_types = runner.values[detail_output].logical_types
    assert {column: saved_types[column] for column in PDF_FRAME_DETAIL_TYPES} == PDF_FRAME_DETAIL_TYPES
    assert source.read_bytes() == original

    workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
    try:
        assert workbook.sheetnames == ["PDFs", "Rahmendetails"]
        assert list(workbook["PDFs"].values) == [(FRAME_COLUMN,), ("2 von 5",)]
        header, *values = workbook["Rahmendetails"].values
        assert header == tuple(PDF_FRAME_DETAIL_COLUMNS)
        rows = [dict(zip(header, row, strict=True)) for row in values]
    finally:
        workbook.close()

    indexed = {(row[SEITE], row[PDF_FRAME_POSITION]): row for row in rows}
    assert len(indexed) == len(rows) == 16
    for row in rows:
        assert row[DATEINAME] == source.name
        assert Path(row[VOLLSTAENDIGER_PFAD]) == source
        for column in PDF_FRAME_DETAIL_TYPES.keys() - {SEITE}:
            assert isinstance(row[column], (float, int))
            assert row[column] == round(row[column], 1)

    positions = ("oben", "rechts", "unten", "links")
    assert all(indexed[1, side][PDF_FRAME_FINDING] == "Geschlossener Rahmen" for side in positions)
    assert all(indexed[2, side][PDF_FRAME_FINDING] == "Rahmen mit Unterbrechungen" for side in positions)
    assert all(80 <= indexed[2, side][PDF_FRAME_COVERAGE_PERCENT] < 95 for side in positions)

    top = indexed[1, "oben"]
    assert top[PDF_FRAME_WIDTH_MM] == pytest.approx(1.8, abs=0.15)
    assert top[PDF_FRAME_LENGTH_MM] == pytest.approx(203, abs=0.2)
    assert top[PDF_FRAME_START_MM] == pytest.approx(2, abs=0.15)
    assert top[PDF_FRAME_EDGE_OFFSET_MM] == pytest.approx(3, abs=0.15)
    assert indexed[1, "rechts"][PDF_FRAME_EDGE_OFFSET_MM] == pytest.approx(5, abs=0.15)

    strip = indexed[3, "rechts"]
    assert strip[PDF_FRAME_FINDING] == "Einzelner Randstreifen"
    assert strip[PDF_FRAME_WIDTH_MM] == pytest.approx(1.8, abs=0.15)
    assert strip[PDF_FRAME_LENGTH_MM] == pytest.approx(258, abs=0.25)
    assert strip[PDF_FRAME_COVERAGE_PERCENT] == pytest.approx(86.9, abs=0.15)
    assert strip[PDF_FRAME_EDGE_OFFSET_MM] == pytest.approx(7.5, abs=0.15)
    assert strip[PDF_FRAME_START_MM] == pytest.approx(11, abs=0.15)
    for position in ("oben links, waagerecht", "oben links, senkrecht"):
        assert indexed[4, position][PDF_FRAME_FINDING] == "Schwarzer Winkel"
    assert indexed[4, "unten"][PDF_FRAME_FINDING] == "Einzelner Randstreifen"
    assert all(indexed[5, side][PDF_FRAME_FINDING] == "Einzelner Randstreifen" for side in positions)
    assert indexed[5, "oben"][PDF_FRAME_COVERAGE_PERCENT] == pytest.approx(78.6, abs=0.15)
