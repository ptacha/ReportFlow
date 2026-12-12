"""Outputs honor cancellation/read failures and retain completed input snapshots."""
from __future__ import annotations

import copy
import os
from pathlib import Path
import zipfile

import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME_IM_ARCHIV
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario("ZIP publication"), run_id="zip_publication")
    value.parallel_workers = 1
    try:
        yield value
    finally:
        value.close()


def tables(store):
    with store.connect() as connection:
        return {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                if not name.startswith("__reportflow_")}


def archive(tmp_path):
    folder = tmp_path / "incoming"
    folder.mkdir()
    path = folder / "input.zip"
    with zipfile.ZipFile(path, "w") as handle:
        handle.writestr("a.csv", "ID;Value\n000001;5,0\n")
    return path


def listing_step(path, **changes):
    return {"output": "members", "inputs": {}, "settings": {
        "source_directory": str(path.parent), "recursive": False, **changes}}


@pytest.mark.parametrize("failure", ["cancel", "source_changed", "source_deleted"])
def test_zip_listing_final_append_honors_cancel_and_retains_read_snapshot(runner, tmp_path, monkeypatch, failure):
    path = archive(tmp_path)
    original = runner._store().append_frame
    mutated = False

    def append(*args, **kwargs):
        nonlocal mutated
        original(*args, **kwargs)
        if mutated:
            return
        mutated = True
        if failure == "cancel":
            runner.cancel_check = lambda: True
        elif failure == "source_deleted":
            path.unlink()
        else:
            info = path.stat()
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000))

    monkeypatch.setattr(runner._store(), "append_frame", append)
    if failure == "cancel":
        with pytest.raises(ScenarioCancelled):
            runner._zip_content(listing_step(path, excluded_output="omitted"))
        assert tables(runner._store()) == set()
    else:
        outcome = runner._zip_content(listing_step(path, excluded_output="omitted"))
        primary = outcome.value if hasattr(outcome, "value") else outcome
        assert primary.row_count == 1
        assert primary.head(1)[DATEINAME_IM_ARCHIV].tolist() == ["a.csv"]


@pytest.mark.parametrize("failure", ["close_error", "late_cancel", "close_and_cleanup_error"])
def test_csv_outputs_and_extras_are_dropped_after_zip_owner_exit_failure(runner, tmp_path, monkeypatch, failure):
    path = archive(tmp_path)
    result = runner._zip_content(listing_step(path))
    runner.values["members"] = result.value if hasattr(result, "value") else result
    before = tables(runner._store())
    closed = False
    original_close = zipfile.ZipFile.close

    def close(handle):
        nonlocal closed
        original_close(handle)
        if Path(handle.filename) == path and not closed:
            closed = True
            if failure == "late_cancel":
                runner.cancel_check = lambda: True
            else:
                raise OSError("primary ZIP close error")

    monkeypatch.setattr(zipfile.ZipFile, "close", close)
    if failure == "close_and_cleanup_error":
        original_drop = runner._store().drop

        def drop(name):
            original_drop(name)
            if closed:
                raise OSError("secondary cleanup error")

        monkeypatch.setattr(runner._store(), "drop", drop)
    settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
    settings.update(csv_format_mode="manual", encoding="utf-8", delimiter=";", header_mode="each_file",
                    excluded_output="omitted")
    expected = ScenarioCancelled if failure == "late_cancel" else OSError
    message = None if failure == "late_cancel" else "primary ZIP close error"
    with pytest.raises(expected, match=message):
        runner._csv_merge({"type": "csv_merge", "output": "data", "inputs": {"source": "members"}, "settings": settings})
    assert closed
    assert tables(runner._store()) == before


def test_reused_archive_retains_csv_snapshot_after_source_timestamp_changes(runner, tmp_path, monkeypatch):
    path = archive(tmp_path)
    result = runner._zip_content(listing_step(path))
    runner.values["members"] = result.value if hasattr(result, "value") else result
    baseline_tables = tables(runner._store())
    physical = path.resolve()
    original_append = runner._store().append_frame
    modified = False

    def append(*args, **kwargs):
        nonlocal modified
        original_append(*args, **kwargs)
        if not modified:
            info = path.stat()
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1000000))
            modified = True

    monkeypatch.setattr(runner._store(), "append_frame", append)
    settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
    settings.update(csv_format_mode="manual", encoding="utf-8", delimiter=";", header_mode="each_file",
                    excluded_output="omitted")
    outcome = runner._csv_merge({"type": "csv_merge", "output": "data", "inputs": {"source": "members"}, "settings": settings})
    data = outcome.value if hasattr(outcome, "value") else outcome
    assert modified
    assert physical in runner.source_fingerprints
    assert data.head(10)[["ID", "Value"]].values.tolist() == [["000001", "5,0"]]
    assert data.table_name in tables(runner._store()) - baseline_tables
