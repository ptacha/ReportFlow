from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


class ReplacementSortingMatrix43238Tests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "matrix", "name": "Matrix", "steps": [], "options": {}}
        return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="matrix")

    @staticmethod
    def _source(runner, frame):
        ref = runner._persist_tabular_value(frame, "src")
        runner.values["src"] = ref
        return ref

    def test_replacement_case_sensitive_and_case_insensitive(self):
        for case_sensitive, expected in (
            (True, ["X", "alpha", "ALPHA", "Beta"]),
            (False, ["X", "X", "X", "Beta"]),
        ):
            temp, runner = self._runner()
            try:
                self._source(runner, pd.DataFrame({"Code": ["Alpha", "alpha", "ALPHA", "Beta"]}))
                result = runner._replace_column_values({
                    "inputs": {"source": "src"}, "output": "out",
                    "settings": {"case_sensitive": case_sensitive, "rules": [
                        {"column": "Code", "old_value": "Alpha", "new_value": "X"},
                    ]},
                }).head(20)
                self.assertEqual(result["Code"].tolist(), expected)
            finally:
                runner.close(); temp.cleanup()

    def test_replacement_unicode_casefold(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Text": ["Straße", "STRASSE", "strasse", "Strauß"]}))
            result = runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"case_sensitive": False, "rules": [
                    {"column": "Text", "old_value": "STRASSE", "new_value": "X"},
                ]},
            }).head(20)
            self.assertEqual(result["Text"].tolist(), ["X", "X", "X", "Strauß"])
        finally:
            runner.close(); temp.cleanup()

    def test_replacement_empty_delete_and_sequential_rules(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Code": [None, "", " ", "A", "B"]}))
            result = runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"case_sensitive": True, "rules": [
                    {"column": "Code", "old_value": "", "new_value": "EMPTY"},
                    {"column": "Code", "old_value": "A", "new_value": "B"},
                    {"column": "Code", "old_value": "B", "new_value": ""},
                ]},
            }).head(20)
            actual = [None if pd.isna(value) else value for value in result["Code"].tolist()]
            self.assertEqual(actual, ["EMPTY", "EMPTY", " ", None, None])
        finally:
            runner.close(); temp.cleanup()

    def test_replacement_derived_column_multiple_rules(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Code": ["A", "B", "C"]}))
            result = runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"case_sensitive": True, "rules": [
                    {"column": "Code", "target_column": "Label", "old_value": "A", "new_value": "Alpha"},
                    {"column": "Code", "target_column": "Label", "old_value": "B", "new_value": "Beta"},
                ]},
            }).head(20)
            self.assertEqual(result["Code"].tolist(), ["A", "B", "C"])
            self.assertEqual(result["Label"].tolist(), ["Alpha", "Beta", "C"])
        finally:
            runner.close(); temp.cleanup()

    def test_replacement_integer_boolean_and_date_preserve_types(self):
        temp, runner = self._runner()
        try:
            frame = pd.DataFrame({
                "N": pd.Series([1, 2, 3], dtype="Int64"),
                "Flag": pd.Series([True, False, True], dtype="boolean"),
                "D": [date(2026, 6, 2), date(2026, 6, 3), date(2026, 6, 4)],
            })
            self._source(runner, frame)
            result_ref = runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"case_sensitive": True, "rules": [
                    {"column": "N", "old_value": "2", "new_value": "20"},
                    {"column": "Flag", "old_value": "ja", "new_value": "nein"},
                    {"column": "D", "old_value": "2026-06-02", "new_value": "2026-07-01"},
                ]},
            })
            result = result_ref.head(20)
            self.assertEqual(result["N"].tolist(), [1, 20, 3])
            self.assertEqual(result["Flag"].tolist(), [False, False, False])
            self.assertEqual(result["D"].tolist(), [date(2026, 7, 1), date(2026, 6, 3), date(2026, 6, 4)])
            self.assertEqual(result_ref.logical_types["N"], "integer")
            self.assertEqual(result_ref.logical_types["Flag"], "boolean")
            self.assertEqual(result_ref.logical_types["D"], "date")
        finally:
            runner.close(); temp.cleanup()

    def test_replacement_incompatible_integer_promotes_to_text(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"N": pd.Series([1, 2, 3], dtype="Int64")}))
            result_ref = runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"case_sensitive": True, "rules": [
                    {"column": "N", "old_value": "2", "new_value": "X"},
                ]},
            })
            self.assertEqual([str(value) for value in result_ref.head(20)["N"].tolist()], ["1", "X", "3"])
            self.assertEqual(result_ref.logical_types["N"], "text")
        finally:
            runner.close(); temp.cleanup()

    def test_sort_numeric_ascending_descending_and_blank_position(self):
        for ascending, na_position, expected_ids in (
            (True, "last", [4, 2, 1, 3]),
            (False, "first", [3, 1, 2, 4]),
        ):
            temp, runner = self._runner()
            try:
                self._source(runner, pd.DataFrame({
                    "N": pd.Series([10, 2, None, 1], dtype="Int64"), "ID": [1, 2, 3, 4],
                }))
                result = runner._sort_rows({
                    "inputs": {"source": "src"}, "output": "out",
                    "settings": {"columns": [{"column": "N", "ascending": ascending}],
                                 "na_position": na_position, "case_sensitive": False},
                }).head(20)
                self.assertEqual(result["ID"].tolist(), expected_ids)
            finally:
                runner.close(); temp.cleanup()

    def test_sort_multiple_columns_with_mixed_directions(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({
                "Group": ["B", "A", "B", "A", "A"], "N": [1, 2, 3, 1, 3], "ID": [1, 2, 3, 4, 5],
            }))
            result = runner._sort_rows({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"columns": [
                    {"column": "Group", "ascending": True}, {"column": "N", "ascending": False},
                ], "na_position": "last", "case_sensitive": False},
            }).head(20)
            self.assertEqual(result["ID"].tolist(), [5, 2, 4, 3, 1])
        finally:
            runner.close(); temp.cleanup()

    def test_sort_blank_variants_are_equal_for_secondary_sort(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({
                "Group": ["B", "", None, "A", "A", "B"],
                "N": [2, 99, 98, 1, 3, 1], "ID": [1, 2, 3, 4, 5, 6],
            }))
            result = runner._sort_rows({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"columns": [
                    {"column": "Group", "ascending": True}, {"column": "N", "ascending": False},
                ], "na_position": "last", "case_sensitive": False},
            }).head(20)
            self.assertEqual(result["ID"].tolist(), [5, 4, 1, 6, 2, 3])
        finally:
            runner.close(); temp.cleanup()

    def test_sort_case_insensitive_is_unicode_aware(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({
                "Text": ["ä", "Ä", "a", "A"], "N": [1, 2, 1, 2], "ID": [1, 2, 3, 4],
            }))
            result = runner._sort_rows({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"columns": [
                    {"column": "Text", "ascending": True}, {"column": "N", "ascending": False},
                ], "na_position": "last", "case_sensitive": False},
            }).head(20)
            self.assertEqual(result["ID"].tolist(), [4, 3, 2, 1])
        finally:
            runner.close(); temp.cleanup()


if __name__ == "__main__":
    unittest.main()
