from __future__ import annotations

import csv
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pymupdf
import zxingcpp


DAMAGED = "Code 128 (beschädigt)"
QR_MIXED = "https://example.test/reportflow/mixed"
QR_LARGE = "https://example.test/reportflow/above-limit"
PAGE_HITS = {
    1: {("Code 128", "INTACT-128-A"), ("Code 39", "INTACT-39-A"), (DAMAGED, "AB-42X"), ("QR Code", QR_MIXED)},
    2: {(DAMAGED, ""), (DAMAGED, "LONG-PART.92071")},
    3: set(),
    4: {("QR Code", QR_LARGE)},
    5: set(),
}
ALL_TYPES = {
    "barcode_code39": True,
    "barcode_code128": True,
    "barcode_damaged_code128": True,
    "barcode_qr": True,
}


def _new_page(document: pymupdf.Document, title: str, subtitle: str) -> pymupdf.Page:
    page = document.new_page(width=460, height=530)
    page.draw_rect(pymupdf.Rect(0, 0, page.rect.width, 72), color=None, fill=(0.91, 0.94, 0.97))
    page.insert_text((32, 24), "REPORTFLOW 7.5.1.2  /  BARCODE-TEST", fontsize=9, color=(0.23, 0.34, 0.47))
    page.insert_text((32, 48), title, fontname="hebo", fontsize=20, color=(0.12, 0.22, 0.34))
    page.insert_text((32, 98), subtitle, fontsize=11)
    page.insert_text((32, 507), f"Testseite {page.number + 1} von 5", fontsize=9, color=(0.32, 0.37, 0.41))
    return page


def _linear_code_edges(
    value: str,
    barcode_format: zxingcpp.BarcodeFormat,
    *,
    remove_start: bool = False,
    remove_stop: bool = False,
) -> np.ndarray:
    barcode = zxingcpp.create_barcode(value, barcode_format)
    image = np.asarray(zxingcpp.write_barcode_to_image(barcode))
    row = image[image.shape[0] // 2] == 0
    edges = np.flatnonzero(np.diff(np.r_[False, row, False]))
    # Each Code 39 symbol contains five dark bars. Remove the actual guard's
    # five bars and the intervening gap, while leaving the data pattern exact.
    first_edge = 10 if remove_start else 0
    last_edge = len(edges) - (10 if remove_stop else 0)
    return edges[first_edge:last_edge] - edges[first_edge]


def _linear_code(
    page: pymupdf.Page,
    value: str,
    barcode_format: zxingcpp.BarcodeFormat,
    x: float,
    y: float,
    *,
    remove_start: bool = False,
    remove_stop: bool = False,
    vertical: bool = False,
    module: float = 1.15,
) -> None:
    edges = _linear_code_edges(value, barcode_format, remove_start=remove_start, remove_stop=remove_stop)
    height = 36
    shape = page.new_shape()
    for left, right in edges.reshape(-1, 2):
        if vertical:
            rect = pymupdf.Rect(x, y - right * module, x + height, y - left * module)
        else:
            rect = pymupdf.Rect(x + left * module, y, x + right * module, y + height)
        shape.draw_rect(rect)
    shape.finish(color=None, fill=(0, 0, 0))
    shape.commit()


def _guardless_wide_runs(value: str) -> np.ndarray:
    widths = np.diff(_linear_code_edges(value, zxingcpp.BarcodeFormat.Code39Std, remove_start=True, remove_stop=True))
    return widths > np.median(widths)


def _centered_raster_barcode_pdf(widths: np.ndarray, *, blurred_gray: bool = False) -> bytes:
    colors = [65, 130] if blurred_gray else [0, 255]
    row = np.repeat(np.resize(np.array(colors), len(widths)), widths)
    if blurred_gray:
        # Blur across transitions without filling the light gaps between bars.
        padded = np.pad(row, (1, 1), constant_values=colors[1])
        row = (padded[:-2] + 4 * padded[1:-1] + padded[2:]) // 6
    width = max(700, ((row.size + 224) // 25) * 25)
    height = 225
    left = (width - row.size) // 2
    image = np.full((height, width), colors[1], dtype=np.uint8)
    image[75:150, left:left + row.size] = row
    with pymupdf.open() as document:
        page = document.new_page(width=width * 72 / 300, height=height * 72 / 300)
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)
        page.insert_image(page.rect, pixmap=pixmap)
        return document.tobytes(deflate=True)


def _centered_tiny_barcode_pdf(widths: np.ndarray) -> bytes:
    edges = np.r_[0, np.cumsum(widths)]
    with pymupdf.open() as document:
        page = document.new_page(width=180, height=100)
        x = (page.rect.width - edges[-1]) / 2
        shape = page.new_shape()
        for left, right in edges.reshape(-1, 2):
            shape.draw_rect((x + left, 30, x + right, 70))
        shape.finish(color=None, fill=(0, 0, 0))
        shape.commit()
        return document.tobytes()


def _add_human_readable_caption(page: pymupdf.Page, value: str, x: float, y: float, *, module: float = 1.15) -> None:
    barcode = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.Code39)
    image = np.asarray(zxingcpp.write_barcode_to_image(barcode))
    row = image[image.shape[0] // 2] == 0
    edges = np.flatnonzero(np.diff(np.r_[False, row, False]))[10:-10]
    width = (edges[-1] - edges[0]) * module
    font = pymupdf.Font("cour")
    font_size = 10
    for index, character in enumerate(value):
        center = x + width * (index + 0.5) / len(value)
        origin = center - font.text_length(character, fontsize=font_size) / 2
        page.insert_text((origin, y), character, fontname="cour", fontsize=font_size)


def _qr_code(page: pymupdf.Page, value: str, x: int, y: int) -> None:
    code = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.QRCode)
    image = np.asarray(zxingcpp.write_barcode_to_image(code, scale=4))
    height, width = image.shape
    pixmap = pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)
    page.insert_image(pymupdf.Rect(x, y, x + 88, y + 88), pixmap=pixmap)


