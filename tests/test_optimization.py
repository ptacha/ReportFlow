from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.columns import row_is_blank
from app.disk_table import RunTableStore
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


class OptimizationRegressionTests(unittest.TestCase):
    def _environment(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return temp, root, paths, ScenarioRepository(paths)

    def test_147_row_blank_fast_path_preserves_invisible_markers(self):
        self.assertTrue(row_is_blank(["", "   ", "\ufeff", "\u200b"]))
        self.assertFalse(row_is_blank(["", "  Wert  ", ""]))
        self.assertFalse(row_is_blank([0, "", None]))

    def test_148_full_logical_type_map_skips_dataframe_type_scan(self):
        with tempfile.TemporaryDirectory() as temp:
            store = RunTableStore(Path(temp) / "tables.sqlite")
            try:
                frame = pd.DataFrame({"A": ["001", "002"], "B": ["x", "y"]})
                with patch("app.disk_table._special_logical_types", side_effect=AssertionError("type scan must be skipped")):
                    store.append_frame("typed", frame, create=True, logical_types={"A": "text", "B": "text"})
                ref = store.ref("typed")
                self.assertEqual(ref.logical_types, {"A": "text", "B": "text"})
                self.assertEqual(ref.head(2)["A"].tolist(), ["001", "002"])
            finally:
                store.close()

    def test_149_csv_header_normalization_is_not_repeated_per_data_row(self):
        temp, root, paths, repo = self._environment()
        try:
            source = root / "input.csv"
            source.write_text("A;B\n" + "\n".join(f"{index};V{index}" for index in range(250)) + "\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            settings.update({
                "file": str(source),
                "delimiter": ";",
                "discovered_columns": ["A", "B"],
                "selected_columns": ["A", "B"],
            })
            output = root / "out.xlsx"
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{
                    "input": "source", "sheet_name": "Ergebnis", "selected_columns": ["A"],
                    "selected_columns_order": ["A"], "rename_columns": {},
                }],
            })
            scenario = {
                "id": "opt149", "name": "CSV header optimization", "options": {},
                "steps": [
                    {
                        "id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "out",
                        "schema": ["A", "B"], "settings": settings,
                    },
                    {
                        "id": "2", "name": "Excel", "type": "excel_export", "inputs": {"source": "out"},
                        "output": "excel", "schema": ["A"], "settings": excel_settings,
                    },
                ],
            }
            import app.tasks.csv_runtime as csv_runtime
            original = csv_runtime.normalize_column_names
            with patch("app.tasks.csv_runtime.normalize_column_names", wraps=original) as mocked:
                runner = ScenarioRunner(repo, paths, scenario, run_id="opt149_run")
                try:
                    result = runner.run()
                finally:
                    runner.close()
            self.assertEqual(result["status"], "success")
            self.assertLessEqual(mocked.call_count, 3)
        finally:
            temp.cleanup()

    def test_151_excel_wrap_style_is_preserved_after_style_reuse(self):
        from app.excel_compat import import_openpyxl
        temp, root, paths, repo = self._environment()
        try:
            source = root / "wrap.csv"
            output = root / "wrap.xlsx"
            source.write_text('Text\n"Zeile 1\nZeile 2"\n', encoding="utf-8")
            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            csv_settings.update({
                "file": str(source), "delimiter": ";",
                "discovered_columns": ["Text"], "selected_columns": ["Text"],
            })
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{
                    "input": "source", "sheet_name": "Ergebnis", "selected_columns": ["Text"],
                    "selected_columns_order": ["Text"], "rename_columns": {},
                }],
            })
            scenario = {
                "id": "opt151", "name": "Excel wrap", "options": {},
                "steps": [
                    {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Text"], "settings": csv_settings},
                    {"id": "2", "name": "Excel", "type": "excel_export", "inputs": {"source": "a"}, "output": "x", "schema": ["Text"], "settings": excel_settings},
                ],
            }
            runner = ScenarioRunner(repo, paths, scenario, run_id="opt151_run")
            try:
                result = runner.run()
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")
            workbook = import_openpyxl().load_workbook(output, read_only=False, data_only=True)
            try:
                self.assertTrue(workbook["Ergebnis"]["A1"].alignment.wrap_text)
                self.assertTrue(workbook["Ergebnis"]["A2"].alignment.wrap_text)
            finally:
                workbook.close()
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
