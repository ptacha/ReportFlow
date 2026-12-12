from __future__ import annotations

from pathlib import Path
import struct
import zlib

from PySide6.QtGui import QImage
import pytest

from app.image_resolution import image_resolutions
from app.ocr_backends import OcrPage, TextLine
from app.ocr_text_margin import text_margin_finding
from app.ocr_text_search import read_document


def _check():
    pass


class _Engine:
    def __init__(self, max_side=6000):
        self.max_side = max_side

    def recognize(self, images):
        pages = []
        for image in images:
            raster = QImage(str(image.path))
            assert not raster.isNull()
            pages.append(OcrPage((TextLine("Randtext", (2, 6, 13, 15)),), "Prüf-OCR"))
        return pages


def _read(path, **settings):
    engine = _Engine(settings.pop("max_side", 6000))
    return list(read_document(path, path.suffix, {"ocr_check_text_margins": True, **settings},
                              engine, path.parent, _check))


def _png(path: Path, width: int, height: int, densities=None):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    data = chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
    if densities:
        data += chunk(b"pHYs", struct.pack(">IIB", *densities))
    data += chunk(b"IDAT", zlib.compress((b"\x00" + b"\xff" * width) * height))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + data + chunk(b"IEND", b""))


def test_anisotropic_png_uses_actual_resampled_dimensions_and_margin_threshold(tmp_path):
    path = tmp_path / "anisotrop.png"
    _png(path, 403, 83, (10_000, 20_000, 1))
    page = _read(path, max_side=100)[0]
    assert page.margin_message == ""
    geometry = page.margin_geometry
    assert (geometry.width, geometry.height) == (100, 20)
    assert geometry.units_per_mm_x == pytest.approx(10 * 100 / 403)
    assert geometry.units_per_mm_y == pytest.approx(20 * 20 / 83)
    finding = text_margin_finding(geometry, page.result.lines, 1.0, _check)
    assert (finding.edges, finding.distance_mm) == (("Links",), 0.806)
    assert text_margin_finding(geometry, page.result.lines, 0.7, _check).edges == ()
    forced = _read(path, max_side=100, ocr_margin_image_dpi=254)[0].margin_geometry
    assert forced.units_per_mm_y == pytest.approx(10 * 20 / 83)


@pytest.mark.parametrize("density", [None, (10_000, 20_000, 0)])
def test_png_without_physical_units_reports_unknown_unless_dpi_given(tmp_path, density):
    path = tmp_path / "ohne-dpi.png"
    _png(path, 200, 100, density)
    page = _read(path)[0]
    assert page.margin_geometry is None and "Keine physische Bildauflösung" in page.margin_message
    assert page.result.lines[0].text == "Randtext"
    page = _read(path, ocr_margin_image_dpi=254)[0]
    assert page.margin_message == ""
    assert page.margin_geometry.units_per_mm_x == page.margin_geometry.units_per_mm_y == 10
    page = _read(path, ocr_check_text_margins=False)[0]
    assert page.margin_geometry is None and page.margin_message == ""


def _exif(orientation: int, dpi: tuple[int, int]) -> bytes:
    rational = 8 + 2 + 4 * 12 + 4
    tags = ((274, 3, orientation), (282, 5, rational), (283, 5, rational + 8), (296, 3, 2))
    return (struct.pack("<2sHIH", b"II", 42, 8, len(tags))
            + b"".join(struct.pack("<HHII", tag, kind, 1, value) for tag, kind, value in tags)
            + struct.pack("<IIIII", 0, dpi[0], 1, dpi[1], 1))


def test_exif_orientation_rotates_geometry_and_anisotropic_axes(tmp_path):
    path = tmp_path / "gedreht.jpg"
    image = QImage(120, 45, QImage.Format.Format_Grayscale8)
    image.fill(255)
    assert image.save(str(path))
    jpeg = path.read_bytes()
    exif = b"Exif\x00\x00" + _exif(6, (254, 508))
    path.write_bytes(jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpeg[2:])
    geometry = _read(path)[0].margin_geometry
    assert (geometry.width, geometry.height) == (45, 120)
    assert (geometry.units_per_mm_x, geometry.units_per_mm_y) == (20, 10)
    smaller = _read(path, max_side=60)[0].margin_geometry
    assert (smaller.width, smaller.height) == (22, 60)
    assert (smaller.units_per_mm_x, smaller.units_per_mm_y) == pytest.approx((20 * 22 / 45, 5))


