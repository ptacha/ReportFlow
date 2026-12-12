"""Offscreen settings-panel behavior and sampling generations, without native UI control."""
from __future__ import annotations

import copy
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from app.excel_compat import preload_openpyxl
from app.task_catalog import STEP_TEMPLATES
from app.ui import dialogs
from app.ui.csv_structure_panel import CsvStructurePanel
from app.ui.theme import ERROR_TEXT


class FakeController(QObject):
    progress = Signal(str, object)
    completed = Signal(str, object)
    idle = Signal()

    def __init__(self, parent=None, **_kwargs):
        super().__init__(parent)
        self.requests = []
        self.active = None
        self.cancel_calls = 0
        self.shutdown_calls = 0

    def request(self, token, snapshot):
        self.cancel()
        self.active = token
        self.requests.append((token, copy.deepcopy(snapshot)))

    def is_running(self):
        return self.active is not None

    def cancel(self):
        self.cancel_calls += 1
        token, self.active = self.active, None
        if token:
            self.completed.emit(token, {"status": "cancelled"})

    def shutdown(self):
        self.shutdown_calls += 1
        self.cancel()

    def finish(self, token, result):
        if token == self.active:
            self.active = None
        # Deliberately allow old generations through. Settings must perform
        # its own final generation check even if a delivery was already queued.
        self.completed.emit(token, copy.deepcopy(result))


@pytest.fixture(scope="module")
def application():
    preload_openpyxl()
    app = QApplication.instance() or QApplication(["csv-async-settings-tests"])
    yield app
    app.processEvents()


def spin_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
    QApplication.processEvents()
    return bool(predicate())


@pytest.fixture
def panel(application):
    host = QWidget()
    host.resize(900, 650)
    card = CsvStructurePanel(host)
    host.show()
    application.processEvents()
    yield card, host
    card.shutdown()
    host.close()
    host.deleteLater()
    application.processEvents()


@pytest.fixture
def page_factory(application, monkeypatch, tmp_path):
    monkeypatch.setattr(dialogs, "CsvStructureController", FakeController)
    pages = []

    def create(**overrides):
        settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
        settings.update(source_directory=str(tmp_path), recursive=True, csv_format_mode="manual",
                        encoding="utf-8-sig", delimiter=";", quote_character='"', header_mode="each_file",
                        column_structure_mode="flexible", custom_columns=["ID", "Text"],
                        discovered_columns=["ID", "Text"], selected_columns=["ID", "Text"])
        settings.update(overrides)
        page = dialogs.SettingsPage("csv_merge", settings)
        page.resize(900, 650)
        page.show()
        application.processEvents()
        pages.append(page)
        return page

    yield create
    for page in pages:
        page.shutdown_csv_structure()
        page.close()
        page.deleteLater()
    application.processEvents()


def start(page):
    controller = page._csv_structure_controller
    previous = len(controller.requests)
    page._queue_csv_structure()
    assert spin_until(lambda: len(controller.requests) == previous + 1)
    return controller, controller.requests[-1][0]


def result(columns=None, *, files=1, records=2):
    columns = ["ID", "Text"] if columns is None else columns
    return {"status": "ok", "columns": columns, "raw_columns": columns,
            "preview": {"columns": columns, "rows": [["001", "text"]]},
            "encoding": "utf-8-sig", "delimiter": ";", "files": files,
            "records": records, "folders": 1, "errors": [], "exclusion_corrections": []}


def control_values(page):
    return {"source_directory": page.widgets["source_directory"].text(),
            **{key: page.widgets[key].currentData() for key in
               ["csv_format_mode", "encoding", "delimiter", "quote_character", "header_mode", "column_structure_mode"]},
            "custom_columns": page.widgets["custom_columns"].values(),
            "selected_columns": page.widgets["selected_columns"].values()}


def test_panel_appears_after500ms_only_if_still_busy(panel):
    card, _host = panel
    assert card.SHOW_DELAY_MS == 500
    card.begin()
    QTest.qWait(200)
    assert not card.isVisible()
    assert spin_until(card.isVisible, timeout=0.7)
    assert card.is_busy and card.state == "busy"
    assert card.cancel_button.isVisible()
    assert not card.retry_button.isVisible()
    assert card.progress_bar.minimum() == card.progress_bar.maximum() == 0


