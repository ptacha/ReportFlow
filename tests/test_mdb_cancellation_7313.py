"""MDB cancellation stops reader fallback and bounded ADO subprocess waits."""
from __future__ import annotations

import copy
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time
from decimal import Decimal

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
import app.mdb_reader as mdb
import app.mdb_worker as native_worker
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
import app.tasks.mdb_runtime as runtime


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("MDB cancellation"),
                              run_id="mdb_cancellation")
    try:
        yield instance
    finally:
        instance.close()


def table_names(runner):
    with runner._store().connect() as connection:
        return set(row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ))


@pytest.mark.parametrize("phase,expected_calls", [
    ("standard", ["standard"]),
    ("legacy-null-bitmap", ["standard", "legacy-null-bitmap"]),
    ("ado-oledb", ["standard", "ado-oledb"]),
    ("odbc-ace", ["standard", "ado-oledb", "odbc-ace"]),
])
def test_cancelled_mdb_reader_does_not_start_another_fallback_or_leave_output(
    runner, tmp_path, monkeypatch, phase, expected_calls
):
    source = tmp_path / "source.mdb"
    payload = b"MDB cancellation reader fixture"
    source.write_bytes(payload)
    calls = []

    def chunks(mode):
        calls.append(mode)
        if mode == phase:
            yield pd.DataFrame({"A": ["untouched"]}, dtype=object)
            raise ScenarioCancelled("MDB-Test wurde gestoppt")
        if phase == "legacy-null-bitmap" and mode == "standard":
            # A decoded but wholly empty primary result invokes the legacy
            # recovery path while the first temporary table still exists.
            yield pd.DataFrame({"A": [None]}, dtype=object)
            return
        raise mdb.MDBContentError("Reader unavailable in this cancellation test")

    monkeypatch.setattr(runtime, "reader1_runtime_safe", lambda: True)
    monkeypatch.setattr(runtime, "iter_mdb_worker_chunks",
                        lambda *_args, **kwargs: chunks(kwargs["mode"]))
    monkeypatch.setattr(runtime, "iter_mdb_ado_chunks",
                        lambda *_args, **_kwargs: chunks("ado-oledb"))
    settings = copy.deepcopy(STEP_TEMPLATES["mdb_load"])
    settings.update(file=str(source), table="Business", selected_columns=["A"],
                    discovered_columns=["A"])
    before = table_names(runner)

    with pytest.raises(ScenarioCancelled, match="MDB-Test wurde gestoppt"):
        runner._mdb_load({"type": "mdb_load", "inputs": {}, "output": "raw", "settings": settings})

    assert calls == expected_calls
    assert table_names(runner) == before
    assert runner.values == {}
    assert source.read_bytes() == payload


