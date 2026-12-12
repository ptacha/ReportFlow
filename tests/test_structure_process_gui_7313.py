"""All import adapters share real process isolation without changing CSV callers."""
from __future__ import annotations

import copy
import os
from pathlib import Path
import sys
import time
from types import ModuleType

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.core.structure_discovery import discover_structure
from app.core.csv_structure_process import csv_structure_worker, structure_worker
from app.ui.csv_structure_process import CsvStructureController, StructureController, _progress_key


def worker_hang(connection, snapshot):
    connection.send(("progress", {"phase": "read_xml", "path": "blocked.xml", "xml_nodes": 1,
                                   "pid": os.getpid()}))
    time.sleep(30)
    connection.send(("result", {"status": "ok", "marker": "must not arrive"}))


def worker_result(connection, snapshot):
    connection.send(("result", {"status": "ok", "marker": snapshot["marker"], "pid": os.getpid()}))
    connection.close()


def worker_sheet_progress(connection, snapshot):
    for index in range(6):
        connection.send(("progress", {"phase": "read_excel", "path": "book.xlsx", "sheets": index + 1}))
        time.sleep(0.3)
    connection.send(("result", {"status": "ok", "sheets": 6}))
    connection.close()


def worker_progress_past_deadline(connection, snapshot):
    for index in range(40):
        connection.send(("progress", {"phase": "xml_document", "path": "archive.zip", "files": index + 1}))
        time.sleep(0.2)
    connection.send(("result", {"status": "ok"}))
    connection.close()


def worker_xml_stalls_after_first_document(connection, snapshot):
    from unittest.mock import patch

    from app.core import xml_structure_discovery

    read_xml = xml_structure_discovery.read_xml_source

    def stall_second(source, **kwargs):
        if source.name == "02-stalled.xml":
            connection.send(("progress", {"phase": "read_xml_stalled", "path": source.path, "pid": os.getpid()}))
            time.sleep(30)
        return read_xml(source, **kwargs)

    with patch.object(xml_structure_discovery, "read_xml_source", stall_second):
        structure_worker(connection, snapshot)


def worker_slow_zip_listing(connection, snapshot):
    from unittest.mock import patch

    from app.tasks import file_runtime

    original = file_runtime.iter_zip_member_references

    def advancing_members(*args, **kwargs):
        for member in original(*args, **kwargs):
            time.sleep(0.1)
            yield member

    with patch.object(file_runtime, "iter_zip_member_references", advancing_members):
        structure_worker(connection, snapshot)


def worker_invalid_status(connection, snapshot):
    connection.send(("result", {"status": "unexpected"}))
    connection.close()


def spin(predicate, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    QApplication.processEvents()
    return bool(predicate())


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["generic-structure-process-tests"])


@pytest.fixture
def controllers(application):
    created = []
    def make(**kwargs):
        kwargs.setdefault("poll_seconds", 0.01)
        value = StructureController(**kwargs)
        created.append(value)
        return value
    yield make
    for controller in created:
        controller.shutdown()
    assert spin(lambda: all(not value._jobs for value in created), 6), "Owned readers were not reaped"


@pytest.mark.parametrize("step_type,module_name,function_name", [
    ("csv_load", "app.core.csv_structure_discovery", "discover_csv_structure"),
    ("csv_merge", "app.core.csv_structure_discovery", "discover_csv_structure"),
    ("excel_load", "app.core.tabular_structure_discovery", "discover_excel_structure"),
    ("mdb_load", "app.core.tabular_structure_discovery", "discover_mdb_structure"),
    ("xml_read", "app.core.xml_structure_discovery", "discover_xml_structure"),
])
def test_dispatch_selects_only_requested_reader_and_preserves_plain_snapshot(monkeypatch, step_type, module_name, function_name):
    calls = []
    adapter = ModuleType(module_name)
    def discover(snapshot, progress):
        calls.append(copy.deepcopy(snapshot))
        progress({"phase": "read", "path": "source", "files": 1})
        return {"status": "ok", "columns": ["ID"], "adapter": function_name}
    setattr(adapter, function_name, discover)
    monkeypatch.setitem(sys.modules, module_name, adapter)
    request = {"step_type": step_type, "settings": {"file": "untouched"}, "selected_output": None}
    before = copy.deepcopy(request)
    progress = []
    result = discover_structure(request, progress.append)
    assert calls == [before] and request == before
    assert result == {"status": "ok", "columns": ["ID"], "adapter": function_name}
    assert progress == [{"phase": "read", "path": "source", "files": 1}]


