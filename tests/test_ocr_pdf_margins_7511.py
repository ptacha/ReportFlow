from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from app import ocr_text_search
from app.ocr_backends import OcrPage, TextLine
from app.ocr_text_search import _pdf_raster, page_text, read_document


def _check():
    pass


class _EdgeOcr:
    max_side = 850

    def __init__(self, *, fail=False):
        self.fail = fail
        self.images = []

    def recognize(self, images):
        self.images.extend(images)
        pages = []
        for image in images:
            if self.fail:
                pages.append(OcrPage(status="Fehler", message="OCR-Prüfung fehlgeschlagen"))
                continue
            scale = image.dpi / 72
            edge = TextLine("OCR am Rand", tuple(value * scale for value in (1, 99, 15, 109)))
            interior = TextLine("Innen", tuple(value * scale for value in (20, 99, 40, 109)))
            line = TextLine("OCR am Rand Innen", (edge.box[0], edge.box[1], interior.box[2], edge.box[3]),
                            parts=(edge, interior))
            pages.append(OcrPage((line,), "Windows OCR", "de-DE"))
        return pages


def test_pdf_bitmap_preserves_pixels_dpi_and_unaligned_width(tmp_path, monkeypatch):
    QImage = pytest.importorskip("PySide6.QtGui").QImage
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=113, height=79)
        page.insert_text((5, 20), "Text am Rand", fontsize=10)
        page.draw_rect(pymupdf.Rect(9, 26, 40, 53), fill=(0.2, 0.2, 0.2))
        png, png_scale = _pdf_raster(page, 6000, tmp_path / "reference.png", dpi=72, prefer_bitmap=True)
        monkeypatch.setattr(ocr_text_search, "_MIN_PDF_BITMAP_PIXELS", 1)
        bitmap, bitmap_scale = _pdf_raster(page, 6000, tmp_path / "candidate.png", dpi=72, prefer_bitmap=True)

    assert png.path.suffix == ".png"
    assert bitmap.path.suffix == ".bmp"
    assert png.dpi == bitmap.dpi and png_scale == bitmap_scale
    baseline = QImage(str(png.path))
    candidate = QImage(str(bitmap.path))
    assert baseline.width() == candidate.width() == 113
    assert baseline.dotsPerMeterX() == candidate.dotsPerMeterX()
    assert baseline.dotsPerMeterY() == candidate.dotsPerMeterY()
    grayscale = QImage.Format.Format_Grayscale8
    assert baseline.convertToFormat(grayscale) == candidate.convertToFormat(grayscale)


def test_pdf_bitmap_failed_write_removes_partial_and_retries_png(tmp_path, monkeypatch):
    QImage = pytest.importorskip("PySide6.QtGui").QImage
    monkeypatch.setattr(ocr_text_search, "_MIN_PDF_BITMAP_PIXELS", 1)

    def fail_bitmap(_self, path, format):
        assert format == "BMP"
        Path(path).write_bytes(b"partial")
        return False

    monkeypatch.setattr(QImage, "save", fail_bitmap)
    destination = tmp_path / "raster.png"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=113, height=79)
        image, _scale = _pdf_raster(page, 6000, destination, dpi=72, prefer_bitmap=True)

    assert image.path == destination
    assert destination.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert not destination.with_suffix(".bmp").exists()


def test_pdf_margin_uses_visible_crop_rotation_and_preserves_partly_clipped_glyphs(tmp_path):
    path = tmp_path / "Rand.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=250, height=300)
        page.insert_text((18, 80), "CLIPPED", fontsize=11)
        page.insert_text((22, 105), "CLOSE", fontsize=11)
        page.insert_text((30, 130), "FAR", fontsize=11)
        page.insert_text((1, 150), "X", fontsize=11)
        page.insert_text((21, 180), "HIDDEN", fontsize=11, render_mode=3)
        page.insert_text((21, 210), "INVISIBLE", fontsize=11, fill_opacity=0)
        page.set_cropbox(pymupdf.Rect(20, 40, 220, 270))
        page.set_rotation(90)
        pdf.save(path)

    engine = _EdgeOcr()
    settings = {"ocr_check_text_margins": True, "ocr_text_mode": "native"}
    page, = read_document(path, ".pdf", settings, engine, tmp_path, _check)
    assert not engine.images
    assert (page.margin_geometry.width, page.margin_geometry.height) == (230, 200)
    assert page.margin_geometry.units_per_mm_y == pytest.approx(72 / 25.4)
    words = {word.text: word.box for word in page.margin_lines}
    assert set(words) == {"CLIPPED", "CLOSE", "FAR"}
    assert words["CLIPPED"][1] == 0
    assert words["CLOSE"][1] == pytest.approx(2)
    assert words["FAR"][1] == pytest.approx(10)


def test_pdf_margin_uses_physical_points_for_rotated_user_unit_page(tmp_path):
    path = tmp_path / "UserUnit.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=250, height=300)
        page.insert_text((21, 50), "Corner", fontsize=11)
        page.set_cropbox(pymupdf.Rect(20, 40, 220, 270))
        page.set_rotation(90)
        pdf.xref_set_key(page.xref, "UserUnit", "2")
        pdf.save(path)

    page, = read_document(path, ".pdf", {"ocr_check_text_margins": True, "ocr_text_mode": "native"},
                          _EdgeOcr(), tmp_path, _check)
    assert (page.margin_geometry.width, page.margin_geometry.height) == (460, 400)
    word, = page.margin_lines
    assert word.text == "Corner"
    assert word.box[1] == pytest.approx(2)
    assert page.margin_geometry.width - word.box[2] == pytest.approx(2.78748, abs=0.0001)


def test_small_raster_at_edge_triggers_ocr_once_and_keeps_word_positions(tmp_path):
    path = tmp_path / "Kleine-Randbeschriftung.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=300, height=400)
        page.insert_text((32, 60), "Text im PDF", fontsize=11)
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, 23, 13, bytes([230]) * 23 * 13, False)
        page.insert_image(pymupdf.Rect(0, 99, 23, 112), pixmap=pixmap)
        pdf.save(path)

    engine = _EdgeOcr()
    previous, = read_document(path, ".pdf", {}, engine, tmp_path, _check)
    assert previous.margin_geometry is None
    assert previous.margin_lines is None
    assert page_text(previous.result) == "Text im PDF"
    assert not engine.images

    settings = {"ocr_check_text_margins": True, "ocr_text_margin_mm": 1}
    page, = read_document(path, ".pdf", settings, engine, tmp_path, _check)
    assert len(engine.images) == 1
    assert engine.images[0].dpi < 300
    assert page.margin_geometry.width == 300
    assert not page.result.status
    assert page_text(page.result).splitlines() == ["Text im PDF", "OCR am Rand Innen"]
    words = {word.text: word.box for word in page.margin_lines}
    assert words["OCR am Rand"] == pytest.approx((1, 99, 15, 109))
    assert words["Innen"] == pytest.approx((20, 99, 40, 109))

    native_only, = read_document(path, ".pdf", {**settings, "ocr_text_mode": "native"}, engine, tmp_path, _check)
    assert native_only.result.status == "Teilweise geprüft"
    assert len(engine.images) == 1

    failed, = read_document(path, ".pdf", settings, _EdgeOcr(fail=True), tmp_path, _check)
    assert failed.result.status == "Teilweise geprüft"
    assert failed.result.message == "OCR-Prüfung fehlgeschlagen"
    assert {word.text for word in failed.margin_lines} == {"Text", "im", "PDF"}
