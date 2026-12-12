"""Регрессии настроек, автоматической подготовки источника и контроля тестов."""
from __future__ import annotations

import ast
import copy
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.models import is_default_task_name
from app.texts_de import TYPE_LABELS
from app.core.source_preview import source_preview_snapshot, source_preview_checkpoint
from app.checkpoint_sources import checkpoint_file_references
from app.task_catalog import STEP_TEMPLATES
from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.runner import ScenarioRunner
from tools import run_release_tests as release
from tools.release_test_watchdog import timeout_seconds

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("kind", list(TYPE_LABELS))
@pytest.mark.parametrize("suffix", ["", " 1", " 12", " 1 2"])
def test_default_names_including_copies(kind, suffix):
    assert is_default_task_name(TYPE_LABELS[kind] + suffix, kind)


@pytest.mark.parametrize("kind", list(TYPE_LABELS))
def test_custom_names_are_not_replaced(kind):
    assert not is_default_task_name(TYPE_LABELS[kind] + " Projekt 2", kind)
    assert not is_default_task_name("Meine Daten 1", kind)
    assert not is_default_task_name(TYPE_LABELS[kind] + " (Kopie)", kind)


def task(kind, name, output, source="", **settings):
    return {"id": name, "name": name, "type": kind, "output": output,
            "inputs": {"source": source} if source else {},
            "settings": {**copy.deepcopy(STEP_TEMPLATES[kind]), **settings}}


def test_source_snapshot_is_a_copy_and_contains_only_real_dependencies(tmp_path):
    first = task("file_list", "list", "files", source_directory=str(tmp_path))
    sort = task("sort_rows", "sort", "sorted", "files", columns=[{"column": "Dateiname"}])
    unused = task("csv_load", "unused", "unused", file="must-not-open.csv")
    incomplete = task("csv_merge", "current", "merged", "sorted")
    scenario = {"id": "auto-source", "name": "Test", "steps": [first, unused, sort, incomplete]}
    snapshot, target = source_preview_snapshot(scenario, "sorted")
    assert target == "sort"
    assert [step["id"] for step in snapshot["steps"]] == ["list", "sort"]
    snapshot["steps"][0]["settings"]["source_directory"] = "changed"
    assert scenario["steps"][0]["settings"]["source_directory"] == str(tmp_path)


@pytest.mark.parametrize("reference", ["unknown", "double"])
def test_missing_and_ambiguous_sources_fail_without_guessing(reference):
    scenario = {"steps": [task("file_list", "a", "double"), task("file_list", "b", "double")]}
    with pytest.raises(ValueError):
        source_preview_snapshot(scenario, reference)


def test_actual_file_list_preview_publishes_readable_checkpoint_and_does_not_export(tmp_path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    repo = ScenarioRepository(paths)
    source = tmp_path / "incoming"
    source.mkdir()
    originals = {}
    for index in range(7):
        path = source / f"A{index:03d}.csv"
        path.write_text(f'"Header 1";"Header 2"\n"000{index}";"Wert {index}"\n', encoding="utf-8-sig")
        originals[path] = path.read_bytes()
    first = task("file_list", "list", "files", source_directory=str(source), include_extensions=[".csv"])
    pending_export = task("csv_row_export", "never-export", "done", "files", filename_column="Dateiname")
    scenario = {"id": "automatic-checkpoint", "name": "Test", "steps": [first, pending_export], "options": {}}
    snapshot, target = source_preview_snapshot(scenario, "files")
    runner = ScenarioRunner(repo, paths, snapshot)
    try:
        result = runner.preview(target)
    finally:
        runner.close()
    assert result["status"] == "success", result
    checkpoint = source_preview_checkpoint(result, "files", "files")
    references = checkpoint_file_references(checkpoint["checkpoint_database"], checkpoint["checkpoint_table"], {".csv"})
    assert {Path(ref["path"]) for ref in references} == set(originals)
    assert checkpoint["checkpoint_limited"]
    assert all(path.read_bytes() == content for path, content in originals.items())
    assert not list(repo.results_dir(scenario["id"]).glob("CSV-Export*"))
    assert not any("never-export" in line for line in result["log"])

    # Тот же список затем действительно подаётся CSV-объединению.
    merge = task("csv_merge", "merge", "merged", "files", automatic_columns=["Header 1", "Header 2"])
    chained = {**scenario, "steps": [first, merge]}
    runner = ScenarioRunner(repo, paths, chained)
    try:
        merged = runner.preview("merge")
    finally:
        runner.close()
    assert merged["status"] == "success", merged
    assert merged["preview_frame"]["Header 1"].tolist() == [f"000{i}" for i in range(7)]


def test_additional_output_checkpoint_is_never_replaced_by_main_table():
    result = {"status": "success", "pipeline_database": "tables.sqlite", "checkpoint_table": "main",
              "output_checkpoints": {"files": "main", "excluded": "other"}}
    assert source_preview_checkpoint(result, "excluded", "files")["checkpoint_table"] == "other"
    with pytest.raises(ValueError):
        source_preview_checkpoint(result, "missing", "files")


@pytest.mark.parametrize("result", [
    {"status": "cancelled"}, {"status": "error", "error": {"message": "missing source"}},
    {"status": "success"}, {"status": "success", "pipeline_database": "db"},
])
def test_incomplete_or_failed_preview_does_not_mark_structure_ready(result):
    with pytest.raises(ValueError):
        source_preview_checkpoint(result, "files", "files")


def method(path, cls_name, method_name, globals_=None):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls_name)
    node = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == method_name)
    node = copy.deepcopy(node)
    node.decorator_list = []
    namespace = dict(globals_ or {})
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(ROOT / path), "exec"), namespace)
    return namespace[method_name]


