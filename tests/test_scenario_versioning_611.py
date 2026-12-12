from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from app.branding import APP_VERSION
from app.json_store import JsonStore
from app.models import new_step
from app.paths import AppPaths
from app.scenario_versioning import SCENARIO_REVISION_LIMIT, UNKNOWN_REPORTFLOW_VERSION
from app.storage import ScenarioRepository


def _repo(root: Path) -> ScenarioRepository:
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(paths)


def _snapshots(repo: ScenarioRepository, scenario_id: str) -> list[Path]:
    return sorted(repo.versions_dir(scenario_id).glob("*.json"))


def test_new_scenario_creates_revision_one_full_snapshot():
    with tempfile.TemporaryDirectory() as temp:
        repo = _repo(Path(temp))
        scenario = repo.create_scenario("Versioniert")
        assert scenario["scenario_revision"] == 1
        assert scenario["created_with_reportflow_version"] == APP_VERSION
        assert scenario["last_saved_with_reportflow_version"] == APP_VERSION
        snapshots = _snapshots(repo, scenario["id"])
        assert len(snapshots) == 1
        snapshot = JsonStore.read(snapshots[0])
        assert snapshot == JsonStore.read(repo.scenario_dir(scenario["id"]) / "scenario.json")


def test_unchanged_save_does_not_create_new_revision():
    with tempfile.TemporaryDirectory() as temp:
        repo = _repo(Path(temp))
        scenario = repo.create_scenario("Versioniert")
        original_updated_at = scenario["updated_at"]
        repo.save_scenario(scenario)
        assert scenario["scenario_revision"] == 1
        assert scenario["updated_at"] == original_updated_at
        assert len(_snapshots(repo, scenario["id"])) == 1


def test_changed_save_creates_next_full_revision():
    with tempfile.TemporaryDirectory() as temp:
        repo = _repo(Path(temp))
        scenario = repo.create_scenario("Versioniert")
        scenario["options"]["parallel_workers"] = 2
        repo.save_scenario(scenario)
        assert scenario["scenario_revision"] == 2
        snapshots = _snapshots(repo, scenario["id"])
        assert [path.name[:6] for path in snapshots] == ["000001", "000002"]
        previous = JsonStore.read(snapshots[0])
        current = JsonStore.read(snapshots[1])
        assert "parallel_workers" not in previous.get("options", {})
        assert current["options"]["parallel_workers"] == 2
        assert current["scenario_revision"] == 2


def test_legacy_scenario_preserves_baseline_before_first_changed_save():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        repo = _repo(root)
        scenario_id = "scenario_legacy"
        repo._ensure_structure(scenario_id)
        legacy = {
            "reportflow_version": "6.0.0.2",
            "id": scenario_id,
            "name": "Alt",
            "locked": False,
            "created_at": "2026-08-30T10:00:00+02:00",
            "updated_at": "2026-08-31T10:00:00+02:00",
            "options": {},
            "steps": [
                {
                    "id": "step_old",
                    "name": "Liste",
                    "type": "file_list",
                    "inputs": {},
                    "output": "result_old",
                    "schema": [],
                    "settings": {"source_directory": "C:/Daten"},
                }
            ],
        }
        primary = repo.scenario_dir(scenario_id) / "scenario.json"
        JsonStore.write_atomic(primary, legacy)

        loaded = repo.get_scenario(scenario_id)
        assert loaded["scenario_revision"] == 1
        assert loaded["created_with_reportflow_version"] == UNKNOWN_REPORTFLOW_VERSION
        assert loaded["last_saved_with_reportflow_version"] == "6.0.0.2"
        assert loaded["steps"][0]["schema_version"] == 1

        loaded["name"] = "Alt geändert"
        repo.save_scenario(loaded)
        snapshots = _snapshots(repo, scenario_id)
        assert [path.name[:6] for path in snapshots] == ["000001", "000002"]
        baseline = JsonStore.read(snapshots[0])
        changed = JsonStore.read(snapshots[1])
        assert baseline["name"] == "Alt"
        assert baseline["reportflow_version"] == "6.0.0.2"
        assert baseline["created_with_reportflow_version"] == UNKNOWN_REPORTFLOW_VERSION
        assert changed["name"] == "Alt geändert"
        assert changed["reportflow_version"] == APP_VERSION
        assert changed["last_saved_with_reportflow_version"] == APP_VERSION