def write_barcode_sample(destination: Path) -> None:
    with pymupdf.open() as document:
        code39 = zxingcpp.BarcodeFormat.Code39
        code128 = zxingcpp.BarcodeFormat.Code128
        page = _new_page(document, "Vier Barcodes auf einer Seite", "Erwartet: vier Treffer, davon ein beschädigter Code 128.")
        _linear_code(page, "AB-42X", code39, 38, 148, remove_start=True, remove_stop=True)
        _add_human_readable_caption(page, "AB-42X", 38, 197)
        page.insert_text((32, 218), "Code 128 (intakt)  |  INTACT-128-A", fontsize=11)
        _linear_code(page, "INTACT-128-A", code128, 38, 230)
        page.insert_text((32, 300), "Code 39 (intakt)  |  INTACT-39-A", fontsize=11)
        _linear_code(page, "INTACT-39-A", code39, 36, 312, module=1.44)
        page.insert_text((32, 382), "QR Code (intakt)  |  https://example.test/reportflow/mixed", fontsize=11)
        _qr_code(page, QR_MIXED, 32, 392)

        page = _new_page(document, "Kurze und gedrehte Barcodes", "Erwartet: zwei Treffer mit unterschiedlicher Länge.")
        page.insert_text((32, 139), "Code 128 (beschädigt)  |  Q", fontsize=11)
        _linear_code(page, "Q", code39, 38, 152, remove_start=True, remove_stop=True)
        page.insert_text((32, 227), "Code 128 (beschädigt)  |  LONG-PART.92071  |  90 Grad", fontsize=11)
        _linear_code(page, "LONG-PART.92071", code39, 40, 481, remove_start=True, remove_stop=True, vertical=True)

        page = _new_page(document, "Nur ein Begrenzungszeichen fehlt", "Erwartet: kein Treffer als beschädigter Code 128.")
        page.insert_text((32, 142), "Fehlendes Startzeichen  |  MISSING-START", fontsize=11)
        _linear_code(page, "MISSING-START", code39, 38, 154, remove_start=True)
        page.insert_text((32, 246), "Fehlendes Stoppzeichen  |  MISSING-STOP", fontsize=11)
        _linear_code(page, "MISSING-STOP", code39, 38, 258, remove_stop=True)

        page = _new_page(document, "PDF-Seite über dem Größenlimit", "Mit 300 KB übersprungen; ohne Filter wird der QR-Code gelesen.")
        page.insert_text((32, 144), "QR Code  |  https://example.test/reportflow/above-limit", fontsize=11)
        _qr_code(page, QR_LARGE, 32, 159)
        page.insert_text((32, 273), "Eingebettetes Testbild zur Vergrößerung der PDF-Dateigröße", fontsize=10)
        noise = np.random.default_rng(7512).integers(212, 254, size=(900, 900), dtype=np.uint8)
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, 900, 900, noise.tobytes(), False)
        page.insert_image(pymupdf.Rect(34, 287, 224, 477), pixmap=pixmap)

        _new_page(document, "Seite ohne Barcode", "Erwartet: geprüft, kein Barcode erkannt.")
        document.save(destination, deflate=True)