def test_real_clear_method_hides_old_cards_before_deferred_deletion():
    events = []
    class Widget:
        def hide(self):
            events.append("hide")
        def deleteLater(self):
            events.append("deleteLater")
    class Layout:
        def __init__(self):
            self.items = [object(), Widget(), Widget()]
        def count(self):
            return len(self.items)
        def takeAt(self, index):
            widget = self.items.pop(index)
            return SimpleNamespace(widget=lambda: widget)
    target = SimpleNamespace(layout=Layout(), _cards={"a": 1}, _unused_result_step_ids={"a"},
                             _selected_step_id="a", _dependency_rail=SimpleNamespace(clear_graph=lambda: events.append("clear_graph")))
    clear = method("app/ui/step_chain.py", "StepChainWidget", "clear")
    clear(target)
    assert events == ["hide", "deleteLater", "hide", "deleteLater", "clear_graph"]
    assert target.layout.count() == 1
    assert not target._cards


@pytest.mark.parametrize("width", [501, 735, 1000])
def test_actual_caption_method_maps_sibling_positions_via_global_coordinates(width):
    class Point:
        def __init__(self, x, y):
            self._x, self._y = x, y
        def x(self):
            return self._x
    geometries = []
    slider = SimpleNamespace(minimum=lambda: 1, _tick_x=lambda level: round((level - 0.5) * width / 5),
                             mapToGlobal=lambda point: Point(point.x() + 350, 800))
    labels = [SimpleNamespace(setGeometry=lambda *args: geometries.append(args)) for _ in range(5)]
    host = SimpleNamespace(_slider=slider, _labels=labels, width=lambda: width, height=lambda: 24,
                           mapFromGlobal=lambda point: Point(point.x() - 350, 0))
    place = method("app/ui/dialogs.py", "PdfDepthLabels", "_place_captions",
                   {"QPoint": Point, "PDF_DEPTHS": tuple(range(5)), "_qt_object_is_valid": lambda _: True})
    place(host)
    for level, geometry in enumerate(geometries, 1):
        assert abs(geometry[0] + geometry[2] / 2 - slider._tick_x(level)) <= 0.5


@pytest.mark.parametrize("value", ["", "nan", "inf", "0", "-1", "bad"])
def test_bad_timeout_settings_cannot_disable_safety(monkeypatch, value):
    monkeypatch.setenv("RF_TEST_LIMIT", value)
    assert timeout_seconds("RF_TEST_LIMIT", 60) == 60


def test_gui_watchdog_reports_exact_node_stack_and_exit_code():
    code = """import time
from tools.release_test_watchdog import TestWatchdog
watchdog = TestWatchdog(0.25)
watchdog.pytest_runtest_logstart('test_demo.py::test_stuck', None)
time.sleep(10)
"""
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=5)
    assert completed.returncode == 124
    assert "TIMEOUT: test_demo.py::test_stuck" in completed.stderr
    assert 'File "' in completed.stderr


def test_finished_test_cancels_its_watchdog():
    code = """import time
from tools.release_test_watchdog import TestWatchdog
watchdog = TestWatchdog(0.15)
watchdog.pytest_runtest_logstart('test_ok', None)
watchdog.pytest_runtest_logfinish('test_ok', None)
time.sleep(0.3)
"""
    completed = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=5)
    assert completed.returncode == 0, completed.stderr
    assert "TIMEOUT:" not in completed.stderr


def test_parent_watchdog_terminates_silent_child_but_can_run_next_test(tmp_path, monkeypatch):
    child = tmp_path / "silent.py"
    child.write_text("import time; time.sleep(20)\n", encoding="utf-8")
    monkeypatch.setattr(release, "SELF", child)
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "DIAGNOSTICS_DIR", tmp_path / "logs")
    monkeypatch.setattr(release, "PROCESS_LOGS", {})
    monkeypatch.setattr(release, "PROCESS_CODES", {})
    monkeypatch.setenv("REPORTFLOW_TEST_PROCESS_TIMEOUT", "0.25")
    assert release._run_child([], label="silent") == 1
    assert release.PROCESS_CODES["silent"] == 124
    assert "TIMEOUT: silent" in release.PROCESS_LOGS["silent"].read_text(encoding="utf-8")
    child.write_text("print('next test completed')\n", encoding="utf-8")
    monkeypatch.setenv("REPORTFLOW_TEST_PROCESS_TIMEOUT", "10")
    assert release._run_child([], label="next") == 0


