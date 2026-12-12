"""Qt-specific regression tests for ordinary task/network failure handling."""
from __future__ import annotations

import os
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qt_application():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("failure_stage", ["init", "run", "close"])
def test_worker_reports_failure_without_exiting_gui(tmp_path, qt_application, monkeypatch, failure_stage):
    from app import workers

    class FakeRunner:
        def __init__(self, **kwargs):
            if failure_stage == "init":
                raise OSError("Quelle nicht erreichbar")
        def run(self):
            if failure_stage == "run":
                raise OSError("Quelle nicht erreichbar")
            return {"status": "success", "steps": [], "result_files": []}
        def close(self):
            if failure_stage == "close":
                raise OSError("Cache kann nicht geschlossen werden")

    class FakeRepository:
        def logs_dir(self, _scenario_id):
            return tmp_path / "scenarios" / "scenario1" / "logs"

    monkeypatch.setattr(workers, "ScenarioRunner", FakeRunner)
    worker = workers.ScenarioWorker(
        FakeRepository(), None, {"id": "scenario1", "name": "Test", "steps": []},
        mode="run", run_id="run_test",
    )
    completed = []
    worker.completed.connect(completed.append)
    worker.run()
    assert len(completed) == 1
    result = completed[0]
    assert result["status"] == "error"
    assert result["_worker_context"]["run_id"] == "run_test"
    assert (tmp_path / "scenarios" / "scenario1" / "logs").is_dir()
    report = result.get("error_log")
    assert report
    from pathlib import Path
    assert Path(report).is_file()


def test_failed_preflight_is_logged_and_run_is_not_approved(tmp_path, qt_application):
    from app.ui.terminal_tab import ScenarioTerminal
    terminal = ScenarioTerminal()
    terminal._scenario = {"name": "Netzwerk-Test", "steps": [{"id": "1"}]}
    terminal._preflight_logs_directory = tmp_path / "scenarios" / "scenario1" / "logs"
    terminal._on_detail("Netzpfad", "ERROR", "Pfad nicht erreichbar")
    summaries = []
    terminal.check_completed.connect(lambda _scenario, summary: summaries.append(summary))
    terminal._on_finished(1, 0, 0)
    assert summaries and not summaries[0].runnable
    logs = list(terminal._preflight_logs_directory.glob("Szenariopruefung_*_error.log"))
    assert len(logs) == 1
    assert "Pfad nicht erreichbar" in logs[0].read_text(encoding="utf-8")
    terminal.close()
    terminal.deleteLater()
