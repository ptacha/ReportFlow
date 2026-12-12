from __future__ import annotations

import json
import tempfile
from pathlib import Path

from app.paths import AppPaths
from app.storage import ScenarioRepository


def _repository(root: Path) -> ScenarioRepository:
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(paths)


def test_scenario_backup_mirrors_latest_commit_and_recovers_corrupt_primary():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        repo = _repository(root)
        scenario = repo.create_scenario("Backup-Test")
        scenario["options"]["probe"] = "latest"
        repo.save_scenario(scenario)

        primary = repo.scenario_dir(scenario["id"]) / "scenario.json"
        backup = primary.with_suffix(primary.suffix + ".bak")
        assert primary.is_file()
        assert backup.is_file()
        assert primary.read_bytes() == backup.read_bytes()

        primary.write_text("{broken", encoding="utf-8")
        restored = repo.get_scenario(scenario["id"])
        assert restored["options"]["probe"] == "latest"
        assert json.loads(primary.read_text(encoding="utf-8"))["options"]["probe"] == "latest"