def launch_stalled_ado(monkeypatch, tmp_path, *, emit_meta):
    source = tmp_path / "stalled.mdb"
    source.write_bytes(b"MDB stalled ADO fixture")
    original_popen = subprocess.Popen
    processes = []
    meta = json.dumps({"type": "meta", "columns": ["A"]})
    script = "import time\n"
    if emit_meta:
        script += f"print({meta!r}, flush=True)\n"
    script += "time.sleep(20)\n"

    def start(_command, **kwargs):
        process = original_popen([sys.executable, "-u", "-c", script], **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(mdb, "_powershell_candidates", lambda: [("test", "powershell")])
    monkeypatch.setattr(mdb, "_ado_helper_script", lambda: tmp_path / "reader.ps1")
    monkeypatch.setattr(mdb.subprocess, "Popen", start)
    return source, processes


def test_stalled_ado_after_metadata_is_cancelled_and_process_is_reaped(tmp_path, monkeypatch):
    source, processes = launch_stalled_ado(monkeypatch, tmp_path, emit_meta=True)
    started = time.monotonic()

    def check_cancelled():
        if time.monotonic() - started >= 0.2:
            raise ScenarioCancelled("Stalled ADO was cancelled")

    try:
        with pytest.raises(ScenarioCancelled, match="Stalled ADO was cancelled"):
            list(mdb.iter_mdb_ado_chunks(source, "Business", chunk_size=500,
                                        check_cancelled=check_cancelled))
        assert time.monotonic() - started < 5
        assert len(processes) == 1
        assert processes[0].poll() is not None
        assert source.read_bytes() == b"MDB stalled ADO fixture"
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_stalled_ado_before_metadata_has_a_bounded_response_wait(tmp_path, monkeypatch):
    source, processes = launch_stalled_ado(monkeypatch, tmp_path, emit_meta=False)
    monkeypatch.setattr(mdb, "_ADO_RESPONSE_TIMEOUT_SECONDS", 0.2)
    started = time.monotonic()
    try:
        with pytest.raises((mdb.MDBAlternativeReaderUnavailable, mdb.MDBContentError)) as error:
            list(mdb.iter_mdb_ado_chunks(source, "Business", chunk_size=500))
        assert time.monotonic() - started < 5
        assert "Keine Antwort" in str(error.value) or "timeout" in str(error.value).lower()
        assert len(processes) == 1
        assert processes[0].poll() is not None
        assert source.read_bytes() == b"MDB stalled ADO fixture"
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def _stalled_native_reader(connection, path, _table, options):
    marker = Path(path + ".started")
    staged = marker.with_name(marker.name + ".tmp")
    with staged.open("w", encoding="utf-8") as handle:
        json.dump({"pid": os.getpid(), "mode": options["mode"]}, handle)
        handle.flush()
    os.replace(staged, marker)
    try:
        time.sleep(20)
    finally:
        connection.close()


@pytest.mark.parametrize("mode", ["standard", "legacy-null-bitmap", "odbc-ace"])
def test_native_reader_blocked_inside_spawned_process_can_be_cancelled(tmp_path, monkeypatch, mode):
    source = tmp_path / "native.mdb"
    source.write_bytes(b"MDB native stall fixture")
    marker = Path(str(source) + ".started")
    monkeypatch.setattr(native_worker, "_mdb_reader_worker", _stalled_native_reader)
    started = time.monotonic()

    def check_cancelled():
        if marker.exists():
            raise ScenarioCancelled("Native MDB was cancelled")
        assert time.monotonic() - started < 5, "Spawned reader did not start"

    with pytest.raises(ScenarioCancelled, match="Native MDB was cancelled"):
        list(native_worker.iter_mdb_worker_chunks(source, "Business", mode=mode,
                                                 check_cancelled=check_cancelled))

    details = json.loads(marker.read_text())
    assert details["mode"] == mode
    assert details["pid"] not in {child.pid for child in multiprocessing.active_children()}
    assert time.monotonic() - started < 5
    assert source.read_bytes() == b"MDB native stall fixture"


def _native_value_reader(connection, _path, _table, _options):
    try:
        frame = pd.DataFrame({"ID": [9007199254740993, None],
                              "Decimal": [Decimal("1.234567890123456789"), None]}, dtype=object)
        frame.attrs["mdb_decoded_columns"] = ["ID", "Decimal"]
        connection.send(("chunk", frame))
        connection.send(("done",))
    finally:
        connection.close()


def _chunk_then_stall_native_reader(connection, path, _table, _options):
    Path(path + ".started").write_text(str(os.getpid()))
    try:
        connection.send(("chunk", pd.DataFrame({"A": ["first batch"]})))
        time.sleep(20)
    finally:
        connection.close()


def test_closing_native_iterator_after_first_chunk_reaps_blocked_worker(tmp_path, monkeypatch):
    source = tmp_path / "early_close.mdb"
    source.write_bytes(b"MDB native early-close fixture")
    monkeypatch.setattr(native_worker, "_mdb_reader_worker", _chunk_then_stall_native_reader)
    iterator = native_worker.iter_mdb_worker_chunks(source, "Business")
    try:
        first = next(iterator)
        assert first["A"].tolist() == ["first batch"]
        pid = int(Path(str(source) + ".started").read_text())
        started = time.monotonic()

        iterator.close()

        assert time.monotonic() - started < 5
        assert pid not in {child.pid for child in multiprocessing.active_children()}
        assert source.read_bytes() == b"MDB native early-close fixture"
    finally:
        iterator.close()


def test_spawned_native_reader_preserves_exact_values_nulls_and_column_metadata(tmp_path, monkeypatch):
    source = tmp_path / "native.mdb"
    source.write_bytes(b"MDB native protocol fixture")
    monkeypatch.setattr(native_worker, "_mdb_reader_worker", _native_value_reader)

    chunks = list(native_worker.iter_mdb_worker_chunks(source, "Business"))

    assert len(chunks) == 1
    frame = chunks[0]
    assert frame["ID"].iloc[0] == 9007199254740993
    assert isinstance(frame["ID"].iloc[0], int)
    assert frame["ID"].iloc[1] is None
    assert frame["Decimal"].iloc[0] == Decimal("1.234567890123456789")
    assert frame["Decimal"].iloc[1] is None
    assert frame.attrs["mdb_decoded_columns"] == ["ID", "Decimal"]
    assert source.read_bytes() == b"MDB native protocol fixture"