def _two_frame_tiff(path: Path, second_orientation=1):
    width, height = 80, 60
    tag_count = 13
    directory_size = 2 + tag_count * 12 + 4
    frame_record_size = directory_size + 16
    pixels_at = 8 + 2 * frame_record_size
    data = bytearray(struct.pack("<2sHI", b"II", 42, 8))
    for frame, (x_dpi, y_dpi, unit) in enumerate(((254, 508, 2), (200, 100, 3))):
        rationals_at = 8 + frame * frame_record_size + directory_size
        data += struct.pack("<H", tag_count)
        tags = ((256, 4, width), (257, 4, height), (258, 3, 8), (259, 3, 1), (262, 3, 1),
                (273, 4, pixels_at + frame * width * height), (274, 3, second_orientation if frame == 1 else 1),
                (277, 3, 1), (278, 4, height),
                (279, 4, width * height), (282, 5, rationals_at), (283, 5, rationals_at + 8), (296, 3, unit))
        for tag, kind, value in tags:
            data += struct.pack("<HHII", tag, kind, 1, value)
        data += struct.pack("<IIIII", 8 + frame_record_size if frame == 0 else 0, x_dpi, 1, y_dpi, 1)
    data += b"\x00" * (width * height) + b"\xff" * (width * height)
    path.write_bytes(data)


def test_multipage_tiff_uses_density_of_selected_frame_and_its_unit(tmp_path):
    path = tmp_path / "stapel.tiff"
    _two_frame_tiff(path)
    pages = _read(path)
    assert [page.number for page in pages] == [1, 2]
    assert [(page.margin_geometry.units_per_mm_x, page.margin_geometry.units_per_mm_y) for page in pages] == [(10, 20), (20, 10)]
    pages = _read(path, scan_scope="range", page_start=2, page_end=2)
    assert len(pages) == 1 and pages[0].number == 2
    assert pages[0].margin_geometry == _read(path)[1].margin_geometry


def test_multipage_tiff_rotates_axes_on_selected_frame(tmp_path):
    path = tmp_path / "stapel.tiff"
    _two_frame_tiff(path, second_orientation=6)
    pages = _read(path, scan_scope="range", page_start=2, page_end=2)
    geometry = pages[0].margin_geometry
    assert (geometry.width, geometry.height) == (60, 80)
    assert (geometry.units_per_mm_x, geometry.units_per_mm_y) == (10, 20)


@pytest.mark.parametrize(("suffix", "expected"), [(".jpg", (254, 508)), (".bmp", (254, 508))])
def test_bmp_and_jfif_resolution_metadata(tmp_path, suffix, expected):
    image = QImage(60, 40, QImage.Format.Format_Grayscale8)
    image.fill(255)
    image.setDotsPerMeterX(10_000)
    image.setDotsPerMeterY(20_000)
    path = tmp_path / ("physisch" + suffix)
    assert image.save(str(path))
    assert image_resolutions(path, 1)[0] == pytest.approx(expected)


def test_webp_exif_resolution_excludes_an_absent_or_unitless_density(tmp_path):
    path = tmp_path / "metadaten.webp"
    payload = _exif(1, (300, 400))
    chunk = struct.pack("<4sI", b"EXIF", len(payload)) + payload
    body = b"WEBP" + chunk
    path.write_bytes(struct.pack("<4sI", b"RIFF", len(body)) + body)
    assert image_resolutions(path, 1) == ((300.0, 400.0),)
    path.write_bytes(struct.pack("<4sI4s", b"RIFF", 4, b"WEBP"))
    assert image_resolutions(path, 1) == ()
