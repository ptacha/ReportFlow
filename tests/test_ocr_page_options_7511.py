import os

import pymupdf
import pytest

from app.document_outputs import document_outputs
from app.models import new_step
from app.ocr_backends import OcrPage
from app.ocr_text_search import ocr_result_columns, page_text, read_document, validate_ocr_settings
from app.pdf_analysis_levels import PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT
from app.task_catalog import STEP_TEMPLATES


class RecordingOcr:
    max_side = 6000

    def __init__(self):
        self.dpi = []

    def recognize(self, images):
        self.dpi.extend(image.dpi for image in images)
        return [OcrPage(source="Windows OCR") for _image in images]


def _new_mm_page(document, width, height):
    return document.new_page(width=width * 72 / 25.4, height=height * 72 / 25.4)


@pytest.mark.parametrize("settings_override, expected_recognized", [
    ({"ocr_page_size": "a4"}, 1),
    ({}, 2),
])
@pytest.mark.parametrize("dpi", [200, 300])
def test_size_cap_uses_both_sides_and_prevents_ocr_before_rendering(tmp_path, settings_override, expected_recognized, dpi):
    source = tmp_path / "Formate.pdf"
    with pymupdf.open() as document:
        _new_mm_page(document, 210, 297)
        _new_mm_page(document, 420, 297)
        _new_mm_page(document, 420, 594)
        document.save(source)

    engine = RecordingOcr()
    pages = list(read_document(source, ".pdf", {
        **STEP_TEMPLATES["ocr_text_search"], **settings_override, "ocr_text_mode": "always", "ocr_pdf_dpi": dpi,
    }, engine, tmp_path, lambda: None))

    assert [page.page_format for page in pages] == ["A4", "A3", "A2"]
    assert pages[1].page_size == "42,0 × 29,7"
    assert [page.used_raster for page in pages] == [True] * expected_recognized + [False] * (3 - expected_recognized)
    assert [page.size_skipped for page in pages] == [not page.used_raster for page in pages]
    assert engine.dpi == [dpi] * expected_recognized


def test_size_cap_preserves_the_pdf_layer_and_the_skip_message(tmp_path):
    source = tmp_path / "Grosse-Seite.pdf"
    with pymupdf.open() as document:
        page = _new_mm_page(document, 420, 297)
        background = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 12, 12), False)
        background.clear_with(255)
        page.insert_image(page.rect, pixmap=background)
        page.insert_text((30, 70), "Vorhandener PDF-Text")
        document.save(source)

    engine = RecordingOcr()
    settings = {"ocr_page_size": "a4", "ocr_check_text_margins": True, "ocr_search_terms": "Vorhandener"}
    (page,) = read_document(source, ".pdf", settings, engine, tmp_path, lambda: None)
    assert page_text(page.result) == "Vorhandener PDF-Text"
    assert page.result.source == "PDF-Textschicht" and page.size_skipped and not page.used_raster
    assert "Seitengröße" in page.result.message and not engine.dpi


def test_new_ocr_task_defaults_to_a3_and_existing_size_choices_survive_round_trip(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from app.ui.dialogs import StepDialog

    app = QApplication.instance() or QApplication(["ReportFlow OCR page sizes"])
    editors = [StepDialog()]
    try:
        created = editors[0]
        created._ensure_base_pages()
        created._type_buttons["ocr_text_search"].click()
        config = created.value()
        assert config["type"] == "ocr_text_search"
        assert config["settings"]["ocr_page_size"] == "a3"
        assert config["settings"]["ocr_text_mode"] == "auto"

        saved_settings = {"source_directory": str(tmp_path), "ocr_search_terms": "Rechnung"}
        configured_all = new_step("ocr_text_search", {**saved_settings, "ocr_page_size": "all"})
        legacy_without_limit = new_step("ocr_text_search", saved_settings)
        legacy_empty_settings = new_step("ocr_text_search")
        for step, expected in (
            (config, "a3"),
            (configured_all, "all"),
            (legacy_without_limit, "all"),
            (legacy_empty_settings, "all"),
        ):
            reopened = StepDialog(step)
            editors.append(reopened)
            widget = reopened._settings_pages["ocr_text_search"].widgets["ocr_page_size"]
            assert widget.currentData() == expected
            assert reopened.value()["settings"]["ocr_page_size"] == expected
    finally:
        for editor in reversed(editors):
            editor.close()
            editor.deleteLater()
        app.processEvents()


def test_size_columns_and_txt_output_are_consistent_with_declared_schema():
    baseline = new_step("ocr_text_search", {"ocr_include_page_text": True})
    limited = new_step("ocr_text_search", {"ocr_page_text_mode": "table", "ocr_page_size": "a3"})
    txt = new_step("ocr_text_search", {"ocr_page_text_mode": "txt", "ocr_include_page_text": True})

    assert PDF_PAGE_FORMAT not in ocr_result_columns(baseline["settings"])
    assert ocr_result_columns(limited["settings"])[-2:] == (PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT)
    assert document_outputs(limited)[0][1][-2:] == [PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT]
    assert document_outputs(txt) == []


def test_invalid_custom_page_dimensions_are_rejected():
    with pytest.raises(ValueError, match="kurze Seite"):
        validate_ocr_settings({
            "ocr_page_size": "custom", "ocr_page_short_mm": 300, "ocr_page_long_mm": 200,
            "ocr_search_terms": "Rechnung",
        })
