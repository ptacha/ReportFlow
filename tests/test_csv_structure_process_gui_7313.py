"""Real child-process cancellation and bounded CSV discovery stay off the GUI thread."""
from __future__ import annotations

import os
import json
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.ui.csv_structure_process import CsvStructureController


class OwnedProcessProbe:
    """Stable OS handle for a PID reported by one of this test's own workers."""

    def __init__(self, pid):
        self.pid = pid
        self.handle = None
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            self.kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            self.kernel.OpenProcess.restype = wintypes.HANDLE
            self.kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            self.kernel.WaitForSingleObject.restype = wintypes.DWORD
            self.kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
            self.kernel.TerminateProcess.restype = wintypes.BOOL
            self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            self.kernel.CloseHandle.restype = wintypes.BOOL
            self.handle = self.kernel.OpenProcess(0x00100001, False, pid)  # SYNCHRONIZE | PROCESS_TERMINATE
            assert self.handle, f"Unable to observe this test's worker PID {pid}"

    def exited(self):
        if self.handle:
            return self.kernel.WaitForSingleObject(self.handle, 0) == 0
        try:
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return True
        return False

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        if self.handle:
            if not self.exited():
                # Failure cleanup only; never target a PID outside our worker.
                self.kernel.TerminateProcess(self.handle, 1)
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def worker_result(connection, snapshot):
    """Importable spawn target, optionally finish before Qt delivers queued events."""
    connection.send(("progress", {"phase": "reading", "path": "QA.csv", "files": 1,
                                   "records": 1, "folders": None, "pid": os.getpid()}))
    time.sleep(float(snapshot.get("delay", 0)))
    connection.send(("result", {"status": "ok", "columns": ["ID", "Text"],
                                 "files": 1, "records": 2, "marker": snapshot.get("marker")}))
    if snapshot.get("sentinel"):
        Path(snapshot["sentinel"]).write_text("result sent", encoding="utf-8")
    connection.close()


def worker_hang(connection, snapshot):
    connection.send(("progress", {"phase": "reading", "path": "blocked-QA.csv", "files": 1,
                                   "records": 0, "folders": None, "pid": os.getpid()}))
    time.sleep(30)
    connection.send(("result", {"status": "ok", "marker": "must never arrive"}))
    connection.close()


def worker_heartbeat(connection, snapshot):
    counter_key = snapshot.get("counter_key", "records")
    for index in range(6):
        packet = {"phase": "upstream" if counter_key == "upstream_current" else "reading",
                  "path": "QA.csv", "files": 0, "records": 0, "folders": None, "pid": os.getpid()}
        packet[counter_key] = index + 1
        if counter_key == "upstream_current":
            packet["upstream_total"] = 6
        connection.send(("progress", packet))
        time.sleep(0.25)
    connection.send(("result", {"status": "ok", "records": 6, "marker": "alive"}))
    connection.close()


def worker_error(connection, snapshot):
    connection.send(("error", "QA parser failed"))
    connection.close()


def worker_malformed(connection, snapshot):
    connection.send(("result", {"status": "ok"}, "not part of the protocol"))
    connection.close()


def worker_clock_only(connection, snapshot):
    for index in range(300):
        connection.send(("progress", {"phase": "reading", "path": "blocked-QA.csv", "files": 1,
                                       "records": 0, "folders": None, "elapsed_seconds": index / 10,
                                       "message": f"clock heartbeat{index}", "pid": os.getpid()}))
        time.sleep(0.1)
    connection.send(("result", {"status": "ok", "marker": "must not arrive"}))


def worker_rapid_progress_then_hang(connection, snapshot):
    connection.send(("progress", {"phase": "candidate", "path": "first-A.csv", "files": 0,
                                   "records": 0, "folders": 1, "pid": os.getpid()}))
    connection.send(("progress", {"phase": "read_csv", "path": "last-B.csv", "files": 1,
                                   "records": 0, "folders": 1, "pid": os.getpid()}))
    time.sleep(30)


def worker_with_grandchild(connection, snapshot):
    native = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    ready = Path(snapshot["native_ready"])
    literal = str(ready).replace("'", "''")
    command = f"[System.IO.File]::WriteAllText('{literal}', 'ready'); Start-Sleep -Seconds 30"
    child = subprocess.Popen([str(native), "-NoProfile", "-NonInteractive", "-Command", command],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000 if os.name == "nt" else 0)
    deadline = time.monotonic() + 6
    while not ready.exists():
        if child.poll() is not None or time.monotonic() >= deadline:
            raise RuntimeError("Native QA helper did not reach its blocked operation")
        time.sleep(0.01)
    connection.send(("progress", {"phase": "reading", "path": "blocked-QA.csv", "files": 1,
                                   "records": 0, "folders": None, "pid": os.getpid(), "child_pid": child.pid}))
    time.sleep(30)


