from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.excel_snapshot import is_transient_excel_path, read_excel_snapshot
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


class ExcelSnapshot43226Tests(unittest.TestCase):
    def test_xlsx_snapshot_reader_reads_from_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "source.xlsx"
            pd.DataFrame({"Code": ["A", "AB"]}).to_excel(path, index=False)
            frame = read_excel_snapshot(path, sheet_name=0, dtype=object, keep_default_na=False)
            self.assertEqual(frame["Code"].tolist(), ["A", "AB"])

    def test_transient_office_files_are_recognized(self):
        self.assertTrue(is_transient_excel_path("~$Report.xlsx"))
        self.assertTrue(is_transient_excel_path(".~lock.Report.xlsx#"))
        self.assertTrue(is_transient_excel_path(".Report.0123456789abcdef.tmp.xlsx"))
        self.assertFalse(is_transient_excel_path("Report.xlsx"))
        self.assertFalse(is_transient_excel_path("tmp.xls"))

    def test_xlsx_scenario_preview_reads_real_workbook_successfully(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        try:
            source = root / "source.xlsx"
            pd.DataFrame({"Code": ["A", "AB", "ABC"]}).to_excel(source, index=False)
            paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
            paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
            paths.logs_dir.mkdir(parents=True, exist_ok=True)
            scenario = {"id": "xlsx_preview", "name": "XLSX Preview", "steps": [], "options": {}}
            runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="xlsx_preview")
            runner.preview_mode = True
            runner.preview_row_limit = 100
            runner.preview_file_limit = 10
            runner._init_table_store()
            result = runner._excel_load({
                "id": "excel",
                "type": "excel_load",
                "output": "excel_data",
                "settings": {"file": str(source), "header_mode": "first_row", "sheet": ""},
            })
            self.assertEqual(result.row_count, 3)
            self.assertEqual(runner._store().head(result, 10)["Code"].tolist(), ["A", "AB", "ABC"])
            runner.close()
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