def run_barcode_sample(source: Path, work_directory: Path, *, csv_destination: Path | None = None, **options):
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository
    from app.task_catalog import STEP_TEMPLATES

    data = work_directory / "data"
    paths = AppPaths(work_directory, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    source = source.resolve()
    input_step = {
        "id": "source",
        "name": "Testdatei auswählen",
        "type": "file_list",
        "output": "pdfs",
        "settings": {
            **STEP_TEMPLATES["file_list"],
            "source_directory": str(source.parent),
            "recursive": False,
            "include_extensions": [".pdf"],
            "excluded_paths": [
                {"type": "file", "path": str(sibling)}
                for sibling in source.parent.iterdir()
                if sibling != source and sibling.is_file() and sibling.suffix.lower() == ".pdf"
            ],
        },
    }
    step = {
        "id": "scan",
        "name": "Barcodes erkennen",
        "type": "pdf_barcode_scan",
        "output": "barcodes",
        "inputs": {"source": "pdfs"},
        "settings": {
            **STEP_TEMPLATES["pdf_barcode_scan"],
            **ALL_TYPES,
            "scan_scope": "all",
            "pdf_include_page_sizes": False,
            **options,
        },
    }
    export_step = {
        "id": "export",
        "name": "Ergebnisse speichern",
        "type": "csv_table_export",
        "output": "",
        "inputs": {"source": "barcodes"},
        "settings": {"output_file_name": csv_destination.name if csv_destination else "barcode-results.csv", "overwrite": True},
    }
    scenario = {"id": "barcode_7512", "name": "Barcode-Test", "steps": [input_step, step, export_step], "options": {}}
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario)
    try:
        result = runner.run()
        if result["status"] not in {"success", "warning"}:
            raise RuntimeError(result["error"] or result["status"])
        if csv_destination is not None:
            shutil.copyfile(result["result_files"][0], csv_destination)
        return runner.values["barcodes"].iloc[:]
    finally:
        runner.close()


class DamagedBarcodeScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix="rf7512-"))
        self.root = Path(self.directory)
        source = self.root / "pdfs"
        source.mkdir()
        self.sample = source / "mixed-barcodes.pdf"
        write_barcode_sample(self.sample)

    def test_mixed_pdf_task_distinguishes_hits_skipped_and_empty_pages(self) -> None:
        from app.pdf_analysis_levels import PDF_PAGE_BYTE_SIZE
        from app.system_columns import BARCODE_TYP, BARCODE_WERT, FEHLERMELDUNG, LESESTATUS, SEITE

        exported = self.root / "results.csv"
        table = run_barcode_sample(
            self.sample, self.root, csv_destination=exported, pdf_limit_page_size=True, pdf_max_page_kb=300,
        )
        self.assertIn(PDF_PAGE_BYTE_SIZE, table.columns)
        self.assertEqual(len(table), 9)
        for page_number, hits in PAGE_HITS.items():
            page = table[table[SEITE] == page_number]
            self.assertTrue((page[PDF_PAGE_BYTE_SIZE] > 0).all())
            if page_number == 4:
                self.assertEqual(page[LESESTATUS].tolist(), ["Übersprungen"])
                self.assertEqual(page[BARCODE_WERT].tolist(), [""])
                self.assertGreater(page[PDF_PAGE_BYTE_SIZE].iloc[0], 300 * 1024)
                self.assertIn("300 KB", page[FEHLERMELDUNG].iloc[0])
            elif hits:
                self.assertCountEqual(zip(page[BARCODE_TYP], page[BARCODE_WERT]), hits)
                self.assertTrue((page.loc[page[BARCODE_WERT] != "", LESESTATUS] == "Erfolgreich").all())
                ambiguous = page.loc[page[BARCODE_WERT] == ""]
                if page_number == 2:
                    self.assertEqual(ambiguous[LESESTATUS].tolist(), ["Mehrdeutig"])
                    self.assertIn("Q / W", ambiguous[FEHLERMELDUNG].iloc[0])
                else:
                    self.assertTrue(ambiguous.empty)
            else:
                self.assertEqual(page[LESESTATUS].tolist(), ["Kein Barcode erkannt"])

        with exported.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
        self.assertEqual(len(rows), len(table))
        skipped = [row for row in rows if row[LESESTATUS] == "Übersprungen"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0][SEITE], "4")
        self.assertIn("300 KB", skipped[0][FEHLERMELDUNG])

        unrestricted = run_barcode_sample(self.sample, self.root, pdf_limit_page_size=False)
        self.assertNotIn(PDF_PAGE_BYTE_SIZE, unrestricted.columns)
        for page_number, hits in PAGE_HITS.items():
            page = unrestricted[(unrestricted[SEITE] == page_number) & (unrestricted[BARCODE_WERT] != "")]
            self.assertCountEqual(zip(page[BARCODE_TYP], page[BARCODE_WERT]), [hit for hit in hits if hit[1]])

    def test_damaged_option_works_independently_and_rejects_one_sided_damage(self) -> None:
        from app.barcode_pdf import scan_pdf_barcodes

        range_settings = {"scan_scope": "range", "page_start": 1, "page_end": 3}
        damaged_only = dict.fromkeys(ALL_TYPES, False) | {"barcode_damaged_code128": True}
        result = scan_pdf_barcodes(self.sample, {**range_settings, **damaged_only})
        for page in result.pages:
            damaged = {(kind, value) for kind, value in PAGE_HITS[page.page] if kind == DAMAGED}
            self.assertCountEqual([(code["type"], code["value"]) for code in page.codes], damaged)

        normal_only = {**ALL_TYPES, "barcode_damaged_code128": False}
        result = scan_pdf_barcodes(self.sample, {**range_settings, **normal_only})
        for page in result.pages:
            regular = {(kind, value) for kind, value in PAGE_HITS[page.page] if kind != DAMAGED}
            self.assertCountEqual([(code["type"], code["value"]) for code in page.codes], regular)

    def test_exact_page_limit_still_scans_and_oversized_page_is_not_rasterized(self) -> None:
        from app import barcode_pdf

        limit_kb = 300
        limit_bytes = limit_kb * 1024
        settings = {
            **ALL_TYPES,
            "scan_scope": "range",
            "page_start": 1,
            "page_end": 2,
            "pdf_limit_page_size": True,
            "pdf_max_page_kb": limit_kb,
        }
        scanned_pages = []
        real_scan = barcode_pdf._scan_page

        def observe_scan(page, **options):
            scanned_pages.append(page.number)
            return real_scan(page, **options)

        with (
            patch.object(barcode_pdf, "_standalone_page_bytes", side_effect=[limit_bytes, limit_bytes + 1]),
            patch.object(barcode_pdf, "_scan_page", side_effect=observe_scan),
        ):
            result = barcode_pdf.scan_pdf_barcodes(self.sample, settings)
            self.assertEqual(scanned_pages, [0])

        first, second = result.pages
        self.assertEqual(first.page_size_bytes, limit_bytes)
        self.assertEqual(first.skip_reason, "")
        self.assertEqual(len(first.codes), 4)
        self.assertEqual(second.page_size_bytes, limit_bytes + 1)
        self.assertIn("300 KB", second.skip_reason)
        self.assertEqual(second.codes, [])

    def test_table_is_returned_when_every_page_exceeds_limit(self) -> None:
        from app.system_columns import LESESTATUS, SEITE

        table = run_barcode_sample(
            self.sample, self.root, scan_scope="range", page_start=4, page_end=4,
            pdf_limit_page_size=True, pdf_max_page_kb=300,
        )
        self.assertEqual(table[SEITE].tolist(), [4])
        self.assertEqual(table[LESESTATUS].tolist(), ["Übersprungen"])


