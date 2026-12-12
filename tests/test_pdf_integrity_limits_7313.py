"""PDF child failures and actual raster limits remain visible in results."""
from __future__ import annotations

import copy
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
import weakref

import numpy as np
from pypdf import PdfReader, PdfWriter
import pytest

from app.barcode_pdf import BARCODE_MAX_RENDER_BYTES, BARCODE_MAX_RENDER_DIMENSION, _scan_page
from app.paths import AppPaths
from app.pdf_embedded_inspection import analyse_attachments
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, FEHLERMELDUNG, LESESTATUS, service_column_name
from app.task_catalog import STEP_TEMPLATES
from app.tasks.pdf_runtime import _pdf_analysis_worker, _pdf_barcode_worker


def pdf_bytes():
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def host_pdf(path):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    writer.add_attachment("valid.pdf", pdf_bytes())
    writer.add_attachment("broken.pdf", b"%PDF-1.7\nunterminated embedded document")
    writer.write(path)


def test_corrupt_attachment_changes_summary_parent_and_worker_warning_without_losing_rows(tmp_path):
    source = tmp_path / "parent.pdf"
    host_pdf(source)
    original = source.read_bytes()
    row, ok, warning, children = _pdf_analysis_worker((str(source), {
        "pdf_analysis_depth": 5, "_resolved_tools": {},
    }))
    assert ok
    assert row[LESESTATUS] == "Teilweise"
    assert row[service_column_name("Anlagen-Prüfstatus")] == "Fehler"
    assert row[service_column_name("Anzahl PDF-Anlagen")] == 2
    assert "broken.pdf" in row[FEHLERMELDUNG] and "broken.pdf" in warning
    assert "parent.pdf" in warning
    assert len(children) == 2
    statuses = {child[service_column_name("Anlage")]: child[service_column_name("Anlagenstatus")] for child in children}
    assert statuses["valid.pdf"] == "Kein Profil deklariert"
    assert statuses["broken.pdf"].startswith("Lesefehler:")
    assert source.read_bytes() == original


def test_attachment_failure_warns_real_pipeline_and_preserves_main_and_child_exports(tmp_path):
    source_directory = tmp_path / "pdfs"
    source_directory.mkdir()
    source = source_directory / "parent.pdf"
    host_pdf(source)
    original = source.read_bytes()
    output = tmp_path / "analysis.xlsx"
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("PDF attachment warning")
    source_settings = copy.deepcopy(STEP_TEMPLATES["pdf_page_count"])
    source_settings.update(source_directory=str(source_directory), recursive=False, pdf_analysis_depth=5,
                           qpdf_mode="manual", qpdf_path=str(tmp_path / "missing"),
                           poppler_mode="manual", poppler_path=str(tmp_path / "missing"))
    export_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    export_settings.update(output_file_name=str(output), overwrite=True, include_run_info=False, sheets=[
        {"input": "source", "sheet_name": "Parents", "selected_columns": [DATEINAME, LESESTATUS, FEHLERMELDUNG]},
        {"input": "sheet_2", "sheet_name": "Children", "selected_columns": [service_column_name("Anlage"), service_column_name("Anlagenstatus")]},
    ])
    scenario["steps"] = [
        {"id": "analysis", "name": "Analyse", "type": "pdf_page_count", "output": "analysis", "inputs": {}, "settings": source_settings},
        {"id": "excel", "name": "Excel", "type": "excel_export", "output": "excel",
         "inputs": {"source": "analysis", "sheet_2": "analysis__Anlagen"}, "settings": export_settings},
    ]
    runner = ScenarioRunner(repository, paths, scenario, run_id="pdf_attachment_warning")
    try:
        result = runner.run()
        assert result["status"] == "warning", result
        assert result["steps"][0]["status"] == "warning"
        assert any("broken.pdf" in warning for warning in result["warnings"])
        assert runner.values["analysis"].row_count == 1
        assert runner.values["analysis__Anlagen"].row_count == 2
        assert result["datensatzbilanz"]["status"] == "OK", result["datensatzbilanz"]
        from app.excel_compat import import_openpyxl
        workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
        try:
            assert workbook["Parents"].cell(2, 2).value == "Teilweise"
            children = list(workbook["Children"].iter_rows(min_row=2, values_only=True))
            assert len(children) == 2
            assert any(name == "broken.pdf" and status.startswith("Lesefehler:") for name, status in children)
        finally:
            workbook.close()
        assert source.read_bytes() == original
    finally:
        runner.close()


