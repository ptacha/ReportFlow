from __future__ import annotations

import csv

import numpy as np
import pymupdf
import pytest
import zxingcpp

from app.barcode_pdf import scan_pdf_barcodes
from app.system_columns import ANZAHL_BARCODES, BARCODE_TYP, BARCODE_WERT, FEHLERMELDUNG, LESESTATUS, SEITE
from tests.test_pdf_barcode_scan_7512 import ALL_TYPES, DAMAGED, _add_human_readable_caption, _linear_code, run_barcode_sample


_VALUE = "KDN-10001105"
_REVERSE_VALUE = "DFAAFFFAMY5U"
_SETTINGS = dict.fromkeys(ALL_TYPES, False) | {"barcode_damaged_code128": True, "pdf_include_page_sizes": False}


def _draw_damaged_code(page: pymupdf.Page, *, caption: bool) -> None:
    _linear_code(
        page, _VALUE, zxingcpp.BarcodeFormat.Code39, 52, 124,
        remove_start=True, remove_stop=True,
    )
    if caption:
        _add_human_readable_caption(page, _VALUE, 52, 173)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_damage_with_printed_caption_resolves_both_reading_directions(tmp_path, rotation):
    source = tmp_path / "rotated.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=340, height=280)
        _draw_damaged_code(page, caption=True)
        page.set_rotation(rotation)
        pdf.save(source)

    result = scan_pdf_barcodes(source, _SETTINGS)

    assert len(result.pages) == 1
    assert result.pages[0].codes == [{"type": DAMAGED, "value": _VALUE}]


def test_two_valid_directions_without_caption_are_reported_without_selecting_a_value(tmp_path):
    source = tmp_path / "missing-caption.pdf"
    exported = tmp_path / "uncertain.csv"
    with pymupdf.open() as pdf:
        for rotation in (0, 180):
            page = pdf.new_page(width=340, height=310)
            _draw_damaged_code(page, caption=False)
            _linear_code(page, "VALID-128", zxingcpp.BarcodeFormat.Code128, 52, 225)
            page.set_rotation(rotation)
        pdf.save(source)

    direct = scan_pdf_barcodes(source, {**_SETTINGS, "scan_scope": "all"})
    candidates = " / ".join(sorted((_VALUE, _REVERSE_VALUE)))
    assert [page.codes for page in direct.pages] == [
        [{"type": DAMAGED, "value": "", "orientation_candidates": candidates}],
        [{"type": DAMAGED, "value": "", "orientation_candidates": candidates}],
    ]

    table = run_barcode_sample(source, tmp_path, csv_destination=exported, **{**_SETTINGS, "barcode_code128": True})
    for page_number in (1, 2):
        rows = table[table[SEITE] == page_number]
        assert rows[ANZAHL_BARCODES].tolist() == [2, 2]
        ambiguous = rows[rows[BARCODE_TYP] == DAMAGED].iloc[0]
        assert ambiguous[BARCODE_WERT] == ""
        assert ambiguous[LESESTATUS] == "Mehrdeutig"
        assert candidates in ambiguous[FEHLERMELDUNG]
        intact = rows[rows[BARCODE_TYP] == "Code 128"].iloc[0]
        assert intact[BARCODE_WERT] == "VALID-128"
        assert intact[LESESTATUS] == "Erfolgreich"

    with exported.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter=";"))
    ambiguous = [row for row in rows if row[LESESTATUS] == "Mehrdeutig"]
    assert len(ambiguous) == 2
    assert all(not row[BARCODE_WERT] and candidates in row[FEHLERMELDUNG] for row in ambiguous)


def test_partial_scan_bands_merge_without_merging_an_adjacent_barcode():
    from app.barcode_damaged import _Stripe, _read_line
    from app.barcode_matches import DamagedBarcodeMatches

    encoded = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(_VALUE, zxingcpp.BarcodeFormat.Code39))
    middle = np.asarray(encoded)[encoded.shape[0] // 2] == 0
    boundaries = np.flatnonzero(np.diff(middle, prepend=False, append=False))[10:-10]
    bars = 48 + 2 * (boundaries - boundaries[0])
    image = np.full((160, bars[-1] + 48), 255, dtype=np.uint8)
    for left, right in bars.reshape(-1, 2):
        image[30:85, left:right] = 0
        image[89:144, left:right] = 0

    (line,) = _read_line((image[40] == 0).tobytes())
    matches = DamagedBarcodeMatches()
    for top, bottom in ((36, 50), (66, 81), (101, 125)):
        reading = _Stripe(line, top, bottom, line.left, samples=5).detection(image, transposed=False)
        matches.add([reading], lambda x, y: (x, y))

    assert [row["orientation_candidates"] for row in matches.results] == [
        "DFAAFFFAMY5U / KDN-10001105", "DFAAFFFAMY5U / KDN-10001105",
    ]
