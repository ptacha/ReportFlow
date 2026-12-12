from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.core.types import (
    coerce_scalar_to_logical_type,
    infer_frame_logical_types,
)
from app.disk_table import RunTableStore
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


class TypePropagationTests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "types", "name": "Types", "steps": [], "options": {}}
        return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario)

    def test_121_frame_type_inference_is_central(self):
        frame = pd.DataFrame({"i": pd.Series([1, 2], dtype="Int64"), "f": [1.5, 2.5], "b": pd.Series([True, False], dtype="boolean"), "t": pd.Series(["001", "002"], dtype="string")})
        self.assertEqual(infer_frame_logical_types(frame), {"i": "integer", "f": "float", "b": "boolean", "t": "text"})

    def test_124_scalar_conversion_uses_same_boolean_rules(self):
        self.assertIs(coerce_scalar_to_logical_type("ja", "boolean"), True)
        self.assertIs(coerce_scalar_to_logical_type("nein", "boolean"), False)

    def test_125_calculation_declares_float_output(self):
        temp, runner = self._runner()
        try:
            source = runner._store().from_frame(pd.DataFrame({"A": [1, 2]}), "source")
            runner.values["source"] = source
            step = {"id": "c", "type": "calculated_or_conditional_column", "inputs": {"source": "source"}, "output": "out", "settings": {"calculations": [{"name": "B", "rows": [{"kind": "column", "column": "A", "operation": "add"}, {"kind": "constant", "value": "0,5", "operation": ""}]}]}}
            result = runner._calculated_or_conditional_columns(step)
            self.assertEqual(result.logical_types.get("B"), "float")
        finally:
            runner.close(); temp.cleanup()

    def test_125a_integer_only_calculation_preserves_integer_result(self):
        temp, runner = self._runner()
        try:
            source = runner._store().from_frame(
                pd.DataFrame({"A": pd.Series([1, 2, pd.NA], dtype="Int64")}), "source"
            )
            runner.values["source"] = source
            step = {
                "id": "c-int", "type": "calculated_or_conditional_column",
                "inputs": {"source": "source"}, "output": "out",
                "settings": {"calculations": [{
                    "name": "B",
                    "rows": [
                        {"kind": "column", "column": "A", "operation": "mul"},
                        {"kind": "constant", "value": "2", "operation": ""},
                    ],
                }]},
            }
            result = runner._calculated_or_conditional_columns(step)
            self.assertEqual(result.logical_types.get("A"), "integer")
            self.assertEqual(result.logical_types.get("B"), "integer")
            frame = result.head(3)
            self.assertEqual(str(frame["A"].dtype), "Int64")
            self.assertEqual(str(frame["B"].dtype), "Int64")
            self.assertEqual(frame["B"].iloc[0], 2)
            self.assertEqual(frame["B"].iloc[1], 4)
            self.assertTrue(pd.isna(frame["B"].iloc[2]))
        finally:
            runner.close(); temp.cleanup()

    def test_125b_division_keeps_decimal_result(self):
        temp, runner = self._runner()
        try:
            source = runner._store().from_frame(pd.DataFrame({"A": pd.Series([3, 4], dtype="Int64")}), "source")
            runner.values["source"] = source
            step = {
                "id": "c-div", "type": "calculated_or_conditional_column",
                "inputs": {"source": "source"}, "output": "out",
                "settings": {"calculations": [{
                    "name": "B",
                    "rows": [
                        {"kind": "column", "column": "A", "operation": "div"},
                        {"kind": "constant", "value": "2", "operation": ""},
                    ],
                }]},
            }
            result = runner._calculated_or_conditional_columns(step)
            self.assertEqual(result.logical_types.get("B"), "float")
            self.assertEqual(str(result.head(2)["B"].dtype), "Float64")
            self.assertEqual(result.head(2)["B"].tolist(), [1.5, 2.0])
        finally:
            runner.close(); temp.cleanup()

    def test_126_append_source_column_is_text(self):
        temp, runner = self._runner()
        try:
            left = runner._store().from_frame(pd.DataFrame({"A": pd.Series([1], dtype="Int64")}), "left")
            right = runner._store().from_frame(pd.DataFrame({"A": pd.Series([2.5], dtype="Float64")}), "right")
            runner.values.update({"left": left, "right": right})
            step = {"id": "a", "type": "append_tables", "inputs": {"source_1": "left", "source_2": "right"}, "output": "out", "settings": {"column_structure_mode": "flexible", "add_source_table_column": True, "empty_table_action": "skip"}}
            result = runner._append_tables(step).value
            self.assertEqual(result.logical_types.get("A"), "float")
            self.assertEqual(result.logical_types.get("_Service.Quelltabelle"), "text")
        finally:
            runner.close(); temp.cleanup()

    def test_127_consolidation_preserves_numeric_type(self):
        temp, runner = self._runner()
        try:
            left = runner._store().from_frame(pd.DataFrame({"ID": pd.Series([1], dtype="Int64"), "Wert": pd.Series([10], dtype="Int64")}), "left")
            right = runner._store().from_frame(pd.DataFrame({"ID": pd.Series([1], dtype="Int64"), "Wert": pd.Series([10], dtype="Int64")}), "right")
            runner.values.update({"left": left, "right": right})
            step = {"id": "c", "type": "multi_source_consolidate", "inputs": {"source_1": "left", "source_2": "right"}, "output": "out", "settings": {"keys": [{"source_1": "ID", "source_2": "ID"}], "key_transformation": "none", "value_conflict": "first", "key_scope": "all", "duplicate_key_action": "error", "add_source_proof_column": False}}
            result = runner._multi_source_consolidate(step).value
            self.assertEqual(result.logical_types.get("ID"), "integer")
            self.assertEqual(result.logical_types.get("Wert"), "integer")
        finally:
            runner.close(); temp.cleanup()

    def test_128_boolean_target_is_supported_by_conversion_runtime(self):
        temp, runner = self._runner()
        try:
            source = runner._store().from_frame(pd.DataFrame({"Aktiv": ["ja", "nein"]}), "source")
            runner.values["source"] = source
            step = {"id": "b", "type": "convert_data_type", "inputs": {"source": "source"}, "output": "out", "settings": {"rules": [{"column": "Aktiv", "operations": ["to_boolean"]}], "conversion_error_mode": "error"}}
            result = runner._convert_data_types(step)
            self.assertEqual(result.logical_types.get("Aktiv"), "boolean")
            self.assertEqual(result["Aktiv"].tolist(), [True, False])
        finally:
            runner.close(); temp.cleanup()

    def test_133_value_cleanup_updates_integer_metadata(self):
        temp, runner = self._runner()
        try:
            source = runner._store().from_frame(pd.DataFrame({"A": pd.Series(["1", "2"], dtype="string")}), "source")
            runner.values["source"] = source
            step = {
                "id": "cleanup", "type": "value_cleanup", "inputs": {"source": "source"}, "output": "out",
                "settings": {"rules": [{"column": "A", "operations": ["to_integer"]}], "conversion_error_mode": "error"},
            }
            result = runner._apply_value_rules(step)
            self.assertEqual(result.logical_types.get("A"), "integer")
            self.assertEqual(result.head(2)["A"].tolist(), [1, 2])
        finally:
            runner.close(); temp.cleanup()

    def test_134_value_cleanup_incompatible_fill_promotes_to_text(self):
        temp, runner = self._runner()
        try:
            source = runner._store().from_frame(pd.DataFrame({"A": pd.Series([1, pd.NA], dtype="Int64")}), "source")
            runner.values["source"] = source
            step = {
                "id": "cleanup", "type": "value_cleanup", "inputs": {"source": "source"}, "output": "out",
                "settings": {"rules": [{"column": "A", "operations": [], "fill_empty": "kein Wert"}]},
            }
            result = runner._apply_value_rules(step)
            self.assertEqual(result.logical_types.get("A"), "text")
            self.assertEqual(result.head(2)["A"].tolist(), ["1", "kein Wert"])
        finally:
            runner.close(); temp.cleanup()


if __name__ == "__main__":
    unittest.main()
