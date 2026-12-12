"""Real failing pipelines retain task context and the original exception details."""
from __future__ import annotations

import copy

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def _task(kind, output, previous="", **settings):
    configured = copy.deepcopy(STEP_TEMPLATES[kind])
    configured.update(settings)
    return {"id": output, "name": output, "type": kind, "output": output,
            "inputs": {"source": previous} if previous else {}, "settings": configured}


def _runner(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("ID;N\nA;not-a-number\n", encoding="utf-8")
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Fehlerbericht")
    scenario["steps"] = [
        _task("csv_load", "raw", file=str(source), csv_format_mode="manual",
              encoding="utf-8", delimiter=";", header_mode="first_row",
              discovered_columns=["ID", "N"]),
        _task("convert_data_type", "typed", "raw",
              rules=[{"column": "N", "operations": ["to_integer"]}]),
        _task("excel_export", "exported", "typed", output_file_name=str(tmp_path / "result.xlsx"),
              overwrite=True, include_run_info=False, sheets=[{
                  "input": "source", "sheet_name": "Results",
                  "selected_columns": ["ID", "N"], "rename_columns": {}}]),
    ]
    scenario["steps"][1]["name"] = "Zahl prüfen"
    return ScenarioRunner(repository, paths, scenario, run_id="context_test"), source


def test_failed_task_has_consistent_context_and_keeps_original_traceback(tmp_path):
    runner, source = _runner(tmp_path)
    before = source.read_bytes()
    try:
        run = runner.run()
        assert run["status"] == "error"
        message = run["error"]["message"]
        assert message.startswith('Aufgabe 2 "Zahl prüfen": '), message
        assert "not-a-number" in message
        assert run["steps"][1]["message"] == run["stop_reason"] == message
        assert [step["status"] for step in run["steps"]] == ["success", "error", "skipped"]
        assert "ValueError:" in run["error"]["traceback"]
        assert "type_conversion_runtime.py" in run["error"]["traceback"]
        assert any("[ERROR]" in line and message in line for line in run["log"])
        assert source.read_bytes() == before
        assert not (tmp_path / "result.xlsx").exists()
    finally:
        runner.close()


def test_output_preparation_failure_has_no_fictitious_task_number(tmp_path, monkeypatch):
    runner, source = _runner(tmp_path)
    def unavailable_output():
        raise PermissionError("Ausgabeordner ist schreibgeschützt")
    monkeypatch.setattr(runner, "_plan_and_reserve_outputs", unavailable_output)
    try:
        run = runner.run()
        assert run["status"] == "error"
        message = run["error"]["message"]
        assert message == "Szenariovorbereitung: Ausgabeordner ist schreibgeschützt"
        assert "Aufgabe 0" not in message
        assert all(step["status"] == "skipped" for step in run["steps"])
        assert not (tmp_path / "result.xlsx").exists()
    finally:
        runner.close()
