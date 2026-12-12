import json
import os

import pytest

from app.storage_maintenance import clean_preview_cache, clean_storage, scan_storage


def _saved_run(scenario, day, *, status="success", suffix="a1234f"):
    run_id = f"run_202611{day:02d}_103000_{suffix}"
    record = scenario / "runs" / f"{run_id}.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({
        "id": run_id,
        "scenario_id": scenario.name,
        "status": status,
        "finished_at": None if status == "running" else f"2026-11-{day:02d}T10:45:00",
    }), encoding="utf-8")
    database = scenario / "cache" / run_id / "pipeline.sqlite"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"table-data")
    return record, database


def test_disk_usage_counts_reports_and_reclaims_only_safe_saved_tables(tmp_path):
    data = tmp_path / "data"
    scenario = data / "scenarios" / "one"
    obsolete_record, obsolete = _saved_run(scenario, 1)
    _, protected = _saved_run(scenario, 2)
    _, busy = _saved_run(scenario, 3)
    _, latest = _saved_run(scenario, 4, status="error")
    _, same_time = _saved_run(scenario, 4, suffix="b1234f")
    busy.with_name("pipeline.sqlite-wal").write_bytes(b"pending")
    preview = scenario / "cache" / "preview_20261101_103000_a1234f" / "pipeline.sqlite"
    preview.parent.mkdir()
    preview.write_bytes(b"possible active preview")
    report = scenario / "results" / "export.csv"
    report.parent.mkdir()
    report.write_bytes(b"result-data")
    (data / "preferences.json").write_bytes(b"{}")
    outside = tmp_path / "outside.csv"
    outside.write_bytes(b"external results are not in data")

    before = scan_storage(data, protected_caches=(protected,))
    assert before.results == report.stat().st_size
    assert before.tables == sum(p.stat().st_size for p in scenario.glob("cache/*/*"))
    assert before.other == 2 + sum(p.stat().st_size for p in scenario.glob("runs/*.json"))
    assert before.reclaimable == obsolete.stat().st_size

    cleanup = clean_storage(data, protected_caches=(protected.parent,))
    assert cleanup.removed_count == 1
    assert cleanup.removed_bytes == before.reclaimable
    assert not cleanup.failed
    assert not obsolete.exists()
    assert all(p.is_file() for p in (obsolete_record, protected, busy, latest, same_time, preview, report, outside))
    after = scan_storage(data, protected_caches=(protected,))
    assert before.total - after.total == before.reclaimable
    assert after.reclaimable == 0


def test_storage_cleanup_defers_for_active_latest_run_and_skips_aliases(tmp_path):
    data = tmp_path / "data"
    scenario = data / "scenarios" / "one"
    _, older = _saved_run(scenario, 1)
    _, running = _saved_run(scenario, 2, status="running")
    assert scan_storage(data).reclaimable == 0
    assert clean_storage(data).removed_count == 0
    assert older.exists() and running.exists()

    outside = tmp_path / "external"
    outside.mkdir()
    (outside / "external-data").write_bytes(b"private")
    (outside / "pipeline.sqlite").write_bytes(b"not an application cache")
    baseline = scan_storage(data)
    alias = data / "external-alias"
    preview_alias = running.parent.parent / "preview_20261101_103000_a1234f"
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(outside), str(alias))
        CreateJunction(str(outside), str(preview_alias))
    else:
        alias.symlink_to(outside, target_is_directory=True)
        preview_alias.symlink_to(outside, target_is_directory=True)
    assert scan_storage(data) == baseline
    assert clean_preview_cache(data).removed_count == 0
    with pytest.raises(OSError):
        scan_storage(alias)
    assert (outside / "external-data").read_bytes() == b"private"
    assert (outside / "pipeline.sqlite").read_bytes() == b"not an application cache"