def test_old_csv_export_standard_name_is_recognized():
    assert is_default_task_name("Export von Zeilen nach CSV 2", "csv_row_export")
    assert not is_default_task_name("Export von Zeilen nach CSV intern", "csv_row_export")


def controller_logic(worker_fails=False):
    """Исполнить реальные методы контроллера с явным тестовым адаптером сигналов."""
    class Event:
        def __init__(self):
            self.callbacks = []
        def connect(self, callback, *args):
            self.callbacks.append(callback)
        def emit(self, *args):
            for callback in tuple(self.callbacks):
                callback(*args)
    class Signal:
        def __init__(self, *args):
            self.name = ""
        def __set_name__(self, owner, name):
            self.name = name
        def __get__(self, obj, owner=None):
            if obj is None:
                return self
            return obj.__dict__.setdefault("_signal_" + self.name, Event())
    class Object:
        def __init__(self, parent=None):
            self.parent = parent
    workers = []
    class Worker:
        def __init__(self, *args, **kwargs):
            if worker_fails:
                raise RuntimeError("no worker available")
            self.completed, self.finished = Event(), Event()
            self.cancelled, self.deleted, self.started = False, False, False
            self.kwargs = kwargs
            workers.append(self)
        def start(self):
            self.started = True
        def cancel(self):
            self.cancelled = True
        def deleteLater(self):
            self.deleted = True
    tree = ast.parse((ROOT / "app/ui/source_preview.py").read_text(encoding="utf-8"))
    node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SourcePreviewController")
    namespace = {"QObject": Object, "Signal": Signal, "Slot": lambda *args: lambda function: function,
                 "Qt": SimpleNamespace(ConnectionType=SimpleNamespace(QueuedConnection=1)),
                 "ScenarioWorker": Worker, "DEFAULT_PREVIEW_ROWS": 100,
                 "source_preview_snapshot": source_preview_snapshot}
    module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "source_preview_controller_under_test", "exec"), namespace)
    controller = namespace["SourcePreviewController"](None, None)
    messages, idle = [], []
    controller.completed.connect(lambda *args: messages.append(args))
    controller.idle.connect(lambda: idle.append(True))
    return controller, workers, messages, idle


def test_controller_cancels_old_request_and_ignores_its_late_result():
    controller, workers, messages, idle = controller_logic()
    scenario = {"steps": [task("file_list", "first", "a"), task("file_list", "second", "b")]}
    controller.request("one", "a", scenario)
    first = workers[0]
    controller.request("two", "b", scenario)
    assert first.cancelled and len(workers) == 1
    first.completed.emit({"status": "success", "marker": "outdated"})
    assert not messages
    first.finished.emit()
    assert first.deleted and len(workers) == 2
    second = workers[1]
    second.completed.emit({"status": "success", "marker": "current"})
    second.finished.emit()
    assert messages == [("two", "b", {"status": "success", "marker": "current"})]
    assert idle == [True]
    assert not controller.is_running()


def test_controller_cancel_drops_queued_source_and_waits_for_running_worker():
    controller, workers, messages, idle = controller_logic()
    scenario = {"steps": [task("file_list", "source", "a")]}
    controller.request("one", "a", scenario)
    controller.request("two", "a", scenario)
    controller.cancel()
    assert controller.is_running()
    workers[0].completed.emit({"status": "error"})
    workers[0].finished.emit()
    assert not messages and len(workers) == 1
    assert idle == [True]
    assert not controller.is_running()


def test_controller_reports_worker_finishing_without_result():
    controller, workers, messages, idle = controller_logic()
    controller.request("one", "a", {"steps": [task("file_list", "source", "a")]})
    workers[0].finished.emit()
    assert messages[0][2]["status"] == "error"
    assert "ohne Ergebnis" in messages[0][2]["error"]["message"]
    assert not controller.is_running()


def test_controller_reports_start_failure_without_leaving_it_busy():
    controller, workers, messages, idle = controller_logic(worker_fails=True)
    controller.request("one", "a", {"steps": [task("file_list", "source", "a")]})
    assert not controller.is_running()
    assert messages[0][2]["error"]["message"] == "no worker available"
    assert idle == [True]


def test_controller_rejects_unresolvable_source_before_worker_creation():
    controller, workers, messages, idle = controller_logic()
    controller.request("one", "missing", {"steps": [task("file_list", "source", "a")]})
    assert not workers
    assert messages[0][2]["status"] == "error"
    assert not controller.is_running()
