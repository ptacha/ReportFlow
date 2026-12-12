from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import data_reserve


@pytest.mark.skipif(os.name != "nt", reason="Windows drive paths")
def test_default_reserve_directory_uses_windows_drive_instead_of_profile_temp(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"D:\Windows")
    monkeypatch.setenv("TEMP", r"C:\Users\example\AppData\Local\Temp")

    assert data_reserve.default_reserve_directory() == Path(r"D:\Temp")


def _put(root: Path, name: str, content: bytes = b"reportflow") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def test_reserve_contains_recoverable_data_with_independent_result_and_table_options(tmp_path):
    root = tmp_path / "data"
    contents = {
        ".reportflow-paths.json": b"{}",
        "scenarios/one/scenario.json": b'{"name":"Test"}',
        "scenarios/one/scenario.json.bak": b'{"name":"Test"}',
        "scenarios/one/versions/rev.json": b"{}",
        "scenarios/one/runs/run.json": b'{"status":"success"}',
        "scenarios/one/results/Report.csv": b"column\nvalue\n",
        "scenarios/one/cache/run_01/pipeline.sqlite": b"checkpoint",
    }
    for name, payload in contents.items():
        _put(root, name, payload)
    _put(root, "scenarios/one/cache/preview_old/pipeline.sqlite")
    _put(root, "scenarios/one/results/.rf_csv_export_incomplete/report.csv")
    _put(root, "scenarios/one/scenario.json.transaction.tmp")
    _put(root, ".reportflow-workspace.lock")
    _put(root, ".write_test_pending")
    _put(root, data_reserve.RESERVE_SETTINGS_FILENAME)
    _put(root, data_reserve.RESERVE_SETTINGS_FILENAME + ".bak")
    target = tmp_path / "reserve" / data_reserve.RESERVE_FILENAME

    reserve = data_reserve.create_data_reserve(root, target)
    assert reserve.path == target
    with ZipFile(reserve.path) as archive:
        expected = {"data/" + name: payload for name, payload in contents.items() if "/cache/" not in name}
        assert {name: archive.read(name) for name in archive.namelist()} == expected
    assert reserve.file_count == len(expected)
    assert reserve.source_bytes == sum(map(len, expected.values()))
    assert reserve.archive_bytes == target.stat().st_size

    data_reserve.create_data_reserve(root, target, include_results=False, include_tables=True)
    with ZipFile(target) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == {
            "data/" + name: payload for name, payload in contents.items() if "/results/" not in name
        }


def test_failed_or_cancelled_reserve_preserves_previous_archive(tmp_path, monkeypatch):
    root = tmp_path / "data"
    _put(root, "scenarios/one/scenario.json")
    target = tmp_path / data_reserve.RESERVE_FILENAME
    data_reserve.create_data_reserve(root, target)
    previous = target.read_bytes()
    _put(root, "scenarios/one/ui_state.json", b"{}")

    # Cancel after the new archive has begun so the atomic replacement
    # guarantee covers staging and cleanup, not just the initial check.
    def cancel_once_staged():
        return any(tmp_path.glob(f".{target.name}.*.tmp"))

    with pytest.raises(data_reserve.ReserveCancelled):
        data_reserve.create_data_reserve(root, target, cancelled=cancel_once_staged)
    assert target.read_bytes() == previous
    assert not list(tmp_path.glob("*.tmp"))

    verify = data_reserve._verify_archive

    def mutate_after_verification(*args):
        verify(*args)
        _put(root, "scenarios/one/newly_added.json", b"{}")

    monkeypatch.setattr(data_reserve, "_verify_archive", mutate_after_verification)
    with pytest.raises(OSError, match="geändert"):
        data_reserve.create_data_reserve(root, target)
    assert target.read_bytes() == previous
    assert not list(tmp_path.glob("*.tmp"))


def test_reserve_rejects_recursive_destination_and_active_sqlite(tmp_path):
    root = tmp_path / "data"
    _put(root, "scenarios/one/cache/run_01/pipeline.sqlite")
    _put(root, "scenarios/one/cache/run_01/pipeline.sqlite-wal")
    target_inside = root / "sub" / data_reserve.RESERVE_FILENAME
    with pytest.raises(ValueError, match="außerhalb"):
        data_reserve.create_data_reserve(root, target_inside)
    assert not target_inside.parent.exists()

    target = tmp_path / data_reserve.RESERVE_FILENAME
    with pytest.raises(OSError, match="Zwischentabellen"):
        data_reserve.create_data_reserve(root, target, include_tables=True)
    assert not target.exists()


