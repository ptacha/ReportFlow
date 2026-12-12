from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


class TransformationAudit43235Tests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "transform_audit", "name": "Transform Audit", "steps": [], "options": {}}
        return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="transform_audit")

    def _source(self, runner, frame, name="src"):
        ref = runner._persist_tabular_value(frame, name)
        runner.values[name] = ref
        return ref

    def test_calculation_all_four_operators_and_types(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"A": pd.Series([4, 6], dtype="Int64"), "B": pd.Series([2, 3], dtype="Int64")}))
            expected = {
                "add": ([6, 9], "integer"),
                "sub": ([2, 3], "integer"),
                "mul": ([8, 18], "integer"),
                "div": ([2.0, 2.0], "float"),
            }
            for operation, (values, logical_type) in expected.items():
                result = runner._calculated_or_conditional_columns({
                    "inputs": {"source": "src"}, "output": f"calc_{operation}",
                    "settings": {"calculations": [{"name": f"R_{operation}", "rows": [
                        {"kind": "column", "column": "A", "operation": operation},
                        {"kind": "column", "column": "B", "operation": ""},
                    ]}]},
                })
                column = f"R_{operation}"
                self.assertEqual(result.logical_types[column], logical_type)
                self.assertEqual(result.head(10)[column].tolist(), values)
        finally:
            runner.close(); temp.cleanup()

    def test_type_conversion_locale_custom_date_boolean_and_empty_error_mode(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({
                "Zahl": ["1.234,50", "bad"],
                "Datum": ["260602143139", ""],
                "Bool": ["ja", "NEIN"],
            }))
            result = runner._convert_data_types({
                "inputs": {"source": "src"}, "output": "converted",
                "settings": {
                    "rules": [
                        {"column": "Zahl", "operations": ["to_float"]},
                        {"column": "Datum", "operations": ["to_date"]},
                        {"column": "Bool", "operations": ["to_boolean"]},
                    ],
                    "decimal_separator": ",", "thousands_separator": ".",
                    "integer_decimal_action": "error",
                    "source_date_format": "%y%m%d%H%M%S", "target_date_format": "%d.%m.%Y",
                    "source_time_format": "%H:%M:%S", "target_time_format": "%H:%M:%S",
                    "conversion_error_mode": "empty",
                },
            })
            frame = result.head(10)
            self.assertEqual(frame["Zahl"].iloc[0], 1234.5)
            self.assertTrue(pd.isna(frame["Zahl"].iloc[1]))
            self.assertEqual(frame["Datum"].iloc[0], date(2026, 6, 2))
            self.assertIsNone(frame["Datum"].iloc[1])
            self.assertEqual(frame["Bool"].tolist(), [True, False])
        finally:
            runner.close(); temp.cleanup()

    def test_replacement_case_insensitive_and_derived_column(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Code": ["Alpha", "alpha", "Beta"]}))
            result = runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "replaced",
                "settings": {"case_sensitive": False, "rules": [
                    {"column": "Code", "target_column": "Neu", "old_value": "alpha", "new_value": "X"},
                ]},
            })
            frame = result.head(10)
            self.assertEqual(frame["Code"].tolist(), ["Alpha", "alpha", "Beta"])
            self.assertEqual(frame["Neu"].tolist(), ["X", "X", "Beta"])
        finally:
            runner.close(); temp.cleanup()

    def test_filter_all_character_count_comparisons(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Code": ["", "A", "AB", "ABC", "ABCD", None]}))
            expected = {
                "length_equals": ["AB"],
                "length_not_equals": ["", "A", "ABC", "ABCD", pd.NA],
                "length_greater": ["ABC", "ABCD"],
                "length_greater_equal": ["AB", "ABC", "ABCD"],
                "length_less": ["", "A", pd.NA],
                "length_less_equal": ["", "A", "AB", pd.NA],
            }
            for operator, wanted in expected.items():
                result = runner._filter_rows({
                    "inputs": {"source": "src"}, "output": f"filter_{operator}",
                    "settings": {"logic": "and", "keep_matches": True, "case_sensitive": False,
                                 "conditions": [{"column": "Code", "operator": operator, "value": 2}]},
                }).head(20)["Code"].tolist()
                self.assertEqual(len(result), len(wanted))
                for actual, target in zip(result, wanted):
                    if pd.isna(target):
                        self.assertTrue(pd.isna(actual))
                    else:
                        self.assertEqual(actual, target)
        finally:
            runner.close(); temp.cleanup()

    def test_sort_blank_position_independent_of_direction(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Code": ["", "B", None, "   ", "A", "C"]}))
            for position, ascending, expected_filled in (("last", True, ["A", "B", "C"]), ("first", False, ["C", "B", "A"])):
                result = runner._sort_rows({
                    "inputs": {"source": "src"}, "output": f"sort_{position}",
                    "settings": {"columns": [{"column": "Code", "ascending": ascending}],
                                 "na_position": position, "case_sensitive": False},
                }).head(20)["Code"].tolist()
                blanks = [value for value in result if pd.isna(value) or str(value).strip() == ""]
                filled = [value for value in result if not (pd.isna(value) or str(value).strip() == "")]
                self.assertEqual(filled, expected_filled)
                self.assertEqual(len(blanks), 3)
                if position == "last":
                    self.assertEqual(result[:3], expected_filled)
                else:
                    self.assertEqual(result[3:], expected_filled)
        finally:
            runner.close(); temp.cleanup()

    def test_deduplicate_equal_empty_values_normalizes_null_empty_and_whitespace(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Key": [None, "", "   ", "A", "A"], "Nr": [1, 2, 3, 4, 5]}))
            outcome = runner._deduplicate({
                "inputs": {"source": "src"}, "output": "clean",
                "settings": {"deduplication": {
                    "columns_mode": "selected", "columns": ["Key"], "keep": "first",
                    "trim_strings": False, "case_sensitive": True,
                    "empty_values_as_duplicates": True, "removed_output": "removed",
                }},
            })
            self.assertEqual(outcome.value.head(20)["Nr"].tolist(), [1, 4])
            self.assertEqual(outcome.extras["removed"].head(20)["Nr"].tolist(), [2, 3, 5])
        finally:
            runner.close(); temp.cleanup()

    def test_deduplicate_unequal_empty_values_keeps_each_empty_row(self):
        temp, runner = self._runner()
        try:
            self._source(runner, pd.DataFrame({"Key": [None, "", "   ", "A", "A"], "Nr": [1, 2, 3, 4, 5]}))
            outcome = runner._deduplicate({
                "inputs": {"source": "src"}, "output": "clean",
                "settings": {"deduplication": {
                    "columns_mode": "selected", "columns": ["Key"], "keep": "first",
                    "trim_strings": False, "case_sensitive": True,
                    "empty_values_as_duplicates": False, "removed_output": "removed",
                }},
            })
            self.assertEqual(outcome.value.head(20)["Nr"].tolist(), [1, 2, 3, 4])
            self.assertEqual(outcome.extras["removed"].head(20)["Nr"].tolist(), [5])
        finally:
            runner.close(); temp.cleanup()


if __name__ == "__main__":
    unittest.main()