@pytest.fixture(scope="module")
def application():
    app = QApplication.instance() or QApplication(["csv-process-behavior-tests"])
    yield app
    app.processEvents()


def spin_until(predicate, timeout=7.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    QApplication.processEvents()
    return bool(predicate())


@pytest.fixture
def controllers(application):
    created = []

    def create(**kwargs):
        kwargs.setdefault("timeout_seconds", 8)
        kwargs.setdefault("poll_seconds", 0.01)
        controller = CsvStructureController(**kwargs)
        created.append(controller)
        return controller

    yield create
    for controller in created:
        controller.shutdown()
    if not spin_until(lambda: all(not c._jobs for c in created), timeout=6):
        # Only handles owned by these tests are cleaned up if a regression made
        # the ordinary shutdown fail. The test assertions still report it.
        for controller in created:
            for job in list(controller._jobs.values()):
                process = getattr(job, "process", None)
                if process is not None:
                    try:
                        if process.is_alive():
                            process.terminate()
                    except (ValueError, OSError):
                        pass
        assert spin_until(lambda: all(not c._jobs for c in created), timeout=5), "Owned sampling processes leaked"
    for controller in created:
        controller.deleteLater()
    application.processEvents()


def observe(controller):
    progress, completed = [], []
    controller.progress.connect(lambda token, packet: progress.append((token, packet)))
    controller.completed.connect(lambda token, packet: completed.append((token, packet)))
    return progress, completed


def test_progress_and_result_come_from_a_real_child_then_process_is_reaped(controllers):
    controller = controllers(worker_target=worker_result)
    progress, completed = observe(controller)
    controller.request("one", {"delay": 0.1, "marker": "first"})
    assert spin_until(lambda: bool(progress))
    assert progress[0][0] == "one"
    assert progress[0][1]["pid"] != os.getpid()
    jobs = list(controller._jobs.values())
    assert len(jobs) == 1
    assert spin_until(lambda: bool(completed))
    assert completed == [("one", {"status": "ok", "columns": ["ID", "Text"], "files": 1,
                                  "records": 2, "marker": "first"})]
    assert spin_until(lambda: not controller._jobs)
    assert jobs[0].process_pid == progress[0][1]["pid"]
    assert jobs[0].process_exitcode is not None
    assert not controller.is_running()


def test_cancel_returns_immediately_emits_once_and_kills_a_hanging_child(controllers):
    controller = controllers(worker_target=worker_hang)
    progress, completed = observe(controller)
    beats = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: beats.append(time.monotonic()))
    timer.start()
    try:
        controller.request("hang", {})
        assert spin_until(lambda: bool(progress))
        job = next(iter(controller._jobs.values()))
        assert job.process_pid == progress[0][1]["pid"] != os.getpid()
        with OwnedProcessProbe(job.process_pid) as probe:
            started = time.monotonic()
            controller.cancel()
            assert time.monotonic() - started < 0.5, "Cancel joined a blocked process in the GUI thread"
            assert [r[1]["status"] for r in completed] == ["cancelled"]
            assert not controller.is_running()
            assert spin_until(lambda: not controller._jobs, timeout=4)
            assert job.process_exitcode is not None
            assert probe.exited(), "Cancelled worker is still alive at the OS level"
        assert len(completed) == 1, "A cancelled job delivered a late or duplicate terminal result"
        assert len(beats) >= 3, "The Qt event loop did not run while cancelling the child"
    finally:
        timer.stop()


def test_cancel_rejects_a_success_already_queued_before_gui_delivery(controllers):
    controller = controllers(worker_target=worker_result)
    _progress, completed = observe(controller)
    controller.request("queued", {"marker": "stale"})
    job = next(iter(controller._jobs.values()))
    # Deliberately withhold Qt dispatch until the child has sent its success.
    # Cancellation must invalidate that queued completion synchronously.
    deadline = time.monotonic() + 7
    while not job.isFinished() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job.isFinished(), "Supervisor did not enqueue the child's terminal result"
    controller.cancel()
    assert spin_until(lambda: not controller._jobs)
    assert [r[1]["status"] for r in completed] == ["cancelled"]
    assert all(r[0] == "queued" for r in completed)


