"""GUI-thread start failures must release the editor and allow a real retry."""
from __future__ import annotations

import errno
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.mark.parametrize("failure", ["history_permission", "history_disk_full", "constructor", "thread_start", "preparation"])
def test_failed_start_keeps_main_window_responsive_and_retryable(tmp_path, monkeypatch, failure):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.models import new_step
    from app import workers
    from app.ui import main_window
    from app.core import diagnostics

    app = QApplication.instance() or QApplication(["worker-start-failure"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Start failure")
    scenario["steps"] = [new_step("file_list", {"source_directory": str(tmp_path)})]
    repository.save_scenario(scenario)
    sid = scenario["id"]
    monkeypatch.setattr(diagnostics, "diagnostic_log_path", lambda: tmp_path / "logs/diagnostics.log")
    messages = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _parent, title, text: messages.append((title, text)))
    unexpected_exceptions = []
    monkeypatch.setattr(sys, "excepthook", lambda *args: unexpected_exceptions.append(args))

    class SuccessfulRunner:
        def __init__(self, **kwargs):
            pass
        def run(self):
            return {"status": "success", "steps": [], "result_files": []}
        def close(self):
            pass

    monkeypatch.setattr(workers, "ScenarioRunner", SuccessfulRunner)
    window = main_window.MainWindow(repository, paths)
    window.show()
    window._select_scenario_by_id(sid)

    def process_until(predicate, timeout=3000):
        loop = QEventLoop()
        ticks = []
        timer = QTimer()
        timer.setInterval(10)
        def poll():
            ticks.append(True)
            if predicate() and len(ticks) >= 8:
                loop.quit()
        timer.timeout.connect(poll)
        timer.start()
        QTimer.singleShot(timeout, loop.quit)
        loop.exec()
        timer.stop()
        assert predicate(), "Qt execution did not reach the expected terminal state"
        assert len(ticks) >= 8

    try:
        with monkeypatch.context() as fault:
            if failure.startswith("history"):
                number = errno.ENOSPC if failure == "history_disk_full" else errno.EACCES
                def fail_save(*args, **kwargs):
                    raise OSError(number, "Injected run history write failure")
                fault.setattr(repository, "save_run", fail_save)
            elif failure == "constructor":
                def fail_constructor(*args, **kwargs):
                    raise RuntimeError("Injected worker constructor failure")
                fault.setattr(main_window, "ScenarioWorker", fail_constructor)
            elif failure == "thread_start":
                class UnstartableWorker(workers.ScenarioWorker):
                    def start(self, *args, **kwargs):
                        raise RuntimeError("Injected QThread.start failure")
                fault.setattr(main_window, "ScenarioWorker", UnstartableWorker)
            else:
                def fail_preparation(*args, **kwargs):
                    raise RuntimeError("Injected history preparation failure")
                fault.setattr(window, "_eta_history", fail_preparation)
            QTimer.singleShot(0, lambda: window._start_worker("run", "", 1))
            process_until(lambda: bool(window.execution_states.get(sid, {}).get("completed")))
            assert window.isVisible()
            assert not unexpected_exceptions
            assert sid not in window.workers
            assert window.execution_states[sid]["final_status"] == "error"
            card = window._scenario_cards[sid]
            assert card.start_button.isEnabled()
            assert not card.stop_button.isEnabled()
            assert card.status_label.text() == "Status: Fehler"
            assert not window.constructor_lock_watermark.isVisible()
            assert messages and "nicht gestartet" in messages[-1][1]
            assert "nicht gestartet" in window.terminal_tab.log.toPlainText()
            assert list(paths.logs_dir.rglob("*_error.log"))

        # Retry travels through QThread.start and MainWindow's queued slots.
        QTimer.singleShot(0, lambda: window._start_worker("run", "", 1))
        process_until(lambda: window.execution_states.get(sid, {}).get("final_status") == "success" and sid not in window.workers)
        assert window.isVisible()
        assert not unexpected_exceptions
        retry_id = window.execution_states[sid]["run_id"]
        retry_record = next(run for run in repository.list_runs(sid) if run["id"] == retry_id)
        assert retry_record["status"] == "success"
        assert window._scenario_cards[sid].start_button.isEnabled()
    finally:
        for worker in list(window.workers.values()):
            worker.cancel()
            worker.wait(3000)
        window.close()
        window.deleteLater()
        app.processEvents()
