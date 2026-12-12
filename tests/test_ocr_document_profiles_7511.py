from __future__ import annotations

from dataclasses import replace

import pymupdf
import pytest

from app import ocr_text_search as ocr
from app.ocr_backends import LocalOcr, OcrPage, TextLine
from app.ocr_text_margin import text_margin_finding


_RECEIPT = "The invoice includes the customer address and the total amount due"


def _check():
    pass


class _Windows:
    max_side = 1000
    supports_bitmap_rotation = True
    shares_orientation_ocr = True

    def __init__(self, render):
        self.render = render
        self.primary_pages = 0
        self.angle_requests = []

    def recognize(self, images, *, orientation, rotations=()):
        if rotations:
            self.angle_requests.extend(rotations)
        else:
            self.primary_pages += len(images)
        return [
            OcrPage(self.render(image, angle), "Windows OCR", "de-DE", has_orientation_metadata=orientation)
            for image, angle in zip(images, rotations or (0,) * len(images), strict=True)
        ]


def _reader(path, settings, backend):
    engine = LocalOcr(work_dir=path.parent, check=_check)
    engine.backend = backend
    page, = ocr.read_document(path, ".pdf", settings, engine, path.parent, _check)
    return page


def _save_hidden_scan(path, count):
    rows = (25, 115, 235, 335)[:count]
    with pymupdf.open() as image_pdf, pymupdf.open() as pdf:
        image_page = image_pdf.new_page(width=400, height=430)
        page = pdf.new_page(width=400, height=430)
        for y in rows:
            image_page.insert_text((5, y), _RECEIPT, fontsize=11)
        raster = image_page.get_pixmap(colorspace=pymupdf.csGRAY)
        page.insert_image(page.rect, pixmap=raster)
        for y in rows:
            page.insert_text((5, y), _RECEIPT, fontsize=11, render_mode=3)
        pdf.save(path)


def test_profile_uses_clean_hidden_coordinates_for_margin_without_primary_ocr(tmp_path):
    path = tmp_path / "scan.pdf"
    _save_hidden_scan(path, 4)
    settings = {"ocr_check_text_margins": True, "ocr_text_margin_mm": 5}
    old_backend = _Windows(lambda image, angle: ())
    _reader(path, settings, old_backend)
    assert old_backend.primary_pages == 1

    backend = _Windows(lambda image, angle: ())
    result = _reader(path, {**settings, "ocr_document_profile": "mixed"}, backend)
    finding = text_margin_finding(result.margin_geometry, result.margin_lines, 5, _check)
    assert result.result.source == "PDF-Textschicht"
    assert "Links" in finding.edges
    assert not result.used_raster and backend.primary_pages == 0


def test_hidden_text_does_not_decide_scan_orientation(tmp_path):
    path = tmp_path / "scan.pdf"
    _save_hidden_scan(path, 4)
    backend = _Windows(lambda image, angle: (TextLine(_RECEIPT, (1, 2, 200, 30)),) if angle == 90 else ())
    page = _reader(path, {
        "ocr_document_profile": "mixed",
        "ocr_check_text_orientation": True,
    }, backend)
    assert page.result.source == "PDF-Textschicht"
    assert page.orientation.source == "Windows OCR"
    assert page.orientation.finding.rotation == 90
    assert backend.primary_pages == 0
    assert backend.angle_requests == [0, 90, 180, 270]


def test_text_merge_keeps_original_overlap_threshold_when_filtering_boxes():
    long_box = TextLine("PDF text", (0, 0, 6, 90))
    nearby = TextLine("Unrelated text", (50, 20, 70, 25))
    exactly_sixty_percent = TextLine("OCR duplicate", (0, 30, 10, 40))
    below_threshold = TextLine("OCR partly overlaps", (0, 30, 10.5, 40))
    touching = TextLine("OCR alongside", (6, 30, 15, 40))
    below = TextLine("OCR below", (0, 90, 12, 100))
    result = ocr._merge_layers(
        (nearby, long_box),
        OcrPage((exactly_sixty_percent, below_threshold, touching, below), "Windows OCR"),
    )
    assert result.lines == (long_box, nearby, below_threshold, touching, below)


@pytest.mark.parametrize(("profile", "primary_pages"), [("digital", 0), ("mixed", 0), ("archive", 1)])
def test_archive_profile_ocr_for_sparse_hidden_layer(tmp_path, profile, primary_pages):
    path = tmp_path / "scan.pdf"
    _save_hidden_scan(path, 3)
    backend = _Windows(lambda image, angle: ())
    page = _reader(path, {"ocr_text_mode": "auto", "ocr_document_profile": profile}, backend)
    assert backend.primary_pages == primary_pages
    assert page.result.lines


@pytest.mark.parametrize("repair_possible", [True, False])
def test_damaged_pdf_text_is_resolved_after_only_one_primary_ocr(tmp_path, monkeypatch, repair_possible):
    path = tmp_path / "damaged.pdf"
    repaired_text = "CASH ACCOUNTS FOR THE YEAR UNDER REVIEW"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=430)
        page.insert_text((5, 65), repaired_text)
        page.insert_text((35, 155), "Payment terms and delivery dates.")
        page.insert_text((35, 255), "The reference includes the department and year.")
        correct = ocr._native_pdf_lines(page)
        pdf.save(path)

    def damaged(page, **_kwargs):
        return (replace(correct[0], text=repaired_text.replace("ACCOUNTS", "\ufffd" * 4)), *correct[1:])

    monkeypatch.setattr(ocr, "_native_pdf_lines", damaged)

    def engine_recognize(image, angle):
        if not repair_possible or angle:
            return ()
        line = correct[0]
        return (replace(line, box=tuple(value * image.dpi / 72 for value in line.box)),)

    backend = _Windows(engine_recognize)
    page = _reader(path, {"ocr_document_profile": "mixed"}, backend)
    assert backend.primary_pages == 1
    assert len(page.result.lines) == len(correct)
    assert page.result.lines[1].text == correct[1].text
    if repair_possible:
        assert page.result.lines[0].text == repaired_text
        assert not page.result.status
    else:
        assert "\ufffd" in page.result.lines[0].text
        assert page.result.status == "Teilweise geprüft"