@pytest.mark.parametrize("password,expected_status", [("secret", "Fehler"), ("", "Geprüft")])
def test_encrypted_attachment_requires_readable_catalog_before_success(tmp_path, password, expected_status):
    child = PdfWriter()
    child.add_blank_page(width=200, height=100)
    child.encrypt(password)
    child_stream = BytesIO()
    child.write(child_stream)
    host = PdfWriter()
    host.add_blank_page(width=200, height=100)
    host.add_attachment("encrypted.pdf", child_stream.getvalue())
    source = tmp_path / "host.pdf"
    host.write(source)
    original = source.read_bytes()
    row, ok, warning, children = _pdf_analysis_worker((str(source), {
        "pdf_analysis_depth": 5, "_resolved_tools": {},
    }))
    assert ok and len(children) == 1
    assert row[service_column_name("Anlagen-Prüfstatus")] == expected_status
    if password:
        assert row[LESESTATUS] == "Teilweise"
        assert "encrypted.pdf" in warning and "kennwortgeschützt" in warning
        assert children[0][service_column_name("Anlagenstatus")].startswith("Lesefehler:")
    else:
        assert row[LESESTATUS] == "Erfolgreich" and not warning
        assert children[0][service_column_name("Anlagenstatus")] == "Kein Profil deklariert"
    assert source.read_bytes() == original


def test_oversized_attachment_is_reported_unchecked_without_reading_its_content():
    class Attachment:
        name = "large.pdf"
        size = 64 * 1024 * 1024 + 1

        @property
        def content(self):
            raise AssertionError("oversized attachment must not be loaded")

    rows, summary = analyse_attachments(SimpleNamespace(attachment_list=[Attachment()]), "parent.pdf", "parent.pdf")
    assert len(rows) == 1
    assert rows[0][service_column_name("Anlagenstatus")] == "Zu groß für Detailprüfung"
    assert summary[service_column_name("Anlagen-Prüfstatus")] == "Begrenzt"
    assert summary[service_column_name("Anzahl PDF-Anlagen")] == 1


def test_attachment_count_limit_propagates_partial_parent_warning(tmp_path, monkeypatch):
    source = tmp_path / "parent.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    writer.add_attachment("first.pdf", pdf_bytes())
    writer.add_attachment("second.pdf", pdf_bytes())
    writer.write(source)
    monkeypatch.setattr("app.pdf_embedded_inspection.MAX_INSPECT_ATTACHMENTS", 1)
    row, ok, warning, children = _pdf_analysis_worker((str(source), {"pdf_analysis_depth": 5, "_resolved_tools": {}}))
    assert ok and len(children) == 1
    assert row[service_column_name("Anlagen-Prüfstatus")] == "Begrenzt"
    assert row[LESESTATUS] == "Teilweise" and "Anzahlgrenze" in warning


class NoHitDecoder:
    def __init__(self):
        self.shapes = []

    def read_barcodes(self, image, **_kwargs):
        self.shapes.append((image.shape, image.nbytes))
        return []


@pytest.mark.parametrize("rotation", [0, 90])
def test_real_oversized_page_stays_within_actual_pixel_limit_even_below_96_dpi(rotation):
    pymupdf = pytest.importorskip("pymupdf")
    document = pymupdf.open()
    try:
        page = document.new_page(width=7000.25, height=70.125)
        page.set_rotation(rotation)
        decoder = NoHitDecoder()
        warnings = []
        assert _scan_page(page, formats=["qr"], format_labels={"qr": "QR Code"}, np=np,
                          pymupdf=pymupdf, zxingcpp=decoder, warnings=warnings) == []
        assert len(decoder.shapes) == 4  # One bounded normal raster and three overlapping zoom regions.
        for shape, sample_bytes in decoder.shapes:
            assert max(shape) <= BARCODE_MAX_RENDER_DIMENSION
            assert sample_bytes <= BARCODE_MAX_RENDER_BYTES
        assert warnings and "begrenzt" in warnings[0] and "61 DPI" in warnings[0]
    finally:
        document.close()