def test_replacement_drops_old_queued_success_and_delivers_new_generation(controllers):
    controller = controllers(worker_target=worker_result)
    _progress, completed = observe(controller)
    controller.request("old", {"marker": "stale"})
    job = next(iter(controller._jobs.values()))
    deadline = time.monotonic() + 7
    while not job.isFinished() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job.isFinished()
    controller.request("new", {"marker": "current"})
    assert spin_until(lambda: any(token == "new" for token, _packet in completed))
    assert spin_until(lambda: not controller._jobs)
    assert not any(token == "old" and packet["status"] == "ok" for token, packet in completed)
    assert [(token, packet["marker"]) for token, packet in completed if packet["status"] == "ok"] == [("new", "current")]


def test_timeout_kills_child_before_terminal_and_gui_keeps_processing(controllers):
    controller = controllers(worker_target=worker_hang, timeout_seconds=1.0)
    progress, completed = observe(controller)
    beats = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: beats.append(1))
    timer.start()
    try:
        controller.request("timeout", {})
        assert spin_until(lambda: bool(progress))
        job = next(iter(controller._jobs.values()))
        with OwnedProcessProbe(job.process_pid) as probe:
            assert spin_until(lambda: bool(completed), timeout=5)
            assert completed[0][0] == "timeout"
            assert completed[0][1]["status"] == "timeout"
            assert completed[0][1].get("message") or completed[0][1].get("error", {}).get("message")
            assert job.process_exitcode is not None
            assert probe.exited(), "Timeout was published before the OS process exited"
        assert len(completed) == 1
        assert len(beats) >= 10
        assert spin_until(lambda: not controller._jobs)
    finally:
        timer.stop()


@pytest.mark.parametrize("counter_key", ["records", "upstream_current"])
def test_progress_resets_inactivity_timeout_instead_of_absolute_job_deadline(controllers, counter_key):
    controller = controllers(worker_target=worker_heartbeat, timeout_seconds=1.2)
    progress, completed = observe(controller)
    controller.request("heartbeat", {"counter_key": counter_key})
    assert spin_until(lambda: bool(completed), timeout=7)
    assert completed[0][1]["status"] == "ok"
    assert len(progress) == 6
    assert [packet[counter_key] for _token, packet in progress] == [1, 2, 3, 4, 5, 6]
    if counter_key == "upstream_current":
        assert all(packet["files"] == packet["records"] == 0 for _token, packet in progress)
    assert completed[0][1]["marker"] == "alive"
    assert spin_until(lambda: not controller._jobs)


def test_clock_only_heartbeats_do_not_hide_a_stalled_source_timeout(controllers):
    controller = controllers(worker_target=worker_clock_only, timeout_seconds=2.0)
    progress, completed = observe(controller)
    started = time.monotonic()
    controller.request("clock-only", {})
    assert spin_until(lambda: bool(progress))
    job = next(iter(controller._jobs.values()))
    with OwnedProcessProbe(job.process_pid) as probe:
        assert spin_until(lambda: bool(completed), timeout=4)
        assert completed[0][1]["status"] == "timeout"
        assert time.monotonic() - started < 6
        assert len(progress) >= 2
        assert probe.exited()
    assert spin_until(lambda: not controller._jobs)


def test_rapid_last_path_flushes_during_hang_before_timeout_without_freezing_gui(controllers):
    controller = controllers(worker_target=worker_rapid_progress_then_hang, timeout_seconds=3)
    progress, completed = observe(controller)
    beats = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: beats.append(1))
    timer.start()
    try:
        controller.request("last-path", {})
        assert spin_until(lambda: bool(progress) or bool(completed), timeout=5)
        assert progress and not completed, (progress, completed)
        job = next(iter(controller._jobs.values()))
        with OwnedProcessProbe(job.process_pid) as probe:
            assert spin_until(lambda: any(p[1].get("path") == "last-B.csv" for p in progress) or bool(completed), timeout=5)
            assert any(p[1].get("path") == "last-B.csv" for p in progress), (progress, completed)
            assert not completed, "Latest progress was not delivered until the terminal timeout"
            assert len(beats) >= 3
            controller.cancel()
            assert spin_until(lambda: not controller._jobs, timeout=4)
            assert probe.exited()
    finally:
        timer.stop()


def test_worker_error_has_one_terminal_result_and_cleans_process(controllers):
    controller = controllers(worker_target=worker_error)
    _progress, completed = observe(controller)
    controller.request("error", {})
    assert spin_until(lambda: bool(completed))
    assert len(completed) == 1
    assert completed[0][0] == "error"
    assert completed[0][1]["status"] == "error"
    assert "QA parser failed" in str(completed[0][1])
    assert spin_until(lambda: not controller._jobs)