def test_legacy_scenario_unchanged_first_save_stays_revision_one():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        repo = _repo(root)
        scenario_id = "scenario_legacy"
        repo._ensure_structure(scenario_id)
        primary = repo.scenario_dir(scenario_id) / "scenario.json"
        JsonStore.write_atomic(
            primary,
            {
                "reportflow_version": "6.0.0.2",
                "id": scenario_id,
                "name": "Alt",
                "locked": False,
                "created_at": "2026-08-30T10:00:00+02:00",
                "updated_at": "2026-08-31T10:00:00+02:00",
                "options": {},
                "steps": [],
            },
        )
        loaded = repo.get_scenario(scenario_id)
        repo.save_scenario(loaded)
        assert loaded["scenario_revision"] == 1
        assert len(_snapshots(repo, scenario_id)) == 1
        stored = JsonStore.read(primary)
        assert stored["created_with_reportflow_version"] == UNKNOWN_REPORTFLOW_VERSION
        assert stored["last_saved_with_reportflow_version"] == APP_VERSION


def test_revision_history_is_capped_to_configured_limit():
    with tempfile.TemporaryDirectory() as temp:
        repo = _repo(Path(temp))
        scenario = repo.create_scenario("Limit")
        for value in range(1, SCENARIO_REVISION_LIMIT + 5):
            scenario["options"]["probe"] = value
            repo.save_scenario(scenario)
        snapshots = _snapshots(repo, scenario["id"])
        assert len(snapshots) == SCENARIO_REVISION_LIMIT
        assert snapshots[-1].name.startswith(f"{scenario['scenario_revision']:06d}_")
        assert not snapshots[0].name.startswith("000001_")


def test_new_task_contains_schema_version():
    assert new_step("csv_load")["schema_version"] == 1


def test_copied_legacy_data_folder_is_readable_and_old_run_paths_are_rebased():
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        old_root = base / "old"
        new_root = base / "new"
        old_repo = _repo(old_root)
        scenario_id = "scenario_move"
        old_repo._ensure_structure(scenario_id)
        JsonStore.write_atomic(
            old_repo.scenario_dir(scenario_id) / "scenario.json",
            {
                "reportflow_version": "6.0.0.2",
                "id": scenario_id,
                "name": "Umzug",
                "locked": False,
                "created_at": "2026-08-30T10:00:00+02:00",
                "updated_at": "2026-08-31T10:00:00+02:00",
                "options": {},
                "steps": [],
            },
        )
        old_result = old_repo.results_dir(scenario_id) / "result.xlsx"
        old_result.write_bytes(b"x")
        JsonStore.write_atomic(
            old_repo.runs_dir(scenario_id) / "run_old.json",
            {
                "id": "run_old",
                "scenario_id": scenario_id,
                "scenario_name": "Umzug",
                "reportflow_version": "6.0.0.2",
                "started_at": "2026-08-31T10:00:00+02:00",
                "status": "success",
                "steps": [],
                "result_files": [str(old_result)],
            },
        )

        shutil.copytree(old_root / "data", new_root / "data")
        new_repo = _repo(new_root)
        loaded = new_repo.get_scenario(scenario_id)
        assert loaded["name"] == "Umzug"
        runs = new_repo.list_runs(scenario_id)
        assert len(runs) == 1
        assert Path(runs[0]["result_files"][0]) == new_repo.results_dir(scenario_id) / "result.xlsx"


def test_manual_restore_of_older_snapshot_becomes_new_revision_on_next_save():
    with tempfile.TemporaryDirectory() as temp:
        repo = _repo(Path(temp))
        scenario = repo.create_scenario("Restore")
        scenario["options"]["value"] = "two"
        repo.save_scenario(scenario)
        scenario["options"]["value"] = "three"
        repo.save_scenario(scenario)
        assert scenario["scenario_revision"] == 3
        snapshots = _snapshots(repo, scenario["id"])
        revision_one = snapshots[0]
        primary = repo.scenario_dir(scenario["id"]) / "scenario.json"
        shutil.copyfile(revision_one, primary)

        restored = repo.get_scenario(scenario["id"])
        assert restored["scenario_revision"] == 1
        repo.save_scenario(restored)
        assert restored["scenario_revision"] == 4
        assert len(_snapshots(repo, scenario["id"])) == 4
        newest = JsonStore.read(_snapshots(repo, scenario["id"])[-1])
        assert newest["scenario_revision"] == 4
        assert "value" not in newest.get("options", {})
        backup = primary.with_suffix(primary.suffix + ".bak")
        assert primary.read_bytes() == backup.read_bytes()


def test_persisted_run_records_scenario_revision_and_reportflow_version():
    from app.runner import ScenarioRunner

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        repo = _repo(root)
        scenario = repo.create_scenario("Run metadata")
        runner = ScenarioRunner(repo, repo.paths, scenario, run_id="run_revision_meta")
        runner.validate = lambda _scenario: []
        result = runner.run()
        assert result["scenario_revision"] == scenario["scenario_revision"]
        assert result["reportflow_version"] == APP_VERSION
        stored = repo.latest_run(scenario["id"])
        assert stored is not None
        assert stored["scenario_revision"] == scenario["scenario_revision"]
        assert stored["reportflow_version"] == APP_VERSION
