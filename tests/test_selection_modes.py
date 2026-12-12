from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository


class SelectionModeTests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "selection_modes", "name": "Selection modes", "steps": [], "options": {}}
        return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario)

    def test_168_join_all_mode_uses_all_columns_even_with_empty_selection(self):
        step = {
            "type": "data_join",
            "inputs": {"left": "L", "right": "R"},
            "settings": {
                "left_columns_mode": "all", "left_columns": [],
                "right_columns_mode": "all", "right_columns": [],
                "right_suffix": "_r",
            },
        }
        self.assertEqual(
            infer_step_schema(step, {"L": ["ID", "Name"], "R": ["ID", "Value"]}),
            ["ID", "Name", "ID_r", "Value"],
        )

    def test_169_join_selected_mode_uses_only_selected_columns(self):
        step = {
            "type": "data_join",
            "inputs": {"left": "L", "right": "R"},
            "settings": {
                "left_columns_mode": "selected", "left_columns": ["Name"],
                "right_columns_mode": "selected", "right_columns": ["Value"],
                "right_suffix": "_r",
            },
        }
        self.assertEqual(infer_step_schema(step, {"L": ["ID", "Name"], "R": ["ID", "Value"]}), ["Name", "Value"])

    def test_170_join_selected_empty_is_runtime_error(self):
        temp, runner = self._runner()
        try:
            runner.values["L"] = runner._store().from_frame(pd.DataFrame({"ID": [1], "Name": ["A"]}), "left")
            runner.values["R"] = runner._store().from_frame(pd.DataFrame({"ID": [1], "Value": ["X"]}), "right")
            step = {
                "type": "data_join", "inputs": {"left": "L", "right": "R"}, "output": "J",
                "settings": {
                    "join_type": "left",
                    "keys": [{"left_column": "ID", "right_column": "ID", "left_transformations": [], "right_transformations": []}],
                    "left_columns_mode": "selected", "left_columns": [],
                    "right_columns_mode": "all", "right_columns": [],
                    "right_suffix": "_right", "name_conflict_action": "suffix", "multiple_matches": "expand",
                },
            }
            with self.assertRaisesRegex(ValueError, "Haupttabelle"):
                runner._data_join(step)
        finally:
            runner.close(); temp.cleanup()

    def test_171_deduplicate_all_mode_uses_all_columns(self):
        temp, runner = self._runner()
        try:
            runner.values["T"] = runner._store().from_frame(
                pd.DataFrame({"A": [1, 1, 1], "B": ["x", "x", "y"]}), "source"
            )
            step = {
                "type": "deduplicate", "inputs": {"source": "T"}, "output": "D",
                "settings": {"deduplication": {
                    "columns_mode": "all", "columns": [], "keep": "first",
                    "trim_strings": False, "case_sensitive": True, "empty_values_as_duplicates": True,
                }},
            }
            result = runner._deduplicate(step).value.head(10)
            self.assertEqual(list(result.itertuples(index=False, name=None)), [(1, "x"), (1, "y")])
        finally:
            runner.close(); temp.cleanup()

    def test_172_deduplicate_selected_mode_uses_selected_key(self):
        temp, runner = self._runner()
        try:
            runner.values["T"] = runner._store().from_frame(
                pd.DataFrame({"A": [1, 1, 2], "B": ["x", "y", "z"]}), "source"
            )
            step = {
                "type": "deduplicate", "inputs": {"source": "T"}, "output": "D",
                "settings": {"deduplication": {
                    "columns_mode": "selected", "columns": ["A"], "keep": "first",
                    "trim_strings": False, "case_sensitive": True, "empty_values_as_duplicates": True,
                }},
            }
            result = runner._deduplicate(step).value.head(10)
            self.assertEqual(list(result.itertuples(index=False, name=None)), [(1, "x"), (2, "z")])
        finally:
            runner.close(); temp.cleanup()

    def test_173_deduplicate_selected_empty_is_runtime_error(self):
        temp, runner = self._runner()
        try:
            runner.values["T"] = runner._store().from_frame(pd.DataFrame({"A": [1, 1]}), "source")
            step = {
                "type": "deduplicate", "inputs": {"source": "T"}, "output": "D",
                "settings": {"deduplication": {"columns_mode": "selected", "columns": [], "keep": "first"}},
            }
            with self.assertRaisesRegex(ValueError, "Schlüsselspalte"):
                runner._deduplicate(step)
        finally:
            runner.close(); temp.cleanup()

    def test_174_excel_empty_selection_is_runtime_error(self):
        temp, runner = self._runner()
        try:
            ref = runner._store().from_frame(pd.DataFrame({"A": [1], "B": [2]}), "source")
            with self.assertRaisesRegex(ValueError, "mindestens eine Spalte"):
                runner._excel_output_layout(ref, {"selected_columns": [], "rename_columns": {}})
        finally:
            runner.close(); temp.cleanup()

    def test_175_excel_empty_selection_has_no_inferred_output_schema(self):
        step = {
            "type": "excel_export", "inputs": {"source": "T"},
            "settings": {"sheets": [{"input": "source", "sheet_name": "X", "selected_columns": []}]},
        }
        self.assertEqual(infer_step_schema(step, {"T": ["A", "B"]}), [])


if __name__ == "__main__":
    unittest.main()