def test_malformed_child_packet_becomes_a_terminal_error_not_a_hung_reader(controllers):
    controller = controllers(worker_target=worker_malformed)
    _progress, completed = observe(controller)
    controller.request("malformed", {})
    assert spin_until(lambda: bool(completed))
    assert len(completed) == 1
    assert completed[0][1]["status"] == "error"
    assert "Ungültige Antwort" in str(completed[0][1])
    assert spin_until(lambda: not controller._jobs)


def test_process_start_failure_is_reported_and_releases_supervisor(controllers, monkeypatch):
    from app.ui import csv_structure_process

    context = csv_structure_process.multiprocessing.get_context("spawn")
    failed = []

    class FailedProcess:
        def __init__(self):
            self.closed = False
            failed.append(self)

        def start(self):
            raise OSError("QA denied spawn")

        def close(self):
            self.closed = True

    class Context:
        Pipe = staticmethod(context.Pipe)

        def Process(self, **kwargs):
            return FailedProcess()

    monkeypatch.setattr(csv_structure_process.multiprocessing, "get_context", lambda *_: Context())
    controller = controllers(worker_target=worker_result)
    _progress, completed = observe(controller)
    controller.request("failed-start", {})
    assert spin_until(lambda: bool(completed))
    assert len(completed) == 1
    assert completed[0][1]["status"] == "error"
    assert "QA denied spawn" in str(completed[0][1])
    assert spin_until(lambda: not controller._jobs)
    assert len(failed) == 1 and failed[0].closed


def test_child_exit_between_poll_and_alive_check_still_drains_queued_success(controllers, monkeypatch):
    from app.ui import csv_structure_process

    class Connection:
        def __init__(self):
            self.poll_results = iter([False, True, True])

        def poll(self, timeout=0):
            return next(self.poll_results, True)

        def recv(self):
            return ("result", {"status": "ok", "columns": ["ID"], "marker": "queued-before-exit"})

        def send(self, packet):
            pass

        def close(self):
            pass

    class Process:
        pid = 314159
        exitcode = 0

        def __init__(self):
            self.closed = False

        def start(self):
            pass

        def is_alive(self):
            return False  # It exits immediately after the first poll returned False.

        def join(self, timeout=None):
            pass

        def close(self):
            self.closed = True

    class Scope:
        def assign(self, process):
            pass

        def start_options(self, process):
            return {}

        def close(self):
            pass

    connection, process = Connection(), Process()

    class Context:
        def Pipe(self, **kwargs):
            return connection, Connection()

        def Process(self, **kwargs):
            return process

    monkeypatch.setattr(csv_structure_process.multiprocessing, "get_context", lambda *_: Context())
    monkeypatch.setattr(csv_structure_process, "CsvStructureProcessScope", Scope)
    controller = controllers(worker_target=worker_result)
    _progress, completed = observe(controller)
    controller.request("exit-race", {})
    assert spin_until(lambda: bool(completed))
    assert completed == [("exit-race", {"status": "ok", "columns": ["ID"], "marker": "queued-before-exit"})]
    assert spin_until(lambda: not controller._jobs)
    assert process.closed


@pytest.mark.parametrize("format_mode", ["manual", "automatic"])
def test_real_engine_stops_at25_short_csv_even_below100_records(controllers, tmp_path, format_mode):
    for number in range(26):
        (tmp_path / f"{number:02d}.csv").write_text('ID;Text\n001;first\n', encoding="utf-8-sig")
    snapshot = {"step_type": "csv_merge", "settings": {
        "source_directory": str(tmp_path), "recursive": True, "include_hidden_files": True,
        "csv_format_mode": format_mode, "encoding": "utf-8-sig", "delimiter": ";",
        "quote_character": '"', "header_mode": "each_file", "column_structure_mode": "flexible",
    }, "selected_output": None, "base_directory": str(tmp_path)}
    controller = controllers()
    _progress, completed = observe(controller)
    beats = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: beats.append(1))
    timer.start()
    try:
        controller.request("native25", snapshot)
        job = next(iter(controller._jobs.values()))
        assert spin_until(lambda: bool(completed), timeout=10)
        result = completed[0][1]
        assert result["status"] == "ok", result
        assert result["files"] == 25
        assert result["records"] == 50 < 100  # Header plus one business row per file.
        assert result["columns"] == ["ID", "Text"]
        assert not result.get("errors")
        assert result["preview"]["rows"]
        assert all(row == ["001", "first"] for row in result["preview"]["rows"])
        assert job.process_pid and job.process_pid != os.getpid()
        assert len(beats) >= 2
        assert spin_until(lambda: not controller._jobs)
    finally:
        timer.stop()


