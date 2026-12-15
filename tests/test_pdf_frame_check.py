from __future__ import annotations

import numpy as np
import pymupdf
import pytest

from app.core.execution import ScenarioCancelled
from app.pdf_frame_check import _corner_has_dark_bands, pdf_frame_page_range, read_pdf_frame_check


_MM = 72 / 25.4
_ALL_PAGES = {"pdf_frame_scan_scope": "all"}


def _draw_frame_corners(page, bounds=None, *, positions=None, bands=((6, 2), (2, 6)), gray=0):
    bounds = page.rect if bounds is None else bounds
    offsets = {corner: (0, 0) for corner in range(4)} if positions is None else positions
    for corner, (shift_x, shift_y) in offsets.items():
        right, bottom = bool(corner & 1), bool(corner & 2)
        direction_x, direction_y = (-1 if right else 1), (-1 if bottom else 1)
        x = (bounds.x1 if right else bounds.x0) + direction_x * shift_x * _MM
        y = (bounds.y1 if bottom else bounds.y0) + direction_y * shift_y * _MM
        for width, height in bands:
            box = pymupdf.Rect(x, y, x + direction_x * width * _MM, y + direction_y * height * _MM)
            page.draw_rect(box.normalize(), color=None, fill=(gray / 255,))


def test_frame_page_range_uses_one_based_inclusive_bounds():
    assert list(pdf_frame_page_range({}, 40)) == [0, 1, 2, 3, 4]
    assert list(pdf_frame_page_range({}, 3)) == [0, 1, 2]
    assert list(pdf_frame_page_range({"pdf_frame_scan_scope": "first"}, 6)) == [0]
    assert list(pdf_frame_page_range(_ALL_PAGES, 6)) == list(range(6))
    assert list(pdf_frame_page_range({"pdf_frame_page_start": "3", "pdf_frame_page_end": 6}, 4)) == [2, 3]
    assert not pdf_frame_page_range({"pdf_frame_page_start": 8, "pdf_frame_page_end": 10}, 4)


@pytest.mark.parametrize("settings", [
    {"pdf_frame_scan_scope": "last"},
    {"pdf_frame_page_start": 0},
    {"pdf_frame_page_start": True},
    {"pdf_frame_page_start": float("inf")},
    {"pdf_frame_page_end": 2.4},
    {"pdf_frame_page_start": 4, "pdf_frame_page_end": 3},
])
def test_invalid_frame_page_ranges_are_rejected(settings):
    with pytest.raises(ValueError):
        pdf_frame_page_range(settings, 40)


def test_requires_both_bands_with_at_least_95_percent_dark_pixels():
    corner = np.zeros((96, 96), dtype=bool)
    corner[:24, :72] = True
    assert not _corner_has_dark_bands(corner)
    corner[:72, :24] = True
    horizontal_only = corner[:24, 24:72]
    horizontal_only[:2, :43] = False  # 86 bright pixels leaves 1642 out of 1728 dark.
    assert _corner_has_dark_bands(corner)
    horizontal_only[2, 0] = False
    assert not _corner_has_dark_bands(corner)


def test_counts_only_all_four_visible_black_corners_and_checks_selected_pages(tmp_path):
    path = tmp_path / "frames.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=197.23, height=333.77)
        _draw_frame_corners(page, gray=80)

        page = document.new_page()
        _draw_frame_corners(page, positions={0: (0, 0), 1: (0, 0), 2: (0, 0)})

        page = document.new_page(width=197.23, height=333.77)
        crop = pymupdf.Rect(17.33, 23.50, 160.47, 278.33)
        _draw_frame_corners(page, crop, positions={0: (0.25, 1.5), 1: (2, 0), 2: (0.5, 0.75), 3: (0, 1.5)})
        page.set_cropbox(crop)
        page.set_rotation(90)

        page = document.new_page()
        _draw_frame_corners(page, bands=((6, 2),))

        page = document.new_page()
        _draw_frame_corners(page, gray=81)

        page = document.new_page()
        _draw_frame_corners(page, positions={0: (0, 0), 1: (0, 0), 2: (0, 0), 3: (0, 2.5)})

        page = document.new_page()
        _draw_frame_corners(page)
        page.set_cropbox(pymupdf.Rect(30, 30, 500, 700))
        page.set_rotation(270)

        document.save(path)

    unchanged = path.read_bytes()
    results = [1, 0, 1, 0, 0, 0, 0]
    for index, expected in enumerate(results, start=1):
        settings = {"pdf_frame_page_start": index, "pdf_frame_page_end": index}
        assert read_pdf_frame_check(path, settings, lambda: None) == (7, expected, 1, [])
    assert read_pdf_frame_check(path, {}, lambda: None) == (7, 2, 5, [])
    assert read_pdf_frame_check(path, _ALL_PAGES, lambda: None) == (7, 2, 7, [])
    assert path.read_bytes() == unchanged


def test_page_render_error_is_reported_without_entering_denominator(tmp_path, monkeypatch):
    path = tmp_path / "partly-checkable.pdf"
    with pymupdf.open() as document:
        _draw_frame_corners(document.new_page())
        _draw_frame_corners(document.new_page())
        document.new_page()
        document.save(path)

    original = pymupdf.Page.get_displaylist

    def fail_on_second_page(page, *args, **kwargs):
        if page.number == 1:
            raise RuntimeError("Testfehler")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_displaylist", fail_on_second_page)
    total, matches, checked, errors = read_pdf_frame_check(path, _ALL_PAGES, lambda: None)
    assert (total, matches, checked) == (3, 1, 2)
    assert len(errors) == 1 and "Seite 2" in errors[0] and "Testfehler" in errors[0]


def test_frame_check_propagates_cancellation_and_rejects_protected_pdf(tmp_path):
    path = tmp_path / "protected.pdf"
    with pymupdf.open() as document:
        document.new_page()
        document.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")

    def cancelled():
        raise ScenarioCancelled

    with pytest.raises(ScenarioCancelled):
        read_pdf_frame_check(path, _ALL_PAGES, cancelled)
    with pytest.raises(ValueError, match="kennwortgeschützt"):
        read_pdf_frame_check(path, _ALL_PAGES, lambda: None)
