from __future__ import annotations

import json
from pathlib import Path

from app.models import new_id
from app.paths import AppPaths
from app.storage import ScenarioRepository


def _repo(root: Path) -> ScenarioRepository:
    data = root / "data"
    scenarios = data / "scenarios"
    logs = data / "logs"
    scenarios.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(
        AppPaths(
            app_dir=root,
            data_dir=data,
            scenarios_dir=scenarios,
            logs_dir=logs,
            portable_mode=True,
        )
    )


def _run(run_id: str, status: str) -> dict:
    return {
        "id": run_id,
        "scenario_id": "scenario_attention",
        "scenario_name": "Attention",
        "status": status,
        "started_at": f"2026-10-06T10:00:0{run_id[-1]}+02:00",
        "finished_at": f"2026-10-06T10:01:0{run_id[-1]}+02:00",
        "steps": [],
        "result_files": [],
    }


def test_existing_ready_run_is_baselined_as_already_viewed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Attention")
    scenario_id = str(scenario["id"])
    existing = _run("run_1", "success")
    existing["scenario_id"] = scenario_id
    repo.save_run(scenario_id, existing)

    repo.ensure_ready_report_view_baseline(scenario_id, existing)

    assert repo.ready_report_is_unseen(scenario_id, existing) is False
    state = json.loads(repo.scenario_ui_state_path(scenario_id).read_text(encoding="utf-8"))
    assert state["viewed_ready_run_id"] == "run_1"


def test_new_success_or_warning_becomes_unseen_until_viewed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Attention")
    scenario_id = str(scenario["id"])
    repo.ensure_ready_report_view_baseline(scenario_id, None)

    success = _run("run_1", "success")
    success["scenario_id"] = scenario_id
    repo.save_run(scenario_id, success)
    assert repo.ready_report_is_unseen(scenario_id, success) is True
    assert repo.mark_ready_report_viewed(scenario_id, success) is True
    assert repo.ready_report_is_unseen(scenario_id, success) is False
    assert repo.mark_ready_report_viewed(scenario_id, success) is False

    warning = _run("run_2", "warning")
    warning["scenario_id"] = scenario_id
    repo.save_run(scenario_id, warning)
    assert repo.ready_report_is_unseen(scenario_id, warning) is True


def test_error_and_cancelled_runs_never_request_attention(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Attention")
    scenario_id = str(scenario["id"])
    repo.ensure_ready_report_view_baseline(scenario_id, None)

    for index, status in enumerate(("error", "cancelled"), start=1):
        run = _run(f"run_{index}", status)
        run["scenario_id"] = scenario_id
        assert repo.ready_report_is_unseen(scenario_id, run) is False
        assert repo.mark_ready_report_viewed(scenario_id, run) is False


def test_acknowledging_ready_report_does_not_change_scenario_revision(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Attention")
    scenario_id = str(scenario["id"])
    before = repo.get_scenario(scenario_id)
    before_revision = before["scenario_revision"]
    snapshots_before = sorted(repo.versions_dir(scenario_id).glob("*.json"))
    repo.ensure_ready_report_view_baseline(scenario_id, None)

    run = _run("run_1", "success")
    run["scenario_id"] = scenario_id
    repo.save_run(scenario_id, run)
    assert repo.mark_ready_report_viewed(scenario_id, run) is True

    after = repo.get_scenario(scenario_id)
    assert after["scenario_revision"] == before_revision
    assert sorted(repo.versions_dir(scenario_id).glob("*.json")) == snapshots_before


def test_scenario_card_uses_soft_green_unseen_ready_background() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'SCENARIO_READY_UNSEEN_BACKGROUND = "#D8EBD3"' in source
    assert 'background = SCENARIO_READY_UNSEEN_BACKGROUND if self._ready_unseen else "palette(base)"' in source
    assert "card.set_ready_unseen(self.repository.ready_report_is_unseen(scenario_id, latest))" in source
    assert "self.repository.mark_ready_report_viewed(scenario_id, latest)" in source
