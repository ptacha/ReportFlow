"""Scenario organization is persistent UI state, independent of scenario content."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.json_store import JsonStore
from app.paths import AppPaths
from app.storage import ScenarioRepository


@pytest.fixture
def repository(tmp_path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    return ScenarioRepository(paths)


def _state(repository, scenario_id):
    return json.loads(repository.scenario_ui_state_path(scenario_id).read_text(encoding="utf-8"))


@pytest.mark.parametrize("saved,expected", [
    (None, "regular"),
    ({}, "regular"),
    ({"favorite": False}, "regular"),
    ({"favorite": True}, "favorite"),
    ({"archived": True}, "archive"),
    ({"favorite": True, "archived": True}, "archive"),
])
def test_existing_and_legacy_ui_states_are_read_without_rewriting(repository, saved, expected):
    scenario_id = repository.create_scenario("Äкт 0005")["id"]
    path = repository.scenario_ui_state_path(scenario_id)
    if saved is not None:
        JsonStore.write_atomic(path, saved, backup=False)
    before = path.read_bytes() if path.exists() else None
    assert repository.scenario_organization(scenario_id) == expected
    assert repository.scenario_is_favorite(scenario_id) is (expected == "favorite")
    assert repository.scenario_is_archived(scenario_id) is (expected == "archive")
    restarted = ScenarioRepository(repository.paths)
    assert restarted.scenario_organization(scenario_id) == expected
    assert (path.read_bytes() if path.exists() else None) == before
    assert not Path(str(path) + ".bak").exists()


def test_user_transitions_are_exclusive_and_clearing_inactive_mark_preserves_other(repository):
    scenario_id = repository.create_scenario("Archiv")["id"]
    actions = [
        (repository.set_scenario_favorite, True, "favorite", True),
        (repository.set_scenario_favorite, True, "favorite", False),
        (repository.set_scenario_archived, True, "archive", True),
        (repository.set_scenario_favorite, False, "archive", False),
        (repository.set_scenario_favorite, True, "favorite", True),
        (repository.set_scenario_archived, False, "favorite", False),
        (repository.set_scenario_favorite, False, "regular", True),
        (repository.set_scenario_archived, True, "archive", True),
        (repository.set_scenario_archived, False, "regular", True),
    ]
    for operation, selected, expected, changed in actions:
        assert operation(scenario_id, selected) is changed
        assert ScenarioRepository(repository.paths).scenario_organization(scenario_id) == expected
        state = _state(repository, scenario_id)
        assert state["favorite"] is (expected == "favorite")
        assert state["archived"] is (expected == "archive")


def test_marks_preserve_ready_attention_unknown_fields_lock_and_all_revisions(repository):
    scenario = repository.create_scenario("Locked scenario")
    scenario["locked"] = True
    repository.save_scenario(scenario)
    scenario_id = scenario["id"]
    scenario_path = repository.scenario_dir(scenario_id) / "scenario.json"
    content_before = scenario_path.read_bytes()
    versions_before = {path.name: path.read_bytes() for path in repository.versions_dir(scenario_id).glob("*.json")}
    original = {"schema_version": 1, "viewed_ready_run_id": "run_old",
                "viewed_at": "2026-11-06T09:00:00", "future_ui_setting": {"value": "0005.0"}}
    JsonStore.write_atomic(repository.scenario_ui_state_path(scenario_id), original, backup=False)
    for organization in ("favorite", "archive", "regular", "archive"):
        assert repository.set_scenario_organization(scenario_id, organization)
        current = _state(repository, scenario_id)
        assert {name: current[name] for name in original} == original
        assert scenario_path.read_bytes() == content_before
        assert {path.name: path.read_bytes() for path in repository.versions_dir(scenario_id).glob("*.json")} == versions_before
    run = {"id": "run_new", "status": "success"}
    assert repository.ready_report_is_unseen(scenario_id, run)
    assert repository.mark_ready_report_viewed(scenario_id, run)
    assert repository.scenario_is_archived(scenario_id)
    assert not repository.ready_report_is_unseen(scenario_id, run)
    assert _state(repository, scenario_id)["future_ui_setting"] == original["future_ui_setting"]


def test_transition_commits_both_flags_once_and_idempotent_request_does_not_write(repository, monkeypatch):
    scenario_id = repository.create_scenario("Atomic")["id"]
    repository.set_scenario_favorite(scenario_id, True)
    path = repository.scenario_ui_state_path(scenario_id)
    commits = []
    original = JsonStore.write_atomic

    def commit(target, data, *, backup=True):
        commits.append((Path(target), dict(data), backup))
        original(target, data, backup=backup)

    monkeypatch.setattr(JsonStore, "write_atomic", commit)
    assert repository.set_scenario_archived(scenario_id, True)
    assert len(commits) == 1
    target, data, backed_up = commits[0]
    assert target == path and backed_up
    assert data["favorite"] is False and data["archived"] is True
    bytes_before = path.read_bytes()
    backup_before = Path(str(path) + ".bak").read_bytes()
    assert not repository.set_scenario_organization(scenario_id, "archive")
    assert not repository.set_scenario_favorite(scenario_id, False)
    assert len(commits) == 1
    assert path.read_bytes() == bytes_before
    assert Path(str(path) + ".bak").read_bytes() == backup_before


def test_failed_write_does_not_remove_existing_star_or_create_partial_archive_state(repository, monkeypatch):
    scenario_id = repository.create_scenario("Write failure")["id"]
    repository.set_scenario_favorite(scenario_id, True)
    path = repository.scenario_ui_state_path(scenario_id)
    before = path.read_bytes()

    def unavailable(*args, **kwargs):
        raise OSError("QA: destination is unavailable")

    monkeypatch.setattr(JsonStore, "write_atomic", unavailable)
    with pytest.raises(OSError, match="destination is unavailable"):
        repository.set_scenario_archived(scenario_id, True)
    assert path.read_bytes() == before
    assert repository.scenario_is_favorite(scenario_id)
    assert not repository.scenario_is_archived(scenario_id)


@pytest.mark.parametrize("organization", ["favorite", "regular", "archive"])
def test_explicit_set_repairs_conflicting_saved_flags(repository, organization):
    scenario_id = repository.create_scenario("Conflicting markers")["id"]
    path = repository.scenario_ui_state_path(scenario_id)
    JsonStore.write_atomic(path, {"favorite": True, "archived": True, "custom": 17}, backup=False)
    assert repository.scenario_organization(scenario_id) == "archive"
    assert repository.set_scenario_organization(scenario_id, organization)
    assert not repository.set_scenario_organization(scenario_id, organization)
    saved = _state(repository, scenario_id)
    assert saved["favorite"] is (organization == "favorite")
    assert saved["archived"] is (organization == "archive")
    assert saved["custom"] == 17


@pytest.mark.parametrize("organization", ["favorite", "archive"])
def test_copy_starts_unmarked_and_preserves_original_mark(repository, organization):
    original = repository.create_scenario("Original")
    repository.set_scenario_organization(original["id"], organization)
    copied = repository.duplicate_scenario(original["id"], "Copy")
    assert repository.scenario_organization(copied["id"]) == "regular"
    assert not repository.scenario_is_favorite(copied["id"])
    assert not repository.scenario_is_archived(copied["id"])
    assert repository.scenario_organization(original["id"]) == organization


@pytest.mark.parametrize("bad", ["", "ARCHIVE", " archived", "regular ", None, 0, [], {}])
def test_invalid_organization_never_writes_ui_state(repository, bad):
    scenario_id = repository.create_scenario("Input validation")["id"]
    path = repository.scenario_ui_state_path(scenario_id)
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(ValueError, match="Szenariomarkierung"):
        repository.set_scenario_organization(scenario_id, bad)
    assert (path.read_bytes() if path.exists() else None) == before


@pytest.mark.parametrize("method,args", [
    ("set_scenario_organization", ("archive",)),
    ("set_scenario_favorite", (True,)),
    ("set_scenario_favorite", (False,)),
    ("set_scenario_archived", (True,)),
    ("set_scenario_archived", (False,)),
])
def test_missing_scenario_cannot_receive_any_mark_even_a_clear_request(repository, method, args):
    with pytest.raises(FileNotFoundError, match="Szenario nicht gefunden"):
        getattr(repository, method)("scenario_unknown", *args)
    assert not repository.scenario_dir("scenario_unknown").exists()


def test_non_object_ui_state_is_not_overwritten_by_marker_mutation(repository):
    scenario_id = repository.create_scenario("Invalid state")["id"]
    path = repository.scenario_ui_state_path(scenario_id)
    JsonStore.write_atomic(path, ["unexpected", "state"], backup=False)
    before = path.read_bytes()
    assert repository.scenario_organization(scenario_id) == "regular"
    with pytest.raises(ValueError, match="Ungültiger Zustand"):
        repository.set_scenario_archived(scenario_id, True)
    assert path.read_bytes() == before