def test_dispatch_rejects_non_import_task_before_reading_any_source():
    with pytest.raises(ValueError, match="filter_rows"):
        discover_structure({"step_type": "filter_rows", "settings": {"file": "never opened"}})


@pytest.mark.parametrize("field", ["sheets", "sheet_index", "tables", "table_index", "columns", "column_count", "xml_nodes", "bytes_read", "work_units"])
def test_only_real_format_counters_extend_progress_fingerprint(field):
    event = {"phase": "reading", "path": "source", field: 1}
    assert _progress_key(event) != _progress_key({**event, field: 2})
    assert _progress_key(event) == _progress_key({**event, "elapsed_seconds": 20, "message": "heartbeat", "heartbeat": 42})


def test_shared_controller_defaults_to_15seconds_and_keeps_legacy_default_target(application, controllers):
    generic = controllers()
    legacy = CsvStructureController()
    try:
        assert isinstance(generic, CsvStructureController)
        assert generic.worker_target is structure_worker and generic.timeout_seconds == 15
        assert legacy.worker_target is csv_structure_worker and legacy.timeout_seconds == 15
        assert generic.source_label != "CSV" and legacy.source_label == "CSV"
    finally:
        legacy.shutdown()


def test_real_default_dispatcher_reads_csv_with_literal_values(controllers, tmp_path):
    source = tmp_path / "literal.csv"
    source.write_text('ID;Text\n00123;"A;B"\n', encoding="utf-8-sig")
    controller = controllers()
    results = []
    controller.completed.connect(lambda token, packet: results.append((token, packet)))
    controller.request("real", {"step_type": "csv_load", "settings": {
        "file": str(source), "csv_format_mode": "manual", "encoding": "utf-8-sig", "delimiter": ";",
        "quote_character": '"', "header_mode": "first_row", "column_structure_mode": "flexible",
    }})
    assert spin(lambda: results and not controller._jobs)
    assert len(results) == 1 and results[0][0] == "real"
    result = results[0][1]
    assert result["status"] == "ok", result
    assert result["columns"] == ["ID", "Text"]
    assert result["preview"]["rows"] == [["00123", "A;B"]]
    assert (result["files"], result["records"]) == (1, 2)


def test_generic_dispatch_error_never_mislabels_reader_as_csv(controllers):
    controller = controllers(source_label="MDB")
    completed = []
    controller.completed.connect(lambda token, packet: completed.append(packet))
    controller.request("invalid", {"step_type": "filter_rows"})
    assert spin(lambda: completed and not controller._jobs)
    assert len(completed) == 1 and completed[0]["status"] == "error"
    assert "filter_rows" in completed[0]["message"] and "CSV" not in completed[0]["message"]


def test_non_plain_snapshot_failure_has_mdb_context_and_starts_no_child(controllers, tmp_path):
    controller = controllers(source_label="MDB")
    completed = []
    controller.completed.connect(lambda token, packet: completed.append(packet))
    controller.request("bad", {"step_type": "mdb_load", "settings": {"file": tmp_path / "not plain"}})
    assert len(completed) == 1 and completed[0]["status"] == "error"
    assert "MDB" in completed[0]["message"] and "CSV" not in completed[0]["message"]
    assert not controller._jobs and not controller.is_running()


