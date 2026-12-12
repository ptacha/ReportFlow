from __future__ import annotations

import tempfile
import unittest
from math import cos, radians, sin
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.barcode_matches import BarcodeMatches
from app.barcode_pdf import BarcodePageResult, BarcodeScanResult, scan_pdf_barcodes
from app.paths import AppPaths
from app.pdf_analysis_levels import PDF_IMAGE_CM_SIZE, PDF_IMAGE_DPI, PDF_IMAGE_PIXEL_SIZE, PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT
from app.pdf_source_images import pdf_source_image_values
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.system_columns import (
    ANZAHL_BARCODES,
    BARCODE_NR,
    BARCODE_TYP,
    BARCODE_VORHANDEN,
    BARCODE_WERT,
    DATEINAME,
    DATEINAME_OHNE_ENDUNG,
    FEHLERMELDUNG,
    LESESTATUS,
    PDF_BARCODE_SCHEMA,
    SEITE,
    SEITENANZAHL,
    VOLLSTAENDIGER_PFAD,
)
from app.task_catalog import CREATABLE_TASK_TYPES, STEP_TEMPLATES
from app.texts_de import TYPE_LABELS


class PdfBarcodeTaskTests(unittest.TestCase):
    def test_task_is_registered_with_four_barcode_types(self) -> None:
        self.assertIn("pdf_barcode_scan", CREATABLE_TASK_TYPES)
        self.assertEqual(TYPE_LABELS["pdf_barcode_scan"], "Erkennung von Barcodes in PDF-Dateien")
        settings = STEP_TEMPLATES["pdf_barcode_scan"]
        barcode_keys = sorted(key for key in settings if key.startswith("barcode_"))
        self.assertEqual(barcode_keys, ["barcode_code128", "barcode_code39", "barcode_damaged_code128", "barcode_qr"])
        self.assertTrue(all(settings[key] for key in ("barcode_code128", "barcode_code39", "barcode_qr")))
        self.assertFalse(settings["barcode_damaged_code128"])
        self.assertFalse(settings["pdf_limit_page_size"])
        self.assertFalse(settings["pdf_rescan_after_detection"])
        self.assertTrue(settings["pdf_include_page_sizes"])

    def test_schema_includes_page_dimensions_by_default_and_allows_opting_out(self) -> None:
        step = {"type": "pdf_barcode_scan", "settings": {}, "inputs": {}}
        size_columns = [PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT, PDF_IMAGE_PIXEL_SIZE, PDF_IMAGE_DPI, PDF_IMAGE_CM_SIZE]
        self.assertEqual(infer_step_schema(step, {}), PDF_BARCODE_SCHEMA + size_columns)
        step["settings"]["pdf_include_page_sizes"] = False
        schema = infer_step_schema(step, {})
        self.assertEqual(schema, PDF_BARCODE_SCHEMA)
        self.assertEqual(schema[:3], [DATEINAME, DATEINAME_OHNE_ENDUNG, VOLLSTAENDIGER_PFAD])
        self.assertIn(BARCODE_TYP, schema)
        self.assertIn(BARCODE_WERT, schema)

    def test_reports_source_images_and_page_format_independently_of_scan_passes(self) -> None:
        import numpy as np
        import pymupdf
        import zxingcpp

        with tempfile.TemporaryDirectory(prefix="reportflow_barcode_sizes_") as temp:
            root = Path(temp)
            source = root / "pdfs"
            source.mkdir()
            with pymupdf.open() as document:
                page = document.new_page(width=595, height=842)
                code = zxingcpp.create_barcode("ReportFlow", zxingcpp.BarcodeFormat.QRCode)
                image = np.asarray(zxingcpp.write_barcode_to_image(code, scale=4))
                height, width = image.shape
                pixmap = pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)
                page.insert_image(pymupdf.Rect(40, 40, 122, 122), pixmap=pixmap)
                vector_page = document.new_page(width=204, height=1474)
                vector_page.draw_rect(pymupdf.Rect(20, 30, 100, 130))
                document.save(source / "mixed.scan.pdf")

            paths = AppPaths(root, root / "data", root / "data/scenarios", root / "data/logs", True)
            paths.scenarios_dir.mkdir(parents=True)
            paths.logs_dir.mkdir(parents=True)
            runner = ScenarioRunner(ScenarioRepository(paths), paths, {"id": "page_sizes", "steps": [], "options": {}})
            step = {
                "type": "pdf_barcode_scan",
                "output": "barcodes",
                "settings": {**STEP_TEMPLATES["pdf_barcode_scan"], "source_directory": str(source),
                             "scan_scope": "all", "pdf_include_page_sizes": True},
            }
            try:
                frame = runner._pdf_barcode_scan(step).iloc[:]
                rescan_step = {
                    **step,
                    "output": "barcodes_rescanned",
                    "settings": {**step["settings"], "pdf_rescan_after_detection": True},
                }
                rescanned = runner._pdf_barcode_scan(rescan_step).iloc[:]
            finally:
                runner.close()

            size_columns = [PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT, PDF_IMAGE_PIXEL_SIZE, PDF_IMAGE_DPI, PDF_IMAGE_CM_SIZE]
            self.assertEqual(infer_step_schema(step, {}), PDF_BARCODE_SCHEMA + size_columns)
            self.assertEqual(list(frame.columns), PDF_BARCODE_SCHEMA + size_columns)
            self.assertEqual(frame[SEITE].tolist(), [1, 2])
            self.assertEqual(frame[BARCODE_VORHANDEN].tolist(), [True, False])
            self.assertEqual(frame.iloc[0][BARCODE_WERT], "ReportFlow")
            self.assertEqual(frame[DATEINAME_OHNE_ENDUNG].tolist(), ["mixed.scan", "mixed.scan"])
            self.assertEqual(frame[PDF_PAGE_CM_SIZE].tolist(), ["21,0 × 29,7", "7,2 × 52,0"])
            self.assertEqual(frame[PDF_PAGE_FORMAT].tolist(), ["A4 (Hochformat)", "Sonderformat"])
            self.assertEqual(frame[PDF_IMAGE_PIXEL_SIZE].tolist(), [f"{width} × {height}", ""])
            self.assertEqual(frame[PDF_IMAGE_DPI].tolist(), [f"{width * 72 / 82:.0f}", ""])
            self.assertEqual(frame[PDF_IMAGE_CM_SIZE].tolist(), ["2,9 × 2,9", ""])
            self.assertEqual(rescanned[SEITE].tolist(), [1, 2])
            self.assertEqual(rescanned[BARCODE_VORHANDEN].tolist(), [True, False])
            self.assertEqual(rescanned[size_columns].to_dict("records"), frame[size_columns].to_dict("records"))

    def test_reports_each_placement_of_a_reused_pdf_image(self) -> None:
        import pymupdf

        with pymupdf.open() as document:
            page = document.new_page(width=500, height=360)
            pixmap = pymupdf.Pixmap(pymupdf.csGRAY, 120, 240, bytes(120 * 240), False)
            xref = page.insert_image(pymupdf.Rect(36, 50, 180, 122), pixmap=pixmap, keep_proportion=False)
            page.insert_image(pymupdf.Rect(42, 180, 258, 216), xref=xref, keep_proportion=False, rotate=90)
            page.set_rotation(90)
            self.assertEqual(pdf_source_image_values(page), (
                "1) 120 × 240 | 2) 120 × 240",
                "1) 60 × 240 | 2) 240 × 80",
                "1) 5,1 × 2,5 | 2) 1,3 × 7,6",
            ))

    def test_page_format_tolerance_groups_slightly_trimmed_a4_without_changing_strip(self) -> None:
        import pymupdf

        points_per_cm = 72 / 2.54
        with pymupdf.open() as document:
            document.new_page(width=29.6 * points_per_cm, height=20.7 * points_per_cm)
            document.new_page(width=5.8 * points_per_cm, height=29.7 * points_per_cm)
            pdf = document.tobytes()

        default = scan_pdf_barcodes(pdf, {"scan_scope": "all"})
        strict = scan_pdf_barcodes(pdf, {"scan_scope": "all", "pdf_page_format_tolerance_cm": "0,2"})
        self.assertEqual([page.page_format for page in default.pages], ["A4 (Querformat)", "Sonderformat"])
        self.assertEqual([page.page_format for page in strict.pages], ["Sonderformat", "Sonderformat"])
        for result in (default, strict):
            self.assertEqual([page.page_size_cm for page in result.pages], ["29,6 × 20,7", "5,8 × 29,7"])

    def test_saved_page_format_tolerance_is_capped_without_overlap_between_a9_and_a10(self) -> None:
        import pymupdf

        points_per_cm = 72 / 2.54
        with pymupdf.open() as document:
            for height_cm in (4.4, 4.45, 4.5):
                document.new_page(width=3.15 * points_per_cm, height=height_cm * points_per_cm)
            pdf = document.tobytes()

        expected = ["A10 (Hochformat)", "Sonderformat", "A9 (Hochformat)"]
        for tolerance in ("0,7", "1,0"):
            with self.subTest(tolerance=tolerance):
                result = scan_pdf_barcodes(pdf, {
                    "scan_scope": "all", "pdf_page_format_tolerance_cm": tolerance,
                })
                self.assertEqual([page.page_format for page in result.pages], expected)

    def test_corrective_scan_finds_skewed_code_and_merges_only_same_placement(self) -> None:
        import numpy as np
        import pymupdf
        import zxingcpp

        repeated_value = "4700001234567"
        skewed_value = "4700009876543"
        barcode_format = zxingcpp.BarcodeFormat.Code128

        def barcode_pixmap(value: str) -> pymupdf.Pixmap:
            code = zxingcpp.create_barcode(value, barcode_format)
            image = np.asarray(zxingcpp.write_barcode_to_image(code, scale=4))
            height, width = image.shape
            return pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)

        with pymupdf.open() as document, pymupdf.open() as skewed_source:
            source_page = skewed_source.new_page(width=105, height=20)
            source_page.insert_image(source_page.rect, pixmap=barcode_pixmap(skewed_value), keep_proportion=False)

            page = document.new_page(width=300, height=350)
            repeated = barcode_pixmap(repeated_value)
            page.insert_image(pymupdf.Rect(28, 35, 133, 55), pixmap=repeated, keep_proportion=False)
            page.insert_image(pymupdf.Rect(34, 143, 139, 163), pixmap=repeated, keep_proportion=False)
            skewed_rect = pymupdf.Rect(200, 185, 247, 292)
            page.show_pdf_page(skewed_rect, skewed_source, 0, rotate=75)
            for dpi in (200, 300):
                with self.subTest(dpi=dpi):
                    pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
                    raster = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(pixmap.height, pixmap.width)
                    uncorrected = zxingcpp.read_barcodes(
                        raster, formats=[barcode_format], try_rotate=True, try_downscale=True, try_invert=True,
                    )
                    self.assertCountEqual([code.text for code in uncorrected], [repeated_value, repeated_value])

            page = document.new_page(width=300, height=350)
            page.show_pdf_page(skewed_rect, skewed_source, 0, rotate=75)
            pdf = document.tobytes()

        settings = {"scan_scope": "all", "barcode_code39": False, "barcode_qr": False}
        default = scan_pdf_barcodes(pdf, settings)
        repeated_code = {"type": "Code 128", "value": repeated_value}
        skewed_code = {"type": "Code 128", "value": skewed_value}
        self.assertEqual(default.pages[0].codes, [repeated_code, repeated_code])
        self.assertEqual(default.pages[1].codes, [skewed_code])

        rescanned = scan_pdf_barcodes(pdf, {**settings, "pdf_rescan_after_detection": True})
        self.assertCountEqual(rescanned.pages[0].codes, [repeated_code, repeated_code, skewed_code])
        self.assertEqual(rescanned.pages[1].codes, [skewed_code])

    def test_zoom_pass_finds_a_small_code_on_a_long_page(self) -> None:
        import numpy as np
        import pymupdf
        import zxingcpp

        def barcode_pixmap(value: str) -> pymupdf.Pixmap:
            code = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.Code128)
            image = np.asarray(zxingcpp.write_barcode_to_image(code, scale=4))
            height, width = image.shape
            return pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)

        small_code = {"type": "Code 128", "value": "4700001234501"}
        clear_code = {"type": "Code 128", "value": "4700001234502"}
        with pymupdf.open() as document:
            for already_has_code in (False, True):
                page = document.new_page(width=250, height=1200)
                page.insert_image(pymupdf.Rect(35.33, 1100.23, 77.33, 1103.23),
                                  pixmap=barcode_pixmap(small_code["value"]), keep_proportion=False)
                if already_has_code:
                    # The clear code is inside both zoom regions and should still be reported only once.
                    page.insert_image(pymupdf.Rect(35, 550, 122, 564),
                                      pixmap=barcode_pixmap(clear_code["value"]), keep_proportion=False)
            pdf = document.tobytes()

        settings = {"scan_scope": "all", "barcode_code39": False, "barcode_qr": False}
        default = scan_pdf_barcodes(pdf, settings)
        self.assertEqual([page.codes for page in default.pages], [[small_code], [clear_code]])

        rescanned = scan_pdf_barcodes(pdf, {**settings, "pdf_rescan_after_detection": True})
        self.assertEqual([page.codes for page in rescanned.pages], [[small_code], [clear_code, small_code]])

    def test_black_and_white_retry_recovers_dark_and_light_low_contrast_codes(self) -> None:
        import numpy as np
        import pymupdf
        import zxingcpp

        value = "4700001234513"
        barcode = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.Code128)
        normal = np.asarray(zxingcpp.write_barcode_to_image(barcode, scale=3))
        height, width = normal.shape
        with pymupdf.open() as document:
            for bars, background in ((62, 70), (170, 180)):
                image = np.where(normal == 0, bars, background).astype(np.uint8)
                pixmap = pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)
                page = document.new_page(width=130, height=90)
                page.insert_image(pymupdf.Rect(20, 20, 105, 45), pixmap=pixmap, keep_proportion=False)
            pdf = document.tobytes()

        result = scan_pdf_barcodes(pdf, {"scan_scope": "all"})
        expected = [{"type": "Code 128", "value": value}]
        self.assertEqual([page.codes for page in result.pages], [expected, expected])

    def test_rescue_pass_reads_a_steep_linear_code_once(self) -> None:
        import numpy as np
        import pymupdf
        import zxingcpp

        value = "8700001234567"
        barcode = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.Code128)
        image = np.asarray(zxingcpp.write_barcode_to_image(barcode, scale=4))
        height, width = image.shape
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, width, height, image.tobytes(), False)
        label_width, label_height = 85, 8
        angle = 42
        theta = radians(angle)
        rotated_width = label_width * cos(theta) + label_height * sin(theta)
        rotated_height = label_width * sin(theta) + label_height * cos(theta)
        with pymupdf.open() as document, pymupdf.open() as label:
            source = label.new_page(width=label_width, height=label_height)
            source.insert_image(source.rect, pixmap=pixmap, keep_proportion=False)
            page = document.new_page(width=164.16, height=842.16)
            target = pymupdf.Rect(10, 155, 10 + rotated_width, 155 + rotated_height)
            page.show_pdf_page(target, label, 0, rotate=angle)
            result = scan_pdf_barcodes(document.tobytes(), {})

        self.assertEqual(result.pages[0].codes, [{"type": "Code 128", "value": value}])

    def test_corrective_pass_merges_overlapping_reports_of_one_linear_barcode(self) -> None:
        value = "4700000000031"
        corner_names = ("top_left", "top_right", "bottom_right", "bottom_left")

        def detection(corners: list[tuple[float, float]]) -> SimpleNamespace:
            position = SimpleNamespace(**{
                name: SimpleNamespace(x=x, y=y) for name, (x, y) in zip(corner_names, corners, strict=True)
            })
            return SimpleNamespace(format="code128", text=value, position=position)

        def page_point(x: float, y: float) -> tuple[float, float]:
            return x, y

        initial_corners = [(307.45, 415.13), (337.45, 265.11), (318.02, 260.71), (288.08, 410.4)]
        first_line = [(302.06, 413.91), (347.12, 267.89), (341.99, 266.59), (296.92, 412.62)]
        second_line = [(296.64, 411.66), (341.45, 266.43), (339.86, 265.94), (295.04, 411.17)]
        adjacent_corners = [(x + 30, y) for x, y in initial_corners]
        expected = {"type": "Code 128", "value": value}

        matches = BarcodeMatches({"code128": "Code 128"})
        matches.add([detection(initial_corners)], page_point)
        matches.add([detection(first_line), detection(second_line)], page_point)
        self.assertEqual(matches.results, [expected])

        matches.add([detection(adjacent_corners)], page_point)
        self.assertEqual(matches.results, [expected, expected])

    def test_runtime_keeps_pdf_without_code_and_expands_multiple_codes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="reportflow_barcode_test_") as temp:
            root = Path(temp)
            source = root / "pdfs"
            source.mkdir()
            first = source / "a.pdf"
            second = source / "b.pdf"
            first.write_bytes(b"dummy")
            second.write_bytes(b"dummy")
            paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
            paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
            paths.logs_dir.mkdir(parents=True, exist_ok=True)
            repo = ScenarioRepository(paths)
            settings = dict(STEP_TEMPLATES["pdf_barcode_scan"])
            settings["source_directory"] = str(source)
            settings["pdf_include_page_sizes"] = False
            scenario = {"id": "barcode", "name": "Barcode", "options": {}, "steps": []}
            runner = ScenarioRunner(repo, paths, scenario, run_id="barcode_run")

            def fake_scan(path: Path, _settings: dict) -> BarcodeScanResult:
                if Path(path).name == "a.pdf":
                    return BarcodeScanResult(
                        page_count=4,
                        pages=[BarcodePageResult(page=1, codes=[
                            {"type": "Code 128", "value": "471100004829"},
                            {"type": "QR Code", "value": "Auftrag-92818"},
                        ])],
                    )
                return BarcodeScanResult(
                    page_count=2,
                    pages=[BarcodePageResult(page=1, codes=[])],
                )

            step = {
                "id": "1",
                "name": "Barcodes",
                "type": "pdf_barcode_scan",
                "inputs": {},
                "output": "barcodes",
                "settings": settings,
            }
            try:
                with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
                    ref = runner._pdf_barcode_scan(step)
                frame = ref.iloc[:]
            finally:
                runner.close()

            self.assertEqual(list(frame.columns), PDF_BARCODE_SCHEMA)
            self.assertEqual(len(frame), 3)
            first_rows = frame.loc[frame[DATEINAME] == "a.pdf"]
            self.assertEqual(first_rows[BARCODE_TYP].tolist(), ["Code 128", "QR Code"])
            self.assertEqual(first_rows[BARCODE_WERT].tolist(), ["471100004829", "Auftrag-92818"])
            self.assertEqual(first_rows[ANZAHL_BARCODES].tolist(), [2, 2])
            self.assertEqual(first_rows[BARCODE_NR].tolist(), [1, 2])
            self.assertTrue(first_rows[BARCODE_VORHANDEN].all())
            self.assertTrue(all(str(value).endswith("a.pdf") for value in first_rows[VOLLSTAENDIGER_PFAD]))
            second_row = frame.loc[frame[DATEINAME] == "b.pdf"].iloc[0]
            self.assertFalse(bool(second_row[BARCODE_VORHANDEN]))
            self.assertEqual(second_row[ANZAHL_BARCODES], 0)
            self.assertEqual(second_row[SEITENANZAHL], 2)
            self.assertEqual(second_row[SEITE], 1)
            self.assertEqual(second_row[LESESTATUS], "Kein Barcode erkannt")
            self.assertEqual(second_row[FEHLERMELDUNG], "")


if __name__ == "__main__":
    unittest.main()
