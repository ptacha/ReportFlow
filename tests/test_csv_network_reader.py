"""A blocked network CSV reader is owned, observable and cancellable."""
from __future__ import annotations

import io
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time
import zipfile

import pytest

from app.core.csv_network_reader import CsvNetworkReaderSession, MAX_READ_BYTES, csv_network_worker
from app.core.execution import ScenarioCancelled


class Runner:
    def __init__(self, *, network=True):
        self.network = network
        self.source_fingerprints = {}
        self.current_source_label = ""
        self.messages = []
        self.cancel_check = lambda: None

    def _resolve(self, value):
        return Path(value)

    def _is_network_path(self, path):
        return self.network

    def _check_cancelled(self):
        self.cancel_check()

    def _log(self, value):
        self.messages.append(value)


def blocked_worker(connection, snapshot):
    """An actual spawned process holds the requested operation until killed."""
    connection.send(("reader_ready", {}))
    while True:
        command, payload = connection.recv()
        if command == snapshot["blocked_command"]:
            Path(snapshot["sentinel"]).write_text(str(multiprocessing.current_process().pid), encoding="utf-8")
            time.sleep(60)
        elif command == "open":
            path = Path(payload["path"])
            info = path.stat()
            connection.send(("ok", {"name": path.name, "source_path": str(path), "fingerprint": {
                "path": str(path), "size": info.st_size, "modified_ns": info.st_mtime_ns}}))
        elif command == "read":
            connection.send(("ok", b""))
        elif command == "close":
            connection.send(("ok", None))


def observed_production_worker(connection, snapshot):
    """Delegate the actual reader while forbidding source I/O after its close."""
    source = os.path.normcase(os.path.abspath(snapshot["source"]))
    log = Path(snapshot["log"])
    state = {"closed": False}
    original_stat, original_resolve = Path.stat, Path.resolve

    def record(event):
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")

    def matches(value):
        return os.path.normcase(os.path.abspath(os.fspath(value))) == source

    def check(event, path):
        if matches(path):
            record({"event": event, "after_close": state["closed"]})
            assert not state["closed"], "Completed network source was accessed again"

    def observed_stat(path, *args, **kwargs):
        check("stat", path)
        return original_stat(path, *args, **kwargs)

    def observed_resolve(path, *args, **kwargs):
        check("resolve", path)
        return original_resolve(path, *args, **kwargs)

    def audit(event, values):
        if event == "open" and isinstance(values[0], (str, bytes)):
            check("open", os.fsdecode(values[0]))

    class ObservedConnection:
        def recv(self):
            command, payload = connection.recv()
            if command == "open":
                state["closed"] = False
            if command == "close":
                state["closed"] = True
            record({"command": command})
            return command, payload

        def send(self, value):
            return connection.send(value)

        def close(self):
            return connection.close()

    Path.stat, Path.resolve = observed_stat, observed_resolve
    sys.addaudithook(audit)
    try:
        csv_network_worker(ObservedConnection(), snapshot)
    finally:
        Path.stat, Path.resolve = original_stat, original_resolve


def test_local_reference_does_not_start_or_canonicalize_in_network_session(monkeypatch, tmp_path):
    runner = Runner(network=False)
    monkeypatch.setattr(Path, "resolve", lambda *_a, **_k: pytest.fail("Parent must not stat/canonicalize network paths"))
    with CsvNetworkReaderSession(runner) as session:
        assert not session.handles({"kind": "file", "path": str(tmp_path / "missing.csv")})
        assert not session.handles({"kind": "zip", "archive_path": str(tmp_path / "missing.zip"), "member_path": "a.csv"})
        assert session.process_pid is None


def test_single_child_reused_exact_bytes_nonseekable_and_source_fingerprints(tmp_path):
    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    payload = b"ID;Text\n" + ("0001;München\n" * 44000).encode("utf-8")
    first.write_bytes(payload)
    second.write_bytes(b"ID;Text\n0002;second\n")
    runner = Runner()
    with CsvNetworkReaderSession(runner) as session:
        assert session.handles({"kind": "file", "path": str(first)})
        with session.open_reference({"kind": "file", "path": str(first)}) as (binary, name, path):
            pid = session.process_pid
            assert name == first.name and Path(path) == first.resolve()
            assert not binary.seekable()
            with pytest.raises(io.UnsupportedOperation):
                binary.seek(0)
            beginning = binary.read(MAX_READ_BYTES + 1)
            assert beginning == payload[:MAX_READ_BYTES + 1]
            buffer = bytearray(13)
            assert binary.readinto(buffer) == len(buffer)
            assert beginning + bytes(buffer) + binary.read() == payload
        with session.open_reference({"kind": "file", "path": str(second)}) as (binary, name, path):
            assert session.process_pid == pid
            assert binary.read() == second.read_bytes()
        assert {p.name for p in runner.source_fingerprints} == {"first.csv", "second.csv"}
    assert session.process_exitcode is not None
    assert pid not in {child.pid for child in multiprocessing.active_children()}
    assert first.read_bytes() == payload


def test_network_zip_member_and_original_archive_coordinates(tmp_path):
    archive = tmp_path / "source.zip"
    payload = "ID;Text\n0001;😀\n".encode("utf-16")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("nested/one.csv", payload)
    original = archive.read_bytes()
    runner = Runner()
    with CsvNetworkReaderSession(runner) as session:
        reference = {"kind": "zip", "archive_path": str(archive), "member_path": "nested/one.csv"}
        assert session.handles(reference)
        with session.open_reference(reference) as (binary, name, path):
            assert name == "one.csv" and path == f"{archive.resolve()}::nested/one.csv"
            assert binary.read() == payload
    assert archive.read_bytes() == original