def test_invalid_child_status_reports_mdb_context_and_cleans_up(controllers):
    controller = controllers(source_label="MDB", worker_target=worker_invalid_status)
    completed = []
    controller.completed.connect(lambda token, packet: completed.append(packet))
    controller.request("bad", {})
    assert spin(lambda: completed and not controller._jobs)
    assert len(completed) == 1 and completed[0]["status"] == "error"
    assert "MDB" in completed[0]["message"] and "CSV" not in completed[0]["message"]


def test_cancel_is_immediate_and_reaps_actual_xml_reader(controllers):
    controller = controllers(source_label="XML", worker_target=worker_hang)
    progress, completed = [], []
    controller.progress.connect(lambda token, packet: progress.append(packet))
    controller.completed.connect(lambda token, packet: completed.append(packet))
    controller.request("xml", {})
    job = next(iter(controller._jobs.values()))
    assert spin(lambda: progress)
    assert progress[0]["pid"] != os.getpid()
    began = time.monotonic()
    controller.cancel()
    assert time.monotonic() - began < 0.5
    assert [packet["status"] for packet in completed] == ["cancelled"]
    assert "XML" in completed[0]["message"] and "CSV" not in completed[0]["message"]
    assert spin(lambda: not controller._jobs, 6)
    assert job.process is None and job.process_exitcode is not None


def test_stale_queued_success_cannot_replace_new_excel_generation(controllers):
    controller = controllers(source_label="Excel", worker_target=worker_result)
    completed = []
    controller.completed.connect(lambda token, packet: completed.append((token, packet)))
    controller.request("old", {"marker": "old"})
    job = next(iter(controller._jobs.values()))
    deadline = time.monotonic() + 10
    while not job.isFinished() and time.monotonic() < deadline:
        time.sleep(0.005)  # Queue Qt deliveries deliberately until replacement.
    assert job.isFinished()
    controller.request("new", {"marker": "new"})
    assert spin(lambda: any(token == "new" for token, _ in completed) and not controller._jobs)
    assert [(token, packet["status"]) for token, packet in completed] == [("old", "cancelled"), ("new", "ok")]
    assert completed[-1][1]["marker"] == "new" and completed[-1][1]["pid"] != os.getpid()


def test_generic_timeout_keeps_qt_alive_and_reports_xml_context(controllers):
    controller = controllers(source_label="XML", worker_target=worker_hang, timeout_seconds=1.5)
    completed, ticks = [], []
    controller.completed.connect(lambda token, packet: completed.append(packet))
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()
    try:
        controller.request("timeout", {})
        assert spin(lambda: completed and not controller._jobs, 8)
        assert len(completed) == 1 and completed[0]["status"] == "timeout"
        assert completed[0]["elapsed_seconds"] >= 1.5
        assert "XML" in completed[0]["message"] and "CSV" not in completed[0]["message"]
        assert len(ticks) > 3
    finally:
        timer.stop()


def test_xml_progress_cannot_extend_explicit_overall_timeout(controllers):
    controller = controllers(source_label="XML", worker_target=worker_progress_past_deadline, timeout_seconds=15)
    completed, progress = [], []
    controller.completed.connect(lambda _token, packet: completed.append(packet))
    controller.progress.connect(lambda _token, packet: progress.append(packet))
    controller.request("overall-timeout", {}, overall_timeout_seconds=5)
    assert spin(lambda: completed and not controller._jobs, 15)
    assert any(packet.get("files", 0) >= 3 for packet in progress), progress
    assert len(completed) == 1 and completed[0]["status"] == "timeout", completed
    assert completed[0]["elapsed_seconds"] >= 5