def test_automatic_reserve_skips_unchanged_data_and_updates_changed_snapshot(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    target = tmp_path / data_reserve.RESERVE_FILENAME
    assert not data_reserve.create_data_reserve(root, target, skip_unchanged=True).updated
    assert not target.exists()
    _put(root, "scenarios/one/scenario.json", b'{"name":"original"}')
    assert data_reserve.create_data_reserve(root, target, skip_unchanged=True).updated
    previous = target.stat()

    def unexpected_copy(*args):
        pytest.fail("unchanged files must not be recompressed")

    with monkeypatch.context() as patch:
        patch.setattr(data_reserve, "_copy_member", unexpected_copy)
        unchanged = data_reserve.create_data_reserve(root, target, skip_unchanged=True)
    assert not unchanged.updated
    assert target.stat().st_mtime_ns == previous.st_mtime_ns
    _put(root, "scenarios/one/scenario.json", b'{"name":"edited scenario"}')
    assert data_reserve.create_data_reserve(root, target, skip_unchanged=True).updated
    with ZipFile(target) as archive:
        assert archive.read("data/scenarios/one/scenario.json") == b'{"name":"edited scenario"}'


def test_automatic_reserve_does_not_overwrite_unrelated_archive_or_other_root(tmp_path):
    root = tmp_path / "data"
    other_root = tmp_path / "other-data"
    _put(root, "scenarios/one/scenario.json")
    _put(other_root, "scenarios/one/scenario.json")
    target = tmp_path / data_reserve.RESERVE_FILENAME
    with ZipFile(target, "w") as unrelated:
        unrelated.writestr("report.txt", "user data")
    previous = target.read_bytes()
    with pytest.raises(ValueError, match="gehört nicht"):
        data_reserve.create_data_reserve(root, target, skip_unchanged=True)
    assert target.read_bytes() == previous

    data_reserve.create_data_reserve(root, target)
    previous = target.read_bytes()
    with pytest.raises(ValueError, match="gehört nicht"):
        data_reserve.create_data_reserve(other_root, target, skip_unchanged=True)
    assert target.read_bytes() == previous
    with pytest.raises(ValueError, match="anderen Datenauswahl"):
        data_reserve.create_data_reserve(root, target, include_results=False, skip_unchanged=True)
    assert target.read_bytes() == previous


def test_automatic_reserve_repairs_identifiable_bad_zip(tmp_path):
    root = tmp_path / "data"
    relative = "scenarios/one/scenario.json"
    original = b'{"name":"intact"}'
    _put(root, relative, original)
    target = tmp_path / data_reserve.RESERVE_FILENAME
    data_reserve.create_data_reserve(root, target, skip_unchanged=True)
    with ZipFile(target) as archive:
        member = archive.getinfo("data/" + relative)
    payload = bytearray(target.read_bytes())
    # Tamper with the compressed payload while keeping the member inventory
    # and the archive comment intact.
    offset = member.header_offset
    name_length = int.from_bytes(payload[offset + 26:offset + 28], "little")
    extra_length = int.from_bytes(payload[offset + 28:offset + 30], "little")
    payload[offset + 30 + name_length + extra_length + 2] ^= 0x40
    target.write_bytes(payload)
    assert data_reserve.create_data_reserve(root, target, skip_unchanged=True).updated
    with ZipFile(target) as repaired:
        assert repaired.read("data/" + relative) == original


def test_dated_reserve_keeps_previous_versions_and_deduplicates_same_second(tmp_path, monkeypatch):
    class LocalTime(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 10, 16, 7, 9)

    monkeypatch.setattr(data_reserve, "datetime", LocalTime)
    root = tmp_path / "data"
    relative = "scenarios/one/scenario.json"
    _put(root, relative, b'{"name":"original"}')
    legacy = tmp_path / data_reserve.RESERVE_FILENAME
    data_reserve.create_data_reserve(root, legacy, include_results=False)
    legacy_bytes = legacy.read_bytes()

    first = data_reserve.create_automatic_data_reserve(root, tmp_path)
    assert first.updated
    assert first.path.name == "ReportFlow_Data_Reserve_2026-11-10_16-07-09.zip"
    original_bytes = first.path.read_bytes()
    unchanged = data_reserve.create_automatic_data_reserve(root, tmp_path)
    assert not unchanged.updated and unchanged.path == first.path

    _put(root, relative, b'{"name":"edited scenario"}')
    second = data_reserve.create_automatic_data_reserve(root, tmp_path)
    assert second.updated
    assert second.path.name == "ReportFlow_Data_Reserve_2026-11-10_16-07-09_1.zip"
    assert first.path.read_bytes() == original_bytes
    assert legacy.read_bytes() == legacy_bytes
    with ZipFile(second.path) as archive:
        assert archive.read("data/" + relative) == b'{"name":"edited scenario"}'
    unchanged = data_reserve.create_automatic_data_reserve(root, tmp_path)
    assert not unchanged.updated and unchanged.path == second.path


def test_dated_reserve_ignores_invalid_and_unrelated_copies(tmp_path):
    root = tmp_path / "data"
    other = tmp_path / "other"
    _put(root, "scenarios/one/scenario.json")
    _put(other, "scenarios/one/scenario.json")
    first = data_reserve.create_automatic_data_reserve(root, tmp_path)
    foreign = tmp_path / "ReportFlow_Data_Reserve_2100-01-01_00-00-01.zip"
    data_reserve.create_data_reserve(other, foreign, include_results=False)
    different_profile = tmp_path / "ReportFlow_Data_Reserve_2100-01-01_00-00-03.zip"
    data_reserve.create_data_reserve(root, different_profile)
    corrupt = tmp_path / "ReportFlow_Data_Reserve_2100-01-01_00-00-02.zip"
    corrupt.write_bytes(first.path.read_bytes()[:40])
    before = {path: path.read_bytes() for path in tmp_path.glob("*.zip")}

    unchanged = data_reserve.create_automatic_data_reserve(root, tmp_path)

    assert not unchanged.updated and unchanged.path == first.path
    assert {path: path.read_bytes() for path in tmp_path.glob("*.zip")} == before
