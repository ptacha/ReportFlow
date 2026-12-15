from __future__ import annotations

import copy
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def run_self_test(marker_path: str | Path) -> int:
    marker = Path(marker_path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        import pandas  # noqa: F401
        import openpyxl  # noqa: F401
        from PySide6 import QtCore  # noqa: F401

        if getattr(sys, "frozen", False):
            # All runtime readers must be importable from the packaged EXE.
            # Static imports also make accidental PyInstaller omissions visible.
            import access_parser  # noqa: F401
            import construct  # noqa: F401
            import pypdf  # noqa: F401
            import pypdfium2
            import pyodbc  # noqa: F401
            import pymupdf  # noqa: F401
            import tabulate  # noqa: F401
            import xlrd  # noqa: F401
            import zxingcpp  # noqa: F401

            with pypdfium2.PdfDocument.new() as pdf, closing(pdf.new_page(16, 8)) as page:
                with closing(page.render(grayscale=True)) as bitmap:
                    if bitmap.to_numpy().shape != (8, 16):
                        raise RuntimeError("PDFium-Graustufenrasterung fehlgeschlagen")

        from .license_documents import PROJECT_LICENSES, THIRD_PARTY_LICENSES
        if "ReportFlow - AGPLv3" not in PROJECT_LICENSES:
            raise RuntimeError("Eingebettete ReportFlow-Lizenz fehlt")
        if getattr(sys, "frozen", False) and not THIRD_PARTY_LICENSES:
            raise RuntimeError("Eingebettete Drittanbieter-Lizenzen fehlen")

        from .paths import AppPaths
        from .runner import STEP_TEMPLATES, ScenarioRunner
        from .storage import ScenarioRepository

        with tempfile.TemporaryDirectory(prefix="reportflow_selftest_") as temp:
            root = Path(temp)
            source = root / "input.csv"
            output = root / "result.xlsx"
            source.write_text("abc;ABC;Code;Betrag;Text\nlow;UP;001;1,25;=1+1\nlow2;UP2;002;2,50;Normal\n", encoding="utf-8")
            paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
            paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
            paths.logs_dir.mkdir(parents=True, exist_ok=True)
            repo = ScenarioRepository(paths)

            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            # The embedded EXE test intentionally uses the distinct headers
            # "abc" and "ABC" to verify case-sensitive column handling.
            # Automatic CSV inference can treat those headers as ambiguous, so
            # explicitly test the known source format rather than guessing it.
            csv_settings.update({
                "file": str(source),
                "csv_format_mode": "manual",
                "encoding": "utf-8-sig",
                "delimiter": ";",
                "quote_character": '"',
                "header_mode": "first_row",
                "discovered_columns": ["abc", "ABC", "Code", "Betrag", "Text"],
                "selected_columns": ["abc", "ABC", "Code", "Betrag", "Text"],
                "column_name_comparison": "exact",
            })
            convert_settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
            convert_settings.update({"rules": [{"column": "Betrag", "operations": ["to_float"]}], "decimal_separator": ","})
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{
                    "input": "source", "sheet_name": "Ergebnis",
                    "selected_columns": ["ABC", "Code", "Betrag", "Text"],
                    "selected_columns_order": ["ABC", "Code", "Betrag", "Text"],
                    "rename_columns": {"ABC": "UPPER"},
                }],
            })
            scenario = {"id": "selftest", "name": "Self-Test", "options": {}, "steps": [
                {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["abc", "ABC", "Code", "Betrag", "Text"], "settings": csv_settings},
                {"id": "2", "name": "Typ", "type": "convert_data_type", "inputs": {"source": "a"}, "output": "b", "schema": ["abc", "ABC", "Code", "Betrag", "Text"], "settings": convert_settings},
                {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "b"}, "output": "c", "schema": ["UPPER", "Code", "Betrag", "Text"], "settings": excel_settings},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="selftest_run")
            try:
                result = runner.run()
                passthrough = runner.values.get("c")
                passthrough_frame = runner._table_head(passthrough, 2) if passthrough is not None else None
            finally:
                runner.close()
            if result.get("status") != "success" or not output.is_file():
                raise RuntimeError(f"Pipeline-Self-Test fehlgeschlagen: {result.get('status')}: {result.get('stop_reason', '')}")
            if passthrough_frame is None or passthrough_frame["UPPER"].tolist() != ["UP", "UP2"]:
                raise RuntimeError(f"Excel-Weitergabe enthält falsche Werte: {passthrough_frame!r}")
            workbook = openpyxl.load_workbook(output, read_only=False, data_only=False)
            try:
                worksheet = workbook["Ergebnis"]
                rows = list(worksheet.iter_rows(values_only=True))
                formula_type = worksheet["D2"].data_type
            finally:
                workbook.close()
            expected = [("UPPER", "Code", "Betrag", "Text"), ("UP", "001", 1.25, "=1+1"), ("UP2", "002", 2.5, "Normal")]
            if rows != expected or formula_type != "s":
                raise RuntimeError(f"Unerwartetes Excel-Ergebnis: {rows!r}; Texttyp={formula_type!r}")
        marker.write_text("OK\n", encoding="utf-8")
        return 0
    except Exception as exc:
        marker.write_text(f"ERROR\n{type(exc).__name__}: {exc}\n", encoding="utf-8")
        return 1
