from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.json_store import JsonStore
from app.paths import AppPaths
from app.storage import ScenarioRepository


class PortableHistoryPaths43228Tests(unittest.TestCase):
    def _repository(self, root: Path) -> ScenarioRepository:
        data = root / "data"
        paths = AppPaths(root, data, data / "scenarios", data / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return ScenarioRepository(paths)

    def test_save_run_stores_internal_data_paths_portably(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ReportFlow_new"
            repo = self._repository(root)
            scenario_id = "scenario_portable"
            repo._ensure_structure(scenario_id)
            result = repo.results_dir(scenario_id) / "report.xlsx"
            log = repo.logs_dir(scenario_id) / "run_1.log"
            error_log = repo.logs_dir(scenario_id) / "run_1_error.log"
            pipeline = repo.cache_dir(scenario_id) / "run_1" / "pipeline.sqlite"
            result.parent.mkdir(parents=True, exist_ok=True)
            log.parent.mkdir(parents=True, exist_ok=True)
            pipeline.parent.mkdir(parents=True, exist_ok=True)
            external = Path(directory) / "external" / "customer.xlsx"

            repo.save_run(scenario_id, {
                "id": "run_1",
                "status": "success",
                "started_at": "2026-08-14T20:00:00+02:00",
                "result_files": [str(result), str(external)],
                "execution_log": str(log),
                "error_log": str(error_log),
                "pipeline_database": str(pipeline),
                "steps": [{"step_id": "excel", "result_file": str(result)}],
            })

            raw = JsonStore.read(repo.runs_dir(scenario_id) / "run_1.json")
            self.assertEqual(raw["result_files"][0], "{DATA_DIR}/scenarios/scenario_portable/results/report.xlsx")
            self.assertEqual(raw["result_files"][1], str(external))
            self.assertEqual(raw["execution_log"], "{LOGS_DIR}/scenarios/scenario_portable/run_1.log")
            self.assertEqual(raw["error_log"], "{LOGS_DIR}/scenarios/scenario_portable/run_1_error.log")
            loaded = repo.list_runs(scenario_id)[0]
            self.assertEqual(Path(loaded["execution_log"]), log)
            self.assertEqual(Path(loaded["error_log"]), error_log)
            self.assertEqual(raw["pipeline_database"], "{DATA_DIR}/scenarios/scenario_portable/cache/run_1/pipeline.sqlite")
            self.assertEqual(raw["steps"][0]["result_file"], "{DATA_DIR}/scenarios/scenario_portable/results/report.xlsx")

    def test_legacy_absolute_history_paths_rebase_to_current_data_even_if_old_copy_still_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            old_root = base / "ReportFlow_4.3.2.27"
            new_root = base / "ReportFlow_4.3.2.28"
            scenario_id = "scenario_moved"
            old_result = old_root / "data" / "scenarios" / scenario_id / "results" / "report.xlsx"
            new_result = new_root / "data" / "scenarios" / scenario_id / "results" / "report.xlsx"
            old_log = old_root / "data" / "scenarios" / scenario_id / "logs" / "run_old.log"
            new_log = new_root / "data" / "scenarios" / scenario_id / "logs" / "run_old.log"
            old_pipeline = old_root / "data" / "scenarios" / scenario_id / "cache" / "run_old" / "pipeline.sqlite"
            new_pipeline = new_root / "data" / "scenarios" / scenario_id / "cache" / "run_old" / "pipeline.sqlite"
            for path in (old_result, new_result, old_log, new_log, old_pipeline, new_pipeline):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")

            repo = self._repository(new_root)
            repo._ensure_structure(scenario_id)
            run_path = repo.runs_dir(scenario_id) / "run_old.json"
            JsonStore.write_atomic(run_path, {
                "id": "run_old",
                "status": "success",
                "started_at": "2026-08-14T20:00:00+02:00",
                "result_files": [str(old_result)],
                "execution_log": str(old_log),
                "pipeline_database": str(old_pipeline),
                "steps": [{"step_id": "excel", "result_file": str(old_result)}],
            }, backup=False)

            loaded = repo.list_runs(scenario_id)[0]
            self.assertEqual(Path(loaded["result_files"][0]), new_result)
            self.assertEqual(Path(loaded["execution_log"]), new_log)
            self.assertEqual(Path(loaded["pipeline_database"]), new_pipeline)
            self.assertEqual(Path(loaded["steps"][0]["result_file"]), new_result)

            stored = JsonStore.read(run_path)
            self.assertEqual(stored["result_files"], ["{DATA_DIR}/scenarios/scenario_moved/results/report.xlsx"])
            self.assertEqual(stored["execution_log"], "{DATA_DIR}/scenarios/scenario_moved/logs/run_old.log")
            self.assertEqual(stored["pipeline_database"], "{DATA_DIR}/scenarios/scenario_moved/cache/run_old/pipeline.sqlite")

    def test_windows_legacy_absolute_path_is_rebased_cross_platform(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ReportFlow_current"
            repo = self._repository(root)
            scenario_id = "scenario_windows"
            legacy = r"D:\Tools\ReportFlow_4.3.2.27\data\scenarios\scenario_windows\results\report.xlsx"
            expected = root / "data" / "scenarios" / scenario_id / "results" / "report.xlsx"
            self.assertEqual(repo.resolve_recorded_path(scenario_id, legacy), expected)

    def test_external_result_path_is_not_rebased(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            repo = self._repository(base / "ReportFlow")
            scenario_id = "scenario_external"
            external = base / "customer_data" / "report.xlsx"
            resolved = repo.resolve_recorded_path(scenario_id, external)
            self.assertEqual(resolved, external)

    def test_history_open_result_resolves_path_again_at_click_time(self):
        source = (Path(__file__).resolve().parents[1] / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("self.repository.resolve_recorded_path(scenario_id, files[-1])", source)


if __name__ == "__main__":
    unittest.main()