def test_shutdown_never_joins_the_hanging_process_on_gui_thread(controllers):
    controller = controllers(worker_target=worker_hang)
    progress, completed = observe(controller)
    controller.request("close", {})
    assert spin_until(lambda: bool(progress))
    job = next(iter(controller._jobs.values()))
    with OwnedProcessProbe(job.process_pid) as probe:
        started = time.monotonic()
        controller.shutdown()
        assert time.monotonic() - started < 0.5
        assert not controller.is_running()
        assert spin_until(lambda: not controller._jobs, timeout=4)
        assert job.process_exitcode is not None
        assert probe.exited()
    assert all(packet["status"] == "cancelled" for _token, packet in completed)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object process-tree ownership")
def test_cancel_reaps_the_owned_grandchild_process_tree(controllers, tmp_path):
    controller = controllers(worker_target=worker_with_grandchild)
    progress, _completed = observe(controller)
    controller.request("tree", {"native_ready": str(tmp_path / "native_ready.txt")})
    assert spin_until(lambda: bool(progress))
    packet = progress[0][1]
    assert packet["pid"] != packet["child_pid"] != os.getpid()
    with OwnedProcessProbe(packet["pid"]) as parent, OwnedProcessProbe(packet["child_pid"]) as child:
        assert not parent.exited() and not child.exited(), "Native helper must be alive before cancellation"
        controller.cancel()
        assert spin_until(lambda: not controller._jobs, timeout=4)
        assert parent.exited()
        assert spin_until(child.exited, timeout=2), "Worker grandchild outlived cancellation"


def test_destroying_controller_parent_stops_process_without_qthread_destruction(controllers):
    from app.ui import csv_structure_process

    owner = QObject()
    controller = CsvStructureController(owner, worker_target=worker_hang, timeout_seconds=15, poll_seconds=0.01)
    progress, _completed = observe(controller)
    controller.request("deleted-parent", {})
    assert spin_until(lambda: bool(progress))
    job = next(iter(controller._jobs.values()))
    supervisor_identity = id(job)
    with OwnedProcessProbe(job.process_pid) as probe:
        owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert spin_until(probe.exited, timeout=4)
        assert spin_until(lambda: all(id(v) != supervisor_identity for v in csv_structure_process._LIVE_SUPERVISORS))
        assert job.process_exitcode is not None


def test_isolated_application_quit_does_not_wait_for_blocked_multiprocessing_child(tmp_path):
    source = Path(__file__).resolve().parents[1]
    helper = tmp_path / "quit_reader.py"
    marker = tmp_path / "child_pid.json"
    helper.write_text("import sys\nsys.path[:0] = " + repr([str(source), str(source / "tests")]) + "\n" + '''
import json
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from app.ui.csv_structure_process import CsvStructureController
from test_csv_structure_process_gui_7313 import worker_hang

def main():
    app = QApplication(["isolated-reader-quit"])
    controller = CsvStructureController(timeout_seconds=30, poll_seconds=0.01, worker_target=worker_hang)
    def started(token, packet):
        Path(sys.argv[1]).write_text(json.dumps({"worker_pid": packet["pid"]}), encoding="utf-8")
        QTimer.singleShot(0, app.quit)
    controller.progress.connect(started)
    controller.request("quit", {})
    QTimer.singleShot(7000, app.quit)
    return app.exec()

if __name__ == "__main__":
    raise SystemExit(main())
''', encoding="utf-8")
    environment = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    started = time.monotonic()
    process = subprocess.Popen([sys.executable, "-B", "-X", "faulthandler", str(helper), str(marker)],
                               cwd=source, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=0x08000000 if os.name == "nt" else 0)
    try:
        stdout, stderr = process.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate(timeout=3)
        pytest.fail("Application exit waited for a blocked multiprocessing child")
    assert process.returncode == 0, (stdout.decode(errors="replace"), stderr.decode(errors="replace"))
    assert time.monotonic() - started < 10
    assert marker.exists(), "The application quit before its sampling worker started"
    worker_pid = json.loads(marker.read_text(encoding="utf-8"))["worker_pid"]
    try:
        probe = OwnedProcessProbe(worker_pid)
    except AssertionError:
        if os.name == "nt":
            import ctypes
            assert ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER: PID no longer exists.
        else:
            raise
    else:
        with probe:
            assert probe.exited(), "Application exit left a live sampling process"