def test_xml_timeout_preserves_schema_from_first_real_document_and_reaps_reader(controllers, tmp_path):
    from app.xml_structure import XmlStructure

    (tmp_path / "01-first.xml").write_text("<Root><FirstId>00123</FirstId></Root>", encoding="utf-8")
    (tmp_path / "02-stalled.xml").write_text("<Root><SecondId>456</SecondId></Root>", encoding="utf-8")
    controller = controllers(source_label="XML", worker_target=worker_xml_stalls_after_first_document)
    completed = []
    controller.completed.connect(lambda token, packet: completed.append((token, packet)))

    # Allow for Windows process startup while keeping the deadline well below the blocked read.
    timeout = 6
    began = time.monotonic()
    controller.request("xml-partial", {
        "step_type": "xml_read",
        "settings": {"source_directory": str(tmp_path), "prefix_to_remove": "Root"},
    }, overall_timeout_seconds=timeout)
    job = next(iter(controller._jobs.values()))

    assert spin(lambda: completed and not controller._jobs, timeout + 5), completed
    assert time.monotonic() - began < timeout + 5
    assert len(completed) == 1
    token, result = completed[0]
    assert token == "xml-partial" and result["status"] == "partial", result
    assert result["accepted_files"] == 1
    contract = result["xml_structure_contract"]
    assert contract["keys"] == [[["Root", 0], ["FirstId", 0]]]
    assert XmlStructure.from_contract(contract).layout(mode="separate", prefix="Root")[0] == ["FirstId"]
    assert not (result.get("preview") or {}).get("rows")
    assert result["progress"]["phase"] == "read_xml_stalled"
    assert result["progress"]["pid"] == job.process_pid != os.getpid()
    assert result["elapsed_seconds"] >= timeout
    assert job.process is None and job.process_exitcode is not None
    assert not controller.is_running()


def test_real_sheet_progress_resets_generic_inactivity_timeout(controllers):
    controller = controllers(source_label="Excel", worker_target=worker_sheet_progress, timeout_seconds=1.2)
    completed = []
    controller.completed.connect(lambda token, packet: completed.append(packet))
    controller.request("sheets", {})
    assert spin(lambda: completed and not controller._jobs, 8)
    assert completed == [{"status": "ok", "sheets": 6}]


def test_xml_structure_keeps_running_while_one_zip_listing_advances(controllers, tmp_path):
    from zipfile import ZipFile

    from app.models import new_step
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.task_catalog import STEP_TEMPLATES

    source = tmp_path / "archives"
    source.mkdir()
    archive_path = source / "mixed.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("nested/data.xml", "<Root><Id>00123</Id></Root>")
        for index in range(63):
            archive.writestr(f"nested/{index}.pdf", b"unrelated member")
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    scenario = ScenarioRepository(paths).create_scenario("ZIP structure progress")
    listing = new_step("zip_content", {**STEP_TEMPLATES["zip_content"], "source_directory": str(source)})
    scenario["steps"] = [listing]
    reference = listing["output"]
    snapshot = {
        "step_type": "xml_read", "settings": {"prefix_to_remove": "Root"},
        "selected_output": {"value": reference}, "base_directory": str(tmp_path),
        "upstream": {"scenario": scenario, "reference": reference, "paths": {
            "app_dir": str(paths.app_dir), "data_dir": str(paths.data_dir),
            "scenarios_dir": str(paths.scenarios_dir), "logs_dir": str(paths.logs_dir), "portable_mode": True,
        }},
    }
    # One listing takes more than the inactivity window, with steady member advances.
    controller = controllers(source_label="XML", worker_target=worker_slow_zip_listing, timeout_seconds=5)
    completed = []
    controller.completed.connect(lambda _token, packet: completed.append(packet))
    controller.request("slow-zip", snapshot)
    assert spin(lambda: completed and not controller._jobs, 25)
    assert len(completed) == 1 and completed[0]["status"] == "ok", completed
    result = completed[0]
    assert result["preview"] == {"columns": ["Id"], "rows": [["00123"]]}
    assert result["files"] == result["accepted_files"] == 1
    assert result["selected_output_checkpoint"]["checkpoint_limited"] is False
