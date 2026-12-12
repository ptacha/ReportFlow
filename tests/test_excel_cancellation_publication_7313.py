"""Cancellation before XLSX publication preserves the previous report."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import threading

import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository
from app.tasks import excel_runtime


def _rows(openpyxl, path):
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        return list(workbook[workbook.sheetnames[0]].iter_rows(values_only=True))
    finally:
        workbook.close()


@pytest.mark.parametrize("stop_at", ["none", "after-save", "after-replace", "saved-reread"])
def test_real_excel_publication_boundary_preserves_or_records_report(tmp_path, monkeypatch, stop_at):
    openpyxl = import_openpyxl()
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    repository = ScenarioRepository(paths)
    source = tmp_path / "input.csv"
    source.write_text("ID;Value\nNEW-REPORT;123\n", encoding="utf-8")
    source_before = source.read_bytes()
    output = repository.results_dir("excel_cancel") / "result.xlsx"
    output.parent.mkdir(parents=True)
    previous = openpyxl.Workbook()
    previous.active.append(["OLD-REPORT"])
    previous.save(output)
    previous.close()
    previous_bytes = output.read_bytes()

    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update({"file": str(source), "delimiter": ";", "discovered_columns": ["ID", "Value"],
                         "selected_columns": ["ID", "Value"]})
    excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel_settings.update({"output_file_name": "result.xlsx", "overwrite": True, "include_run_info": False,
                           "sheets": [{"input": "source", "sheet_name": "Result",
                                       "selected_columns": ["ID", "Value"],
                                       "selected_columns_order": ["ID", "Value"], "rename_columns": {}}]})
    scenario = {"id": "excel_cancel", "name": "Excel cancellation", "options": {"parallel_workers": 1},
                "steps": [
                    {"id": "csv", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "source",
                     "schema": ["ID", "Value"], "settings": csv_settings},
                    {"id": "export", "name": "Excel", "type": "excel_export", "inputs": {"source": "source"},
                     "output": "exported", "schema": ["ID", "Value"], "settings": excel_settings},
                ]}
    cancelled = threading.Event()
    runner = ScenarioRunner(repository, paths, scenario, run_id="run_excel_cancel", cancel_check=cancelled.is_set)
    real_save = openpyxl.Workbook.save
    real_close = openpyxl.Workbook.close
    real_replace = excel_runtime.os.replace
    real_load = openpyxl.load_workbook
    saved_workbooks = []
    closed_workbooks = []
    temporary_paths = []

    def save_then_stop(workbook, destination):
        real_save(workbook, destination)
        saved_workbooks.append(id(workbook))
        temporary_paths.append(Path(destination))
        assert temporary_paths[-1].is_file()
        if stop_at == "after-save":
            cancelled.set()

    def observe_close(workbook):
        closed_workbooks.append(id(workbook))
        return real_close(workbook)

    def replace_then_stop(source, destination, *args, **kwargs):
        result = real_replace(source, destination, *args, **kwargs)
        if Path(destination) == output and stop_at == "after-replace":
            cancelled.set()
        return result

    def load_then_stop(filename, *args, **kwargs):
        workbook = real_load(filename, *args, **kwargs)
        if Path(filename) == output and stop_at == "saved-reread":
            cancelled.set()
        return workbook

    monkeypatch.setattr(openpyxl.Workbook, "save", save_then_stop)
    monkeypatch.setattr(openpyxl.Workbook, "close", observe_close)
    monkeypatch.setattr(excel_runtime.os, "replace", replace_then_stop)
    monkeypatch.setattr(openpyxl, "load_workbook", load_then_stop)
    try:
        result = runner.run()
        assert source.read_bytes() == source_before
        assert saved_workbooks and set(saved_workbooks).issubset(closed_workbooks)
        assert temporary_paths and all(not path.exists() for path in temporary_paths)
        assert not list(output.parent.glob(".*.tmp.xlsx"))
        history_path = repository.runs_dir("excel_cancel") / "run_excel_cancel.json"
        history = json.loads(history_path.read_text(encoding="utf-8"))
        if stop_at == "after-save":
            assert result["status"] == "cancelled"
            assert result["steps"][-1]["status"] == "cancelled"
            assert result["result_files"] == history["result_files"] == []
            assert "result_file" not in result["steps"][-1]
            assert output.read_bytes() == previous_bytes
            assert _rows(openpyxl, output) == [("OLD-REPORT",)]
        else:
            if stop_at == "none":
                assert result["status"] in {"success", "warning"}
            else:
                assert result["status"] == history["status"] == "cancelled"
                assert result["steps"][-1]["status"] == "cancelled"
            assert result["result_files"] == [str(output)]
            assert len(history["result_files"]) == 1
            assert result["steps"][-1]["result_file"] == str(output)
            assert history["steps"][-1]["result_file"] == history["result_files"][0]
            assert output.read_bytes() != previous_bytes
            assert _rows(openpyxl, output) == [("ID", "Value"), ("NEW-REPORT", "123")]
    finally:
        existing_threads = set(threading.enumerate())
        runner.close()
        for thread in set(threading.enumerate()) - existing_threads:
            if thread.name == "ReportFlow-Cancel-Cleanup":
                thread.join(timeout=5)