class DamagedBarcodeGeometryTests(unittest.TestCase):
    def test_pdf_scan_recovers_centered_guardless_barcodes(self) -> None:
        from app.barcode_pdf import scan_pdf_barcodes

        wide_runs = _guardless_wide_runs("KDN-12345678")
        widened_bar = np.where(wide_runs, 24, 8)
        widened_bar[42] = 16  # A single narrow black bar, still narrower than every wide run.
        cases = (
            ("4:1 wide-to-narrow ratio", _centered_raster_barcode_pdf(np.where(wide_runs, 12, 3)),
             "BCJDEGHAMY5U / KDN-12345678"),
            ("single widened bar", _centered_raster_barcode_pdf(widened_bar),
             "BCJDEGHAMY5U / KDN-12345678"),
            ("fine bars require a high-resolution render", _centered_tiny_barcode_pdf(np.where(wide_runs, 0.42, 0.15)),
             "BCJDEGHAMY5U / KDN-12345678"),
            ("blurred dark-on-gray code", _centered_raster_barcode_pdf(
                np.where(_guardless_wide_runs("AB-42X"), 8, 3), blurred_gray=True,
            ), "AB-42X / OHEM81"),
        )
        for description, pdf, candidates in cases:
            with self.subTest(case=description):
                result = scan_pdf_barcodes(pdf, {**ALL_TYPES, "scan_scope": "all"})
                self.assertEqual(len(result.pages), 1)
                self.assertEqual(result.pages[0].codes, [
                    {"type": DAMAGED, "value": "", "orientation_candidates": candidates},
                ])

    def test_text_strokes_with_ambiguous_widths_are_not_a_barcode(self) -> None:
        from app.barcode_damaged import read_damaged_code128

        image = np.full((64, 160), 255, dtype=np.uint8)
        # Widths of five neighboring letter stems and their spaces at 400 DPI.
        edges = 48 + np.cumsum([0, 5, 6, 5, 9, 4, 7, 4, 9, 4])
        for left, right in edges.reshape(-1, 2):
            image[12:50, left:right] = 0
        image[12:50, 20:24] = 0
        image[12:50, 121:127] = 0

        self.assertEqual(read_damaged_code128(image), [])

    def test_plausible_widths_among_nearby_text_strokes_are_not_a_barcode(self) -> None:
        from app.barcode_damaged import read_damaged_code128

        image = np.full((64, 160), 255, dtype=np.uint8)
        edges = 48 + np.cumsum([0, 4, 9, 5, 8, 5, 6, 5, 9, 4])
        for left, right in edges.reshape(-1, 2):
            image[12:50, left:right] = 0
        codes = read_damaged_code128(image)
        self.assertEqual(len(codes), 1)
        self.assertEqual(codes[0].text, "")
        self.assertCountEqual(codes[0].candidate_values, ["/", "+"])

        image[12:50, 20:26] = 0
        image[12:50, 125:130] = 0
        self.assertEqual(read_damaged_code128(image), [])

    def test_short_barcodes_require_bars_of_comparable_height(self) -> None:
        from app.barcode_damaged import read_damaged_code128

        uneven = [(31, 77), (36, 90), (61, 110), (18, 83), (56, 95)]
        for value in ("Q", "+", "/", "%", "$", "0"):
            with self.subTest(value=value):
                barcode = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.Code39)
                encoded = np.asarray(zxingcpp.write_barcode_to_image(barcode))
                row = encoded[encoded.shape[0] // 2] == 0
                edges = np.flatnonzero(np.diff(row, prepend=False, append=False))[10:-10]
                bars = (36 + 3 * (edges - edges[0])).reshape(-1, 2)
                short = np.full((128, 160), 255, dtype=np.uint8)
                for left, right in bars:
                    short[32:56, left:right] = 0
                codes = read_damaged_code128(short)
                self.assertEqual(len(codes), 1)
                self.assertEqual(codes[0].text, "")
                self.assertIn(value, codes[0].candidate_values)
                self.assertEqual(len(codes[0].candidate_values), 2)

                if value == "%":
                    rules = np.full_like(short, 255)
                    for (left, right), (top, bottom) in zip(bars, uneven, strict=True):
                        rules[top:bottom, left:right] = 0
                    self.assertEqual(read_damaged_code128(rules), [])
