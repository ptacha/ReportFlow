"""Scenario cards and saved history must not stay in 'running' after Ende."""
from __future__ import annotations

import os

import pytest

from app.core.run_finalization import final_run_status, reconcile_final_run
from app.json_store import JsonStore
from app.paths import AppPaths
from app.storage import ScenarioRepository


@pytest.mark.parametrize("input_status, expected", [
    ("success", "success"), ("warning", "warning"),
    ("error", "error"), ("cancelled", "cancelled"),
    ("running", "error"), ("", "error"), (None, "error"),
])
def test_worker_completion_never_returns_running(input_status, expected):
    assert final_run_status(input_status) == expected


@pytest.mark.parametrize("status", ["success", "warning", "error", "cancelled"])
def test_recover_a_saved_running_record_after_worker_completion(tmp_path, status):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    sid = "scenario_final_status"
    run_id = "run_20261018_204500_123456"
    old = {
        "id": run_id, "scenario_id": sid, "scenario_name": "Test",
        "started_at": "2026-10-18T20:45:00+02:00", "finished_at": None,
        "status": "running", "steps": [{"step_id": "file", "status": "success", "rows": 5}],
        "result_files": [str(tmp_path / "one.xlsx")],
        "execution_log": str(tmp_path / "logs" / "run.log"),
    }
    repo.save_run(sid, old)
    # A crash after the first store write gives the GUI a short result.
    result = {"id": run_id, "status": status, "error": {"message": "Netzwerkfehler"}}
    final = reconcile_final_run(result, JsonStore.read(repo.runs_dir(sid) / (run_id + ".json")),
                                finished_at="2026-10-18T20:45:04+02:00")
    repo.save_run(sid, final)
    stored = repo.latest_run(sid)
    assert stored["status"] == status
    assert stored["finished_at"] == "2026-10-18T20:45:04+02:00"
    assert stored["steps"] == old["steps"]
    assert stored["result_files"] == old["result_files"]
    assert stored["execution_log"] == old["execution_log"]


def test_finished_result_does_not_preserve_running_or_unwanted_qt_metadata():
    stored = reconcile_final_run(
        {"id": "run_1", "status": "running", "_worker_context": {"mode": "run"},
         "preview_frame": object(), "_force_save_run": True},
        {"id": "run_1", "status": "running", "finished_at": None},
        finished_at="2026-10-18T20:45:04+02:00",
    )
    assert stored["status"] == "error"
    assert stored["finished_at"]
    assert "_worker_context" not in stored
    assert "preview_frame" not in stored
    assert "_force_save_run" not in stored


@pytest.mark.parametrize("status, label", [
    ("success", "Erfolgreich"),
    ("warning", "Warnung"),
    ("error", "Fehler"),
    ("cancelled", "Gestoppt"),
])
def test_gui_card_and_history_reflect_final_run_status(tmp_path, status, label):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["reportflow-status-test"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Status-Test")
    sid = scenario["id"]
    run_id = "run_20261018_204500_123456"
    started_at = "2026-10-18T20:45:00+02:00"
    repo.save_run(sid, {
        "id": run_id, "scenario_id": sid, "started_at": started_at,
        "finished_at": None, "status": "running", "steps": [],
    })
    window = MainWindow(repo, paths)
    try:
        window.execution_states[sid] = {
            "run_id": run_id, "mode": "run", "completed": False,
            "scenario_name": scenario["name"], "snapshot": scenario,
            "started_at": started_at, "log": [],
        }
        window._worker_completed(sid, {
            "id": run_id, "status": status, "error": {"message": "Testfehler"},
            "_worker_context": {"scenario_id": sid, "mode": "run"},
        })
        app.processEvents()
        record = repo.latest_run(sid)
        assert record["status"] == status
        assert record["finished_at"]
        assert window._scenario_cards[sid].status_label.text() == "Status: " + label
        assert "Wird ausgeführt" not in window._scenario_cards[sid].status_label.text()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_saved_running_status_with_no_worker_is_not_displayed_as_running(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["reportflow-status-test"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Stale")
    repo.save_run(scenario["id"], {
        "id": "run_stale", "scenario_id": scenario["id"],
        "started_at": "2026-10-18T20:45:00+02:00", "status": "running",
    })
    window = MainWindow(repo, paths)
    try:
        assert window._scenario_status(scenario["id"], repo.latest_run(scenario["id"])) == "Fehler"
        assert window._scenario_cards[scenario["id"]].status_label.text() == "Status: Fehler"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_gui_worker_finished_without_completion_is_recovered(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    class FinishedWorker(QObject):
        def isFinished(self):
            return True

    app = QApplication.instance() or QApplication(["reportflow-worker-finish-test"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Worker ohne Ergebnis")
    sid = scenario["id"]
    run_id = "run_20261018_204500_123456"
    started_at = "2026-10-18T20:45:00+02:00"
    repo.save_run(sid, {"id": run_id, "scenario_id": sid, "started_at": started_at,
                        "status": "running", "finished_at": None})
    window = MainWindow(repo, paths)
    try:
        worker = FinishedWorker()
        window.workers[sid] = worker
        window.execution_states[sid] = {
            "run_id": run_id, "mode": "run", "completed": False,
            "scenario_name": scenario["name"], "snapshot": scenario,
            "started_at": started_at, "log": [],
        }
        window._worker_finished(sid)
        for _ in range(5):
            app.processEvents()
        assert window.execution_states[sid]["completed"]
        assert window.execution_states[sid]["final_status"] == "error"
        assert repo.latest_run(sid)["status"] == "error"
        assert window._scenario_cards[sid].status_label.text() == "Status: Fehler"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("already_selected", [False, True])
def test_worker_finish_selects_and_reads_checkpoint_once(tmp_path, monkeypatch, already_selected):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.models import new_step
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["reportflow-worker-finish-preview"])
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data" / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Abgeschlossene Extraktion")
    step = new_step("extract_text_parts")
    scenario["steps"] = [new_step("file_list"), step]
    repo.save_scenario(scenario)
    scenario_id = scenario["id"]
    repo.save_run(scenario_id, {
        "id": "run_20261129_204500_000001", "scenario_id": scenario_id,
        "started_at": "2026-11-29T20:45:00+01:00", "status": "success",
        "steps": [{"step_id": step["id"], "checkpoint_table": "extracted", "rows": 40}],
    })
    window = MainWindow(repo, paths)
    try:
        if already_selected:
            window._select_step_id(step["id"])
        reads = []

        def read_checkpoint(_run, record, _limit):
            if record and record.get("checkpoint_table"):
                reads.append(record["checkpoint_table"])
            return None

        monkeypatch.setattr(window, "_disk_checkpoint_preview", read_checkpoint)
        window.execution_states[scenario_id] = {
            "mode": "run", "completed": True, "pending_preview_step_id": step["id"],
        }
        window._worker_finished(scenario_id)

        assert window.step_chain.selected_step_id() == step["id"]
        assert reads == ["extracted"]
        assert not window.execution_states[scenario_id]["pending_preview_step_id"]
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