@pytest.mark.parametrize("change", ["modify", "delete"])
def test_completed_network_read_keeps_imported_snapshot_after_source_change(tmp_path, monkeypatch, change):
    source = tmp_path / "source.csv"
    source.write_bytes(b"ID\n0001\n")
    runner = Runner()
    with CsvNetworkReaderSession(runner) as session:
        with session.open_reference({"kind": "file", "path": str(source)}) as (binary, *_):
            assert binary.read() == b"ID\n0001\n"
        if change == "modify":
            source.write_bytes(b"ID\n000000002\n")
        else:
            source.unlink()
        # A completed import does not contact the server again on session exit.
        monkeypatch.setattr(session, "_request", lambda *_a, **_k: pytest.fail("No post-read network request"))
        assert next(iter(runner.source_fingerprints)).name == source.name


def test_later_explicit_network_read_uses_its_current_source_data(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(b"ID\n0001\n")
    runner = Runner()
    with CsvNetworkReaderSession(runner) as session:
        for expected in (b"ID\n0001\n", b"ID\n0002\n0003\n"):
            source.write_bytes(expected)
            with session.open_reference({"kind": "file", "path": str(source)}) as (binary, *_):
                assert binary.read() == expected
    assert len(runner.source_fingerprints) == 1


@pytest.mark.parametrize("change", ["modify", "delete"])
def test_production_child_only_inspects_source_at_open_and_never_after_read(tmp_path, change):
    source, log = tmp_path / "source.csv", tmp_path / "operations.jsonl"
    payload = "ID;Text\n0001;München\n".encode("utf-8")
    source.write_bytes(payload)
    runner = Runner()
    session = CsvNetworkReaderSession(runner, _worker_target=observed_production_worker,
        _worker_snapshot={"source": str(source), "log": str(log)})
    with session:
        with session.open_reference({"kind": "file", "path": str(source)}) as (binary, *_):
            assert binary.read() == payload
        if change == "modify":
            source.write_bytes(b"replacement")
        else:
            source.unlink()
    operations = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    commands = [item["command"] for item in operations if "command" in item]
    assert commands[0] == "open" and commands[-1] == "close" and set(commands) == {"open", "read", "close"}
    for event in ("resolve", "stat", "open"):
        assert sum(item.get("event") == event for item in operations) == 1
    assert all(not item.get("after_close") for item in operations)
    assert session.process_exitcode is not None
    assert session.process_pid not in {child.pid for child in multiprocessing.active_children()}


def test_missing_source_preserves_builtin_error_category_and_closes_child(tmp_path):
    runner = Runner()
    session = CsvNetworkReaderSession(runner)
    with pytest.raises(FileNotFoundError):
        with session.open_reference({"kind": "file", "path": str(tmp_path / "missing.csv")}):
            pytest.fail("Missing network source cannot produce a stream")
    assert session.process_pid is not None and session.process_exitcode is not None
    assert session.process_pid not in {child.pid for child in multiprocessing.active_children()}


@pytest.mark.parametrize("command", ["open", "read", "close"])
@pytest.mark.parametrize("callback", [False, True])
def test_blocked_operations_emit_honest_wait_and_cancel_reaps_owned_child(tmp_path, command, callback):
    source, sentinel = tmp_path / "blocked.csv", tmp_path / "started.txt"
    source.write_bytes(b"ID\n0001\n")
    runner = Runner()
    reports = []
    requested_at = []
    state = {"files": 0, "rows": 0}
    observed_started = []

    def cancel():
        if sentinel.exists():
            if not observed_started:
                observed_started.append(time.monotonic())
            if time.monotonic() - observed_started[0] >= 0.25:
                requested_at.append(time.monotonic())
                raise ScenarioCancelled("Stop requested")

    runner.cancel_check = cancel
    on_wait = (lambda phase, path, elapsed: reports.append((phase, path, elapsed, dict(state)))) if callback else None
    session = CsvNetworkReaderSession(runner, on_wait=on_wait,
        wait_message_seconds=0.05, _worker_target=blocked_worker,
        _worker_snapshot={"blocked_command": command, "sentinel": str(sentinel)})
    with pytest.raises(ScenarioCancelled, match="Stop requested"):
        with session:
            with session.open_reference({"kind": "file", "path": str(source)}) as (binary, *_):
                if command == "read":
                    binary.read(2)
    assert sentinel.exists(), "The worker must actually reach the blocked I/O command"
    assert requested_at and time.monotonic() - requested_at[0] < 1.5
    assert session.process_exitcode is not None
    assert session.process_pid not in {child.pid for child in multiprocessing.active_children()}
    if callback:
        assert reports and not runner.messages, "A caller-owned progress callback must not cause duplicate generic log lines"
        assert all(snapshot == {"files": 0, "rows": 0} for _phase, _path, _elapsed, snapshot in reports)
        waits = [report for report in reports if report[1] == str(source)]
        assert len(waits) >= 2 and waits[-1][2] >= waits[0][2]
    else:
        assert runner.messages and not reports
    assert source.read_bytes() == b"ID\n0001\n"
