from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.preview_data import prepare_preview_frame, preview_cell_text
from app.storage import ScenarioRepository


class FilterAndExcelPreview43225Tests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "reg43225", "name": "Regression", "steps": [], "options": {}}
        return temp, root, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="reg43225")

    def test_character_count_greater_than_handles_nullable_numeric_columns(self):
        temp, _root, runner = self._runner()
        try:
            runner._init_table_store()
            source = runner._persist_tabular_value(
                pd.DataFrame({"Code": pd.Series([1, 12, 123, None], dtype="Float64")}),
                "length_numeric",
            )
            runner.values["source"] = source
            displayed = prepare_preview_frame(source.head(10))
            self.assertEqual([preview_cell_text(value) for value in displayed["Code"]],
                             ["1.0", "12.0", "123.0", ""])
            # Character-count predicates follow the native float spelling shown
            # by the preview; NULL has the displayed empty spelling.
            for minimum, expected in ((1, [1.0, 12.0, 123.0]), (3, [12.0, 123.0])):
                result = runner._filter_rows({
                    "inputs": {"source": "source"},
                    "output": f"filtered_{minimum}",
                    "settings": {
                        "logic": "and",
                        "keep_matches": True,
                        "conditions": [{"column": "Code", "operator": "length_greater", "value": minimum}],
                    },
                })
                self.assertEqual(result.row_count, len(expected))
                self.assertEqual(runner._store().head(result, 10)["Code"].tolist(), expected)
        finally:
            runner.close()
            temp.cleanup()

    def test_xls_preview_uses_bytes_instead_of_reopening_tmp_path(self):
        temp, root, runner = self._runner()
        try:
            source = root / "tmp.xls"
            source.write_bytes(b"fake-xls-payload")
            runner.preview_mode = True
            runner.preview_row_limit = 100
            runner.preview_file_limit = 10
            runner._init_table_store()

            class FakeSheet:
                name = "Tabelle1"
                _rows = [["Code"], ["A"], ["AB"]]
                nrows = len(_rows)

                def row_values(self, index):
                    return list(self._rows[index])

            class FakeWorkbook:
                nsheets = 1

                def sheet_names(self):
                    return ["Tabelle1"]

                def sheet_by_index(self, _index):
                    return FakeSheet()

                def unload_sheet(self, _index):
                    return None

                def release_resources(self):
                    return None

            calls = []

            def open_workbook(*args, **kwargs):
                calls.append((args, kwargs))
                return FakeWorkbook()

            fake_xlrd = types.SimpleNamespace(open_workbook=open_workbook)
            with patch.dict(sys.modules, {"xlrd": fake_xlrd}):
                result = runner._excel_load({
                    "id": "excel",
                    "type": "excel_load",
                    "output": "excel_data",
                    "settings": {"file": str(source), "header_mode": "first_row", "sheet": ""},
                })

            self.assertEqual(result.row_count, 2)
            self.assertEqual(len(calls), 1)
            args, kwargs = calls[0]
            self.assertEqual(args, ())
            self.assertEqual(kwargs.get("file_contents"), b"fake-xls-payload")
            self.assertTrue(kwargs.get("on_demand"))
        finally:
            runner.close()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
