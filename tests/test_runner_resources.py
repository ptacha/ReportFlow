from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.core.resources import OutputResourceRegistry, ResourceConflictError, RunResourceScope, normalize_resource_path
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


class RunnerAndResourceTests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "scenario_test", "name": "Test", "steps": [], "options": {}}
        return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario)

    def test_36_csv_exact_mode_preserves_case_distinct_columns(self):
        temp, runner = self._runner()
        try:
            columns = runner._normalize_csv_runtime_columns(["abc", "ABC"], {"column_name_comparison": "exact"}, None, "x.csv")
            self.assertEqual(columns, ["abc", "ABC"])
        finally:
            runner.close(); temp.cleanup()

    def test_37_csv_insensitive_mode_rejects_case_conflict(self):
        temp, runner = self._runner()
        try:
            with self.assertRaises(ValueError):
                runner._normalize_csv_runtime_columns(["abc", "ABC"], {"column_name_comparison": "insensitive"}, None, "x.csv")
        finally:
            runner.close(); temp.cleanup()

    def test_38_replacement_date_rejects_plain_number(self):
        value, compatible = ScenarioRunner._replacement_value_for_logical_type("date", pd.Series(["2026-01-01"]), "123")
        self.assertFalse(compatible)
        self.assertEqual(value, "123")

    def test_39_output_registry_blocks_second_owner(self):
        registry = OutputResourceRegistry()
        registry.reserve("run_a", ["report.xlsx"])
        with self.assertRaises(ResourceConflictError):
            registry.reserve("run_b", ["report.xlsx"])
        registry.release_owner("run_a")
        self.assertEqual(registry.owner_of("report.xlsx"), "")

    def test_40_run_resource_scope_closes_in_reverse_order_and_once(self):
        calls = []
        scope = RunResourceScope("run")
        scope.add_closer(lambda: calls.append("first"))
        scope.add_closer(lambda: calls.append("second"))
        scope.close()
        scope.close()
        self.assertEqual(calls, ["second", "first"])
        self.assertTrue(normalize_resource_path(".") )


if __name__ == "__main__":
    unittest.main()
