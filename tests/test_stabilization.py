from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from app.core.resources import OutputResourceRegistry, ResourceConflictError, RunResourceScope
from app.branding import APP_VERSION
from app.core.types import (
    coerce_series_to_logical_type,
    logical_type_for_conversion,
    merge_logical_types,
)
from app.json_store import JsonStore
from app.models import new_scenario, new_step
from app.paths import AppPaths
from app.runner import CREATABLE_TASK_TYPES, ScenarioRunner, ScenarioValidationError
from app.storage import ScenarioRepository
from app.tasks.registry import TASK_GROUPS, TASK_HANDLER_NAMES, handler_name_for


class StabilizationTests(unittest.TestCase):
    def _repository(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return temp, paths, ScenarioRepository(paths)

    def _runner(self, scenario=None):
        temp, paths, repo = self._repository()
        scenario = scenario or {"id": "scenario_test", "name": "Test", "steps": [], "options": {}}
        return temp, ScenarioRunner(repo, paths, scenario, run_id="run_test")

    def test_41_registry_allows_same_owner_to_extend_claim(self):
        registry = OutputResourceRegistry()
        registry.reserve("a", ["one.xlsx"])
        registry.reserve("a", ["two.xlsx"])
        self.assertEqual(len(registry.paths_for_owner("a")), 2)

    def test_42_registry_reservation_is_atomic_on_conflict(self):
        registry = OutputResourceRegistry()
        registry.reserve("a", ["blocked.xlsx"])
        with self.assertRaises(ResourceConflictError):
            registry.reserve("b", ["free.xlsx", "blocked.xlsx"])
        self.assertEqual(registry.owner_of("free.xlsx"), "")

    def test_43_registry_reports_owner_label(self):
        registry = OutputResourceRegistry()
        registry.reserve("a", ["report.xlsx"], owner_label="Szenario A")
        with self.assertRaises(ResourceConflictError) as caught:
            registry.reserve("b", ["report.xlsx"], owner_label="Szenario B")
        self.assertEqual(caught.exception.existing_label, "Szenario A")

    def test_44_registry_release_removes_all_paths(self):
        registry = OutputResourceRegistry()
        registry.reserve("a", ["one.xlsx", "two.xlsx"])
        registry.release_owner("a")
        self.assertEqual(registry.paths_for_owner("a"), ())

    def test_45_resource_scope_deletes_temp_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "temp.txt"
            path.write_text("x", encoding="utf-8")
            scope = RunResourceScope("a")
            scope.add_temporary_path(path)
            scope.close()
            self.assertFalse(path.exists())

    def test_46_resource_scope_deletes_temp_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tempdir"
            path.mkdir()
            (path / "a.txt").write_text("x", encoding="utf-8")
            scope = RunResourceScope("a")
            scope.add_temporary_path(path)
            scope.close()
            self.assertFalse(path.exists())

    def test_47_resource_scope_continues_after_closer_error(self):
        calls = []
        scope = RunResourceScope("a")
        scope.add_closer(lambda: calls.append("first"))
        scope.add_closer(lambda: (_ for _ in ()).throw(RuntimeError("x")))
        scope.add_closer(lambda: calls.append("last"))
        scope.close()
        self.assertEqual(calls, ["last", "first"])

    def test_48_new_scenario_uses_reportflow_version(self):
        scenario = new_scenario("X")
        self.assertEqual(scenario["reportflow_version"], APP_VERSION)

    def test_49_repository_stamps_current_reportflow_version_on_save(self):
        temp, _paths, repo = self._repository()
        try:
            scenario = new_scenario("X")
            scenario["reportflow_version"] = "0.0.0.0"
            repo.save_scenario(scenario)
            stored = JsonStore.read(repo.scenario_dir(scenario["id"]) / "scenario.json", {})
            self.assertEqual(stored["reportflow_version"], APP_VERSION)
        finally:
            temp.cleanup()

    def test_50_different_reportflow_version_does_not_block_loading(self):
        temp, _paths, repo = self._repository()
        try:
            repo._ensure_structure("foreign")
            path = repo.scenario_dir("foreign") / "scenario.json"
            JsonStore.write_atomic(
                path,
                {"id": "foreign", "name": "Foreign", "reportflow_version": "0.0.0.0", "steps": [], "options": {}},
            )
            loaded = repo.get_scenario("foreign")
            self.assertEqual(loaded["reportflow_version"], "0.0.0.0")
        finally:
            temp.cleanup()

    def test_51_duplicate_scenario_is_saved_with_current_reportflow_version(self):
        temp, _paths, repo = self._repository()
        try:
            scenario = repo.create_scenario("X")
            scenario["reportflow_version"] = "0.0.0.0"
            repo.save_scenario(scenario)
            duplicate = repo.duplicate_scenario(scenario["id"], "Kopie")
            self.assertEqual(duplicate["reportflow_version"], APP_VERSION)
        finally:
            temp.cleanup()

    def test_52_repository_accepts_configuration_without_version_marker(self):
        temp, _paths, repo = self._repository()
        try:
            repo._ensure_structure("plain")
            path = repo.scenario_dir("plain") / "scenario.json"
            JsonStore.write_atomic(path, {"id": "plain", "name": "Plain", "steps": [], "options": {}})
            loaded = repo.get_scenario("plain")
            self.assertEqual(loaded["id"], "plain")
        finally:
            temp.cleanup()

    def test_53_repository_preserves_current_execution_options(self):
        temp, _paths, repo = self._repository()
        try:
            scenario = new_scenario("X")
            scenario["options"] = {"chunk_rows": 9000, "parallel_workers": 3}
            repo.save_scenario(scenario)
            loaded = repo.get_scenario(scenario["id"])
            self.assertEqual(loaded["options"]["chunk_rows"], 9000)
            self.assertEqual(loaded["options"]["parallel_workers"], 3)
        finally:
            temp.cleanup()

    def test_54_delete_run_keeps_file_used_by_other_scenario(self):
        temp, _paths, repo = self._repository()
        try:
            a = repo.create_scenario("A")
            b = repo.create_scenario("B")
            shared = Path(temp.name) / "shared.xlsx"
            shared.write_bytes(b"xlsx")
            repo.save_run(a["id"], {"id": "run_a", "status": "success", "started_at": "2026-01-01", "result_files": [str(shared)]})
            repo.save_run(b["id"], {"id": "run_b", "status": "success", "started_at": "2026-01-02", "result_files": [str(shared)]})
            result = repo.delete_run(a["id"], "run_a", delete_result_files=True)
            self.assertTrue(shared.exists())
            self.assertIn(str(shared), result["retained_shared_files"])
        finally:
            temp.cleanup()

    def test_55_conversion_operations_map_to_canonical_types(self):
        self.assertEqual(logical_type_for_conversion("to_string"), "text")
        self.assertEqual(logical_type_for_conversion("to_datetime"), "datetime")

    def test_56_merge_integer_and_float_promotes_to_float(self):
        self.assertEqual(merge_logical_types(["integer", "float"]), "float")

    def test_57_merge_date_and_datetime_promotes_to_datetime(self):
        self.assertEqual(merge_logical_types(["date", "datetime"]), "datetime")

    def test_58_merge_incompatible_types_promotes_to_text(self):
        self.assertEqual(merge_logical_types(["date", "integer"]), "text")

    def test_59_text_conversion_preserves_leading_zero_code(self):
        result = coerce_series_to_logical_type(pd.Series(["001", "010"]), "text")
        self.assertEqual(result.tolist(), ["001", "010"])

    def test_60_float_conversion_supports_comma_decimal(self):
        result = coerce_series_to_logical_type(pd.Series(["1,25", "2,50"]), "float", decimal_separator=",")
        self.assertEqual(result.tolist(), [1.25, 2.5])

    def test_61_integer_conversion_keeps_exact_values(self):
        result = coerce_series_to_logical_type(pd.Series(["1", "2"]), "integer", errors="raise")
        self.assertEqual(result.tolist(), [1, 2])

    def test_62_integer_conversion_rejects_fraction_without_rule(self):
        with self.assertRaises(ValueError):
            coerce_series_to_logical_type(pd.Series(["1.5"]), "integer", errors="raise")

    def test_63_integer_conversion_rounds_half_away_from_zero(self):
        result = coerce_series_to_logical_type(pd.Series(["1.5", "-1.5"]), "integer", integer_decimal_action="round")
        self.assertEqual(result.tolist(), [2, -2])

    def test_64_integer_conversion_supports_floor(self):
        result = coerce_series_to_logical_type(pd.Series(["1.9", "-1.1"]), "integer", integer_decimal_action="floor")
        self.assertEqual(result.tolist(), [1, -2])

    def test_65_integer_conversion_supports_ceil(self):
        result = coerce_series_to_logical_type(pd.Series(["1.1", "-1.9"]), "integer", integer_decimal_action="ceil")
        self.assertEqual(result.tolist(), [2, -1])

    def test_66_date_conversion_uses_configured_format(self):
        result = coerce_series_to_logical_type(pd.Series(["13.08.2026"]), "date", date_format="%d.%m.%Y", errors="raise")
        self.assertEqual(str(result.iloc[0]), "2026-08-13")

    def test_67_datetime_conversion_uses_configured_format(self):
        result = coerce_series_to_logical_type(pd.Series(["13.08.2026 11:30:15"]), "datetime", date_format="%d.%m.%Y %H:%M:%S", errors="raise")
        self.assertEqual(result.iloc[0].strftime("%Y-%m-%d %H:%M:%S"), "2026-08-13 11:30:15")

    def test_68_invalid_date_can_become_empty(self):
        result = coerce_series_to_logical_type(pd.Series(["not-a-date"]), "date", date_format="%d.%m.%Y", errors="coerce")
        self.assertIsNone(result.iloc[0])

    def test_69_boolean_conversion_handles_german_values(self):
        result = coerce_series_to_logical_type(pd.Series(["wahr", "falsch"]), "boolean", errors="raise")
        self.assertEqual(result.tolist(), [True, False])

    def test_70_boolean_conversion_rejects_unknown_value_in_raise_mode(self):
        with self.assertRaises(ValueError):
            coerce_series_to_logical_type(pd.Series(["maybe"]), "boolean", errors="raise")

    def test_71_task_registry_covers_all_creatable_types(self):
        self.assertEqual(set(TASK_HANDLER_NAMES), set(CREATABLE_TASK_TYPES))

    def test_72_task_registry_groups_have_no_duplicate_types(self):
        flat = [task for handlers in TASK_GROUPS.values() for task in handlers]
        self.assertEqual(len(flat), len(set(flat)))

    def test_73_task_registry_resolves_handler_name(self):
        self.assertEqual(handler_name_for("excel_export"), "_excel_export")

    def test_74_runner_plans_and_reserves_excel_output(self):
        scenario = {"id": "s", "name": "Plan", "steps": [{"id": "e", "type": "excel_export", "settings": {"output_file_name": "report.xlsx"}}], "options": {}}
        temp, runner = self._runner(scenario)
        try:
            runner._plan_and_reserve_outputs()
            self.assertTrue(runner._planned_output_paths["e"].name == "report.xlsx")
        finally:
            runner.close(); temp.cleanup()

    def test_75_second_runner_cannot_reserve_same_excel_output(self):
        temp, paths, repo = self._repository()
        path = Path(temp.name) / "same.xlsx"
        a = ScenarioRunner(repo, paths, {"id": "a", "name": "A", "steps": [{"id": "e1", "type": "excel_export", "settings": {"output_file_name": str(path)}}], "options": {}}, run_id="a")
        b = ScenarioRunner(repo, paths, {"id": "b", "name": "B", "steps": [{"id": "e2", "type": "excel_export", "settings": {"output_file_name": str(path)}}], "options": {}}, run_id="b")
        try:
            a._plan_and_reserve_outputs()
            with self.assertRaises(ResourceConflictError):
                b._plan_and_reserve_outputs()
        finally:
            a.close(); b.close(); temp.cleanup()

    def test_76_runner_close_releases_excel_output_claim(self):
        scenario = {"id": "s", "name": "Plan", "steps": [{"id": "e", "type": "excel_export", "settings": {"output_file_name": "release.xlsx"}}], "options": {}}
        temp, runner = self._runner(scenario)
        path = None
        try:
            runner._plan_and_reserve_outputs()
            path = runner._planned_output_paths["e"]
            self.assertTrue(path)
        finally:
            runner.close()
        from app.core.resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY
        self.assertEqual(GLOBAL_OUTPUT_RESOURCE_REGISTRY.owner_of(path), "")
        temp.cleanup()

    def test_77_same_run_rejects_two_excel_steps_with_same_output(self):
        scenario = {"id": "s", "name": "Plan", "steps": [
            {"id": "e1", "type": "excel_export", "settings": {"output_file_name": "same.xlsx"}},
            {"id": "e2", "type": "excel_export", "settings": {"output_file_name": "same.xlsx"}},
        ], "options": {}}
        temp, runner = self._runner(scenario)
        try:
            with self.assertRaises(ScenarioValidationError):
                runner._plan_and_reserve_outputs()
        finally:
            runner.close(); temp.cleanup()

    def test_78_planned_datetime_name_is_stable_within_run(self):
        scenario = {"id": "s", "name": "Plan", "steps": [{"id": "e", "type": "excel_export", "settings": {"output_file_name": "report_{datetime}.xlsx"}}], "options": {}}
        temp, runner = self._runner(scenario)
        try:
            runner._plan_and_reserve_outputs()
            first = runner._planned_output_paths["e"]
            second = runner._excel_export_output_path("report_{datetime}.xlsx", "e")
            self.assertEqual(first, second)
        finally:
            runner.close(); temp.cleanup()

    def test_79_preview_mode_does_not_claim_user_output(self):
        scenario = {"id": "s", "name": "Preview", "steps": [{"id": "e", "type": "excel_export", "settings": {"output_file_name": "preview.xlsx"}}], "options": {}}
        temp, runner = self._runner(scenario)
        try:
            runner.preview_mode = True
            runner._plan_and_reserve_outputs()
            self.assertEqual(runner._planned_output_paths, {})
        finally:
            runner.close(); temp.cleanup()

    def test_80_new_step_has_current_required_shape(self):
        step = new_step("filter_rows")
        self.assertEqual(step["inputs"], {})
        self.assertEqual(step["settings"], {})
        self.assertEqual(step["schema"], [])

    def test_81_native_float_ignores_text_locale_separators(self):
        result = coerce_series_to_logical_type(
            pd.Series([1234.56]), "float", decimal_separator=",", thousands_separator="."
        )
        self.assertEqual(result.iloc[0], 1234.56)

    def test_82_text_conversion_keeps_old_integral_number_format(self):
        result = coerce_series_to_logical_type(pd.Series([1.0, 2.5]), "text")
        self.assertEqual(result.tolist(), ["1", "2.5"])

    def test_83_boolean_native_number_converts_to_numeric(self):
        result = coerce_series_to_logical_type(pd.Series([True, False]), "integer")
        self.assertEqual(result.tolist(), [1, 0])

    def test_84_integer_fraction_error_is_not_silently_emptied(self):
        with self.assertRaises(ValueError):
            coerce_series_to_logical_type(
                pd.Series(["1.5"]), "integer", integer_decimal_action="error", errors="coerce"
            )


if __name__ == "__main__":
    unittest.main()