def test_unrenderable_page_is_rejected_before_pixmap_allocation():
    class Page:
        rect = SimpleNamespace(width=1_000_000.0, height=100.0)

        def get_pixmap(self, **_kwargs):
            raise AssertionError("preflight must reject before allocating")

    decoder = NoHitDecoder()
    with pytest.raises(ValueError, match="nicht gerastert"):
        _scan_page(Page(), formats=["qr"], format_labels={"qr": "QR Code"}, np=np,
                   pymupdf=SimpleNamespace(csGRAY=object()), zxingcpp=decoder)
    assert not decoder.shapes


@pytest.mark.parametrize("width,height,channels,stride,message", [
    (6001, 1, 1, 6001, "Bildgrenze"),
    (4000, 4000, 3, 12000, "Speichergrenze"),
    (100, 100, 1, 400000, "Speichergrenze"),
])
def test_actual_pixmap_dimensions_channels_and_stride_are_checked_before_sample_access(width, height, channels, stride, message):
    class Pixmap:
        @property
        def samples_mv(self):
            raise AssertionError("out-of-budget pixels must not be exposed/copied")

    pixmap = Pixmap()
    pixmap.width, pixmap.height, pixmap.n, pixmap.stride = width, height, channels, stride
    page = SimpleNamespace(rect=SimpleNamespace(width=72.0, height=72.0), get_pixmap=lambda **_kwargs: pixmap)
    decoder = NoHitDecoder()
    with pytest.raises(ValueError, match=message):
        _scan_page(page, formats=["qr"], format_labels={"qr": "QR Code"}, np=np,
                   pymupdf=SimpleNamespace(csGRAY=object()), zxingcpp=decoder)
    assert not decoder.shapes


def test_zero_copy_samples_and_previous_pixmap_are_released_before_higher_dpi_retry():
    class Pixmap:
        width = height = 2
        n = 1
        stride = 4

        def __init__(self):
            self.samples_mv = memoryview(bytes([1, 2, 99, 99, 3, 4, 99, 99]))

        @property
        def samples(self):
            raise AssertionError("zero-copy samples_mv must be used")

    class Page:
        rect = SimpleNamespace(width=72.0, height=72.0)

        def __init__(self):
            self.previous = None
            self.dpis = []

        def get_pixmap(self, *, dpi, **_kwargs):
            assert self.previous is None or self.previous() is None
            self.dpis.append(dpi)
            pixmap = Pixmap()
            self.previous = weakref.ref(pixmap)
            return pixmap

    class Decoder:
        calls = 0

        def read_barcodes(self, image, **_kwargs):
            assert image.tolist() == [[1, 2], [3, 4]]
            self.calls += 1
            return [] if self.calls == 1 else [SimpleNamespace(valid=True, format="qr", text="found")]

    page = Page()
    assert _scan_page(page, formats=["qr"], format_labels={"qr": "QR Code"}, np=np,
                      pymupdf=SimpleNamespace(csGRAY=object()), zxingcpp=Decoder()) == [{"type": "QR Code", "value": "found"}]
    assert page.dpis == [200, 300]
    assert page.previous() is None


def test_bounded_real_barcode_scan_marks_worker_partial_and_keeps_detected_code(tmp_path, monkeypatch):
    pymupdf = pytest.importorskip("pymupdf")
    document = pymupdf.open()
    source = tmp_path / "wide.pdf"
    document.new_page(width=7000, height=70)
    document.save(source)
    document.close()
    original = source.read_bytes()
    code_format = object()
    decoder = SimpleNamespace(
        BarcodeFormat=SimpleNamespace(Code39=code_format),
        read_barcodes=lambda image, **_kwargs: [SimpleNamespace(valid=True, format=code_format, text="12345")],
    )
    monkeypatch.setitem(sys.modules, "zxingcpp", decoder)
    rows, ok, has_codes, warning = _pdf_barcode_worker((str(source), {
        "scan_scope": "first", "barcode_code39": True, "barcode_code128": False, "barcode_qr": False,
    }))
    assert ok and has_codes and len(rows) == 1
    assert rows[0][LESESTATUS] == "Teilweise"
    assert "wide.pdf" in warning and "Seite 1" in warning and "begrenzt" in warning
    assert rows[0][FEHLERMELDUNG] == warning
    assert source.read_bytes() == original
