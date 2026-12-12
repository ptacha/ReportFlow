from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


class DeduplicateHighlight43232Tests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "dedup_highlight", "name": "Dedup highlight", "steps": [], "options": {}}
        return temp, root, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="run_dedup_highlight")

    def test_43232_template_is_opt_in(self):
        self.assertFalse(STEP_TEMPLATES["deduplicate"]["deduplication"]["highlight_duplicates_in_cleaned"])

    def test_43232_cleaned_duplicate_representatives_are_highlighted_in_excel(self):
        temp, root, runner = self._runner()
        try:
            source = runner._store().from_frame(
                pd.DataFrame({
                    "ID": [1, 1, 2, 3, 3, 3],
                    "Text": ["a", "b", "unique", "x", "y", "z"],
                }),
                "source",
            )
            runner.values["T"] = source
            dedup = {
                "type": "deduplicate",
                "name": "Duplikate",
                "inputs": {"source": "T"},
                "output": "D",
                "settings": {"deduplication": {
                    "columns_mode": "selected",
                    "columns": ["ID"],
                    "keep": "first",
                    "trim_strings": False,
                    "case_sensitive": True,
                    "empty_values_as_duplicates": True,
                    "highlight_duplicates_in_cleaned": True,
                    "removed_output": "",
                }},
            }
            outcome = runner._deduplicate(dedup)
            runner.values["D"] = outcome.value

            output = root / "highlight.xlsx"
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output),
                "overwrite": True,
                "include_run_info": False,
                "sheets": [{
                    "input": "source",
                    "sheet_name": "Bereinigte Daten",
                    "selected_columns": ["ID", "Text"],
                    "selected_columns_order": ["ID", "Text"],
                    "rename_columns": {},
                }],
            })
            runner._excel_export({
                "id": "excel",
                "type": "excel_export",
                "inputs": {"source": "D"},
                "output": "X",
                "settings": excel_settings,
            })

            workbook = import_openpyxl().load_workbook(output, read_only=False, data_only=True)
            try:
                ws = workbook["Bereinigte Daten"]
                self.assertEqual([ws.cell(row=i, column=1).value for i in range(2, 5)], [1, 2, 3])
                for row in (2, 4):
                    for column in (1, 2):
                        self.assertEqual(ws.cell(row=row, column=column).fill.fill_type, "solid")
                        self.assertEqual(ws.cell(row=row, column=column).fill.fgColor.rgb, "FFFFE3E3")
                for column in (1, 2):
                    self.assertIsNone(ws.cell(row=3, column=column).fill.fill_type)
            finally:
                workbook.close()
        finally:
            runner.close()
            temp.cleanup()

    def test_43232_remove_all_duplicates_has_no_marked_rows(self):
        temp, _root, runner = self._runner()
        try:
            runner.values["T"] = runner._store().from_frame(
                pd.DataFrame({"ID": [1, 1, 2]}), "source"
            )
            outcome = runner._deduplicate({
                "type": "deduplicate",
                "inputs": {"source": "T"},
                "output": "D",
                "settings": {"deduplication": {
                    "columns_mode": "selected", "columns": ["ID"], "keep": "none",
                    "trim_strings": False, "case_sensitive": True,
                    "empty_values_as_duplicates": True,
                    "highlight_duplicates_in_cleaned": True,
                    "removed_output": "",
                }},
            })
            self.assertEqual(outcome.value.head(10)["ID"].tolist(), [2])
            self.assertNotIn(outcome.value.table_name, runner._excel_row_highlights)
        finally:
            runner.close()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