def test_fast_success_never_flashes_the_delayed_panel(panel):
    card, _host = panel
    shows = []

    class ShowObserver(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.Show:
                shows.append(1)
            return False

    observer = ShowObserver(card)
    card.installEventFilter(observer)
    card.begin()
    card.finish("ok")
    QTest.qWait(650)
    assert not card.isVisible()
    assert not card.is_busy and card.state == "ok"
    assert shows == []


def test_progress_is_centered_and_shows_current_path_and_honest_counters(panel):
    card, host = panel
    card.begin()
    path = r"\\vpn-server\archive\year2026\current.csv"
    card.update_progress({"phase": "read_csv", "path": path, "folders": 7, "files": 3, "records": 42})
    assert spin_until(card.isVisible)
    assert "CSV" in card.phase_label.text()
    assert card.path_label.accessibleDescription() == path
    displayed_path = card.path_label.text()
    assert displayed_path == path or (displayed_path.endswith("…") and path.startswith(displayed_path[:-1]))
    counters = card.counters_label.text()
    assert "7" in counters.splitlines()[0] and "/" not in counters.splitlines()[0]
    assert "3 (max. 25)" in counters and "42 (max. 100)" in counters
    assert "%" not in counters + card.phase_label.text() + card.elapsed_label.text()
    assert card.progress_bar.minimum() == card.progress_bar.maximum() == 0
    assert (card.geometry().center() - host.rect().center()).manhattanLength() <= 2
    host.resize(1200, 800)
    QApplication.processEvents()
    assert (card.geometry().center() - host.rect().center()).manhattanLength() <= 2
    card.update_progress({"phase": "upstream", "upstream_current": 10000, "upstream_total": 0})
    assert "10000" in card.phase_label.text()
    assert "10000" not in card.counters_label.text(), "Upstream file-list rows polluted the25-CSV sample counter"
    assert "3 (max. 25)" in card.counters_label.text() and "42 (max. 100)" in card.counters_label.text()
    assert "%" not in card.phase_label.text()


def test_timeout_is_red_and_retry_does_not_close_settings_host(panel):
    card, host = panel
    retries = []
    card.retryRequested.connect(lambda: retries.append(1))
    card.begin()
    card.finish("timeout", "Keine Fortschritte von der Quelle")
    assert card.isVisible() and card.state == "timeout"
    assert ERROR_TEXT in card.phase_label.styleSheet()
    assert "Keine Fortschritte" in card.reason_text.toPlainText()
    assert card.retry_button.isVisible()
    assert not card.cancel_button.isVisible()
    assert not card.progress_bar.isVisible()
    card.retry_button.click()
    assert retries == [1]
    assert host.isVisible()


def test_single_csv_panel_uses_its_real_limits_instead_of_merge_limits(panel):
    card, _host = panel
    card.begin(max_files=1, max_records=51)
    assert "0 (max. 1)" in card.counters_label.text()
    assert "0 (max. 51)" in card.counters_label.text()


def test_cancel_only_sampling_preserves_all_inputs_and_ignores_late_success(page_factory):
    page = page_factory(encoding="cp1251", delimiter="|", quote_character="'", header_mode="no_header")
    before = control_values(page)
    controller, token = start(page)
    assert spin_until(page._csv_structure_panel.isVisible)
    page._csv_structure_panel.cancel_button.click()
    assert page.isVisible(), "Sampling cancellation closed the settings editor"
    assert not controller.is_running()
    assert page._csv_structure_panel.state == "cancelled"
    assert not page._csv_structure_token
    assert control_values(page) == before
    saved_columns = list(page._discovered_columns)
    controller.finish(token, result(["STALE", "WRONG"]))
    QApplication.processEvents()
    assert page._discovered_columns == saved_columns
    assert control_values(page) == before
    assert page._csv_structure_panel.state == "cancelled"


def test_timeout_result_marks_status_red_and_retry_starts_a_new_generation(page_factory):
    page = page_factory()
    controller, old = start(page)
    controller.finish(old, {"status": "timeout", "message": "QA source timeout", "error": {"message": "QA source timeout"}})
    panel = page._csv_structure_panel
    assert panel.state == "timeout" and panel.retry_button.isVisible()
    assert page.widgets["csv_structure_status"].property("csvStructureError")
    assert ERROR_TEXT in panel.phase_label.styleSheet()
    panel.retry_button.click()
    assert spin_until(lambda: len(controller.requests) == 2)
    current = controller.requests[-1][0]
    assert current != old
    controller.finish(old, result(["STALE", "WRONG"]))
    assert panel.is_busy
    controller.finish(current, result())
    assert page.structure_ready()
    assert page._discovered_columns == ["ID", "Text"]
    assert not panel.isVisible()
    assert not page.widgets["csv_structure_status"].property("csvStructureError")


def test_parameter_changes_debounce_and_old_progress_cannot_replace_new_status(page_factory):
    page = page_factory()
    controller, old = start(page)
    widget = page.widgets["delimiter"]
    for delimiter in ["|", ",", ";"]:
        widget.setCurrentIndex(widget.findData(delimiter))
        QTest.qWait(40)
    assert len(controller.requests) == 1, "Parameter edits bypassed250ms debounce"
    assert spin_until(lambda: len(controller.requests) == 2)
    current, snapshot = controller.requests[-1]
    assert current != old
    assert snapshot["settings"]["delimiter"] == ";"
    panel = page._csv_structure_panel
    controller.progress.emit(current, {"phase": "read_csv", "path": "current.csv", "files": 1, "records": 2, "folders": 1})
    controller.progress.emit(old, {"phase": "read_csv", "path": "STALE.csv", "files": 25, "records": 100, "folders": 999})
    controller.finish(old, result(["STALE", "WRONG"]))
    assert panel.path_label.text() == "current.csv"
    assert panel.is_busy
    assert "STALE" not in page._discovered_columns
    controller.finish(current, result())
    assert page._discovered_columns == ["ID", "Text"]


@pytest.mark.parametrize("format_mode", ["manual", "automatic"])
def test_snapshot_and_noheader_value_do_not_touch_source_files_on_gui_thread(page_factory, monkeypatch, tmp_path, format_mode):
    page = page_factory(csv_format_mode=format_mode, header_mode="no_header", custom_columns=[],
                        discovered_columns=[], selected_columns=[])
    page._discovered_columns = []

    def forbidden(*args, **kwargs):
        raise AssertionError("GUI snapshot must not infer, enumerate or read source files")

    for name in ["_infer_automatic_no_header_columns", "_read_csv_preview_columns",
                 "_discover_columns", "_iter_candidate_csv_structure_references"]:
        monkeypatch.setattr(page, name, forbidden)
    original_stat, original_open, original_scandir = Path.stat, Path.open, os.scandir
    main_thread = threading.get_ident()
    prefix = str(tmp_path).casefold()

    def applies(path):
        return threading.get_ident() == main_thread and str(path).casefold().startswith(prefix)

    def stat(path, *args, **kwargs):
        if applies(path):
            forbidden()
        return original_stat(path, *args, **kwargs)

    def open_file(path, *args, **kwargs):
        if applies(path):
            forbidden()
        return original_open(path, *args, **kwargs)

    def scandir(path):
        if applies(path):
            forbidden()
        return original_scandir(path)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(os, "scandir", scandir)
    saved = page.value()
    assert saved["custom_columns"] == []
    controller, _token = start(page)
    snapshot = controller.requests[-1][1]
    assert snapshot["settings"]["header_mode"] == "no_header"
    assert snapshot["settings"]["csv_format_mode"] == format_mode
    assert snapshot["settings"]["custom_columns"] == []
    assert snapshot["selected_output"] is None


def test_hiding_settings_cancels_active_generation_and_prevents_late_updates(page_factory):
    page = page_factory()
    controller, token = start(page)
    page.hide()
    QApplication.processEvents()
    assert not controller.is_running()
    assert not page._csv_structure_token
    assert not page._csv_structure_panel.isVisible()
    assert not page._csv_structure_panel.progress_bar._busy_timer.isActive(), "Hidden busy animation leaked its timer"
    previous = list(page._discovered_columns)
    controller.finish(token, result(["LATE", "WRONG"]))
    assert page._discovered_columns == previous


@pytest.mark.parametrize("status", ["error", "timeout", "cancelled"])
def test_hiding_old_settings_hides_terminal_panel_reparented_to_shared_viewport(page_factory, status):
    page = page_factory()
    viewport = QWidget()
    viewport.resize(900, 650)
    viewport.show()
    panel = page._csv_structure_panel
    panel.set_host(viewport)  # The production StepDialog uses its shared scroll viewport.
    try:
        controller, token = start(page)
        controller.finish(token, {"status": status, "message": "QA terminal state"})
        assert not page._csv_structure_token
        assert panel.isVisible() and panel.retry_button.isVisible()
        request_count = len(controller.requests)
        page.hide()
        QApplication.processEvents()
        assert viewport.isVisible(), "The next settings page still owns the shared visible viewport"
        assert not panel.isVisible(), "Old terminal status/Retry remained over a different settings page"
        QTest.qWait(300)
        assert len(controller.requests) == request_count
    finally:
        panel.set_host(page)
        viewport.close()
        viewport.deleteLater()


def test_closing_real_step_editor_reaps_its_blocked_child_without_gui_wait(application, monkeypatch, tmp_path):
    from app.ui.csv_structure_process import CsvStructureController as RealController
    from test_csv_structure_process_gui_7313 import OwnedProcessProbe, worker_hang

    created = []

    def make_controller(parent=None, **kwargs):
        controller = RealController(parent, timeout_seconds=15, poll_seconds=0.01, worker_target=worker_hang)
        created.append(controller)
        return controller

    monkeypatch.setattr(dialogs, "CsvStructureController", make_controller)
    settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
    settings.update(source_directory=str(tmp_path), csv_format_mode="manual", encoding="utf-8-sig",
                    delimiter=";", header_mode="each_file", discovered_columns=["ID", "Text"],
                    selected_columns=["ID", "Text"])
    step = {"id": "csv", "name": "CSV", "type": "csv_merge", "inputs": {}, "output": "csv", "settings": settings}
    editor = dialogs.StepDialog(step, [], base_directory=tmp_path)
    try:
        editor._show_page(editor.PAGE_SETTINGS)
        editor.resize(1100, 780)
        editor.show()
        page = editor._settings_pages["csv_merge"]
        controller = page._csv_structure_controller
        progress = []
        controller.progress.connect(lambda token, packet: progress.append(packet))
        page._queue_csv_structure()
        assert spin_until(lambda: bool(progress), timeout=7)
        assert not editor.primary_button.isEnabled(), "Save stayed enabled during unresolved background discovery"
        pid = progress[0]["pid"]
        with OwnedProcessProbe(pid) as probe:
            started = time.monotonic()
            editor.close()
            assert time.monotonic() - started < 0.5, "Editor close joined its blocked process"
            assert not editor.isVisible()
            assert not page._csv_structure_token
            assert spin_until(lambda: all(not c._jobs for c in created), timeout=4)
            assert probe.exited()
    finally:
        for controller in created:
            controller.shutdown()
        spin_until(lambda: all(not c._jobs for c in created), timeout=4)
        editor.close()
        editor.deleteLater()
        application.processEvents()


def test_main_window_source_options_pass_checkpoint_metadata_without_fs_or_sql_probes(application, monkeypatch):
    import sqlite3
    from app.ui import main_window

    database = r"\\unavailable-vpn\archive\pipeline.sqlite"
    preview_database = r"\\unavailable-vpn\archive\preview.sqlite"

    def task(kind, output):
        return {"id": output, "name": output, "type": kind, "output": output,
                "inputs": {}, "settings": {}}

    steps = [task("file_list", "files"), task("csv_load", "record"),
             task("csv_load", "frame"), task("csv_load", "preview")]
    records = [{"step_id": "files", "checkpoint_table": "files_table"},
               {"step_id": "record", "checkpoint_table": "record_table", "columns": ["RecordID", "RecordText"]},
               {"step_id": "frame", "checkpoint_table": "frame_table", "columns": []}]
    previews = {"frame": {"preview_frame": SimpleNamespace(columns=["FrameID", "FrameText"])},
                "preview": {"pipeline_database": preview_database, "checkpoint_table": "preview_table", "columns": ["PreviewID"]}}
    context = SimpleNamespace(current_scenario={"id": "test", "steps": steps},
                              repository=SimpleNamespace(latest_run=lambda _: {"pipeline_database": database, "steps": records}),
                              _cached_preview_result=lambda _scenario, step: previews.get(step))
    forbidden_calls = []

    def forbid(label):
        def fail(*args, **kwargs):
            forbidden_calls.append(label)
            raise AssertionError("Editor output options must pass metadata without probing " + label)
        return fail

    def guard_remote(original, label):
        def guarded(path, *args, **kwargs):
            if str(path).casefold().startswith(r"\\unavailable-vpn"):
                forbid(label)(path)
            return original(path, *args, **kwargs)
        return guarded

    # Restrict the filesystem poison to the source/checkpoint paths. Pytest
    # itself must remain able to format any failure and inspect local files.
    with monkeypatch.context() as probes:
        probes.setattr(Path, "is_file", guard_remote(Path.is_file, "Path.is_file"))
        probes.setattr(Path, "stat", guard_remote(Path.stat, "Path.stat"))
        probes.setattr(main_window, "RunTableStore", forbid("RunTableStore"))
        probes.setattr(sqlite3, "connect", forbid("sqlite3.connect"))
        options = {o["value"]: o for o in main_window.MainWindow._available_output_options_before(context, 4)}
    assert forbidden_calls == []
    assert {"_Service.Vollständiger Pfad", "_Service.Dateiname"}.issubset(options["files"]["schema"])
    for key in ["files", "record", "frame"]:
        assert options[key]["checkpoint_database"] == database
        assert options[key]["checkpoint_table"] == key + "_table"
        assert options[key]["checkpoint_limited"] is False
    assert options["record"]["schema"] == ["RecordID", "RecordText"]
    assert options["frame"]["schema"] == ["FrameID", "FrameText"]
    assert options["preview"]["checkpoint_database"] == preview_database
    assert options["preview"]["checkpoint_table"] == "preview_table"
    assert options["preview"]["checkpoint_limited"] is True
    assert options["preview"]["schema"] == ["PreviewID"]
