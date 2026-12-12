"""File-list owner selection is opt-in and survives editing."""
from __future__ import annotations

import copy
import multiprocessing
import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QPoint, QThread, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout, QWidget

from app.models import new_step
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import InlineRadioChoice, SettingsPage


class OwnerListingThread(QThread):
    """Exercise the same QThread-to-spawn boundary as a scenario worker."""

    def __init__(self, root, source):
        super().__init__()
        self.root = root
        self.source = source
        self.frame = None
        self.error = None

    def run(self):
        from app.paths import AppPaths
        from app.runner import ScenarioRunner
        from app.storage import ScenarioRepository

        root = self.root
        paths = AppPaths(root, root / "data", root / "data/scenarios", root / "logs", True)
        repo = ScenarioRepository(paths)
        runner = ScenarioRunner(repo, paths, {
            "id": "qt_owner_listing", "name": "Owner listing", "steps": [], "options": {},
        }, cancel_check=self.isInterruptionRequested, run_id="qt_owner_run")
        try:
            result = runner._file_list({"output": "files", "settings": {
                "source_directory": str(self.source), "recursive": False,
                "include_extensions": [".txt"], "owner_mode": "always",
            }})
            self.frame = result.head(100)
        except BaseException as exc:
            self.error = repr(exc)
        finally:
            runner.close()


@pytest.fixture
def gui_pages():
    app = QApplication.instance() or QApplication(["file-owner-mode"])
    pages = []

    def create(step_type="file_list", settings=None, width=620):
        page = SettingsPage(step_type, copy.deepcopy(settings or {}))
        pages.append(page)
        page.resize(width, 800)
        page.show()
        app.processEvents()
        return page

    yield create
    for page in pages:
        page.close()
        page.deleteLater()
    app.processEvents()


def test_new_file_list_defaults_to_no_owner_lookup(gui_pages):
    assert STEP_TEMPLATES["file_list"]["owner_mode"] == "never"
    page = gui_pages(settings=new_step("file_list")["settings"])
    mode = page.widgets["owner_mode"]
    assert isinstance(mode, InlineRadioChoice)
    assert mode.currentData() == "never"
    assert mode.currentText() == "Nicht ermitteln"
    assert page.value()["owner_mode"] == "never"


@pytest.mark.parametrize("mode", ["never", "auto", "always"])
def test_file_owner_mode_survives_save_and_reopen(gui_pages, mode):
    page = gui_pages(settings=STEP_TEMPLATES["file_list"])
    choice = page.widgets["owner_mode"]
    choice.setCurrentIndex(choice.findData(mode))
    saved = page.value()
    assert saved["owner_mode"] == mode
    reopened = gui_pages(settings=saved)
    assert reopened.widgets["owner_mode"].currentData() == mode


@pytest.mark.parametrize("settings", [{}, {"owner_mode": None}, {"owner_mode": "invalid"}])
def test_missing_or_invalid_owner_mode_uses_safe_default(gui_pages, settings):
    page = gui_pages(settings=settings)
    assert page.widgets["owner_mode"].currentData() == "never"
    assert page.value()["owner_mode"] == "never"


@pytest.mark.parametrize("step_type", ["zip_content", "csv_merge", "xml_read", "excel_load"])
def test_other_task_editors_have_no_owner_control(gui_pages, step_type):
    assert all("owner_mode" not in value for key, value in STEP_TEMPLATES.items() if key != "file_list")
    page = gui_pages(step_type=step_type, settings=STEP_TEMPLATES[step_type])
    assert "owner_mode" not in page.widgets
    assert "owner_mode" not in page.value()


@pytest.mark.parametrize("width", [620, 780])
def test_owner_choices_fit_on_one_line_at_normal_form_width(gui_pages, width):
    page = gui_pages(width=width)
    choice = page.widgets["owner_mode"]
    assert [choice.currentText(), choice.count()] == ["Nicht ermitteln", 3]
    buttons = choice._buttons
    positions = [button.mapTo(page, QPoint()) for button in buttons]
    assert len({position.y() for position in positions}) == 1
    assert all(button.width() >= button.sizeHint().width() for button in buttons)
    assert all(position.x() >= 0 and position.x() + button.width() <= page.width()
               for position, button in zip(positions, buttons))


def test_real_owner_helper_from_qthread_keeps_gui_alive_and_cleans_up(tmp_path):
    from app.system_columns import BESITZER, DATEINAME, FILE_LIST_SCHEMA

    app = QApplication.instance() or QApplication(["threaded-owner-helper"])
    source = tmp_path / "files"
    source.mkdir()
    for index in range(6):
        (source / f"file_{index}.txt").write_text("owner fixture", encoding="utf-8")
    existing_children = {child.pid for child in multiprocessing.active_children()}
    window = QWidget()
    window.resize(300, 100)
    window.show()
    worker = OwnerListingThread(tmp_path, source)
    pulses = []
    timer = QTimer(window)
    timer.timeout.connect(lambda: pulses.append(worker.isRunning()))
    timer.start(10)
    try:
        worker.start()
        deadline = time.monotonic() + 10
        while not worker.isFinished() and time.monotonic() < deadline:
            QTest.qWait(20)
        assert worker.isFinished(), "Owner lookup did not finish within its bounded budget"
        assert worker.wait(1000)
        assert worker.error is None, worker.error
        assert window.isVisible()
        assert any(pulses), "GUI timer stopped while the owner helper was running"
        assert list(worker.frame.columns) == list(FILE_LIST_SCHEMA)
        assert set(worker.frame[DATEINAME]) == {f"file_{index}.txt" for index in range(6)}
        assert worker.frame[BESITZER].map(lambda value: isinstance(value, str) and bool(value.strip())).all()
        assert not [child for child in multiprocessing.active_children()
                    if child.pid not in existing_children and child.is_alive()]
    finally:
        timer.stop()
        worker.requestInterruption()
        assert worker.wait(10000)
        window.close()
        window.deleteLater()
        app.processEvents()


def test_extension_actions_stay_in_their_cells_in_modal_file_list_editor():
    app = QApplication.instance() or QApplication(["modal-file-list-actions"])
    loop = QEventLoop()
    errors = []
    dialogs = []

    def open_dialog():
        dialog = QDialog()
        dialogs.append(dialog)
        page = SettingsPage("file_list", copy.deepcopy(STEP_TEMPLATES["file_list"]))
        layout = QVBoxLayout(dialog)
        layout.addWidget(page)
        dialog.resize(650, 850)

        def assert_cells():
            table = page.widgets["extension_filter"].table
            cells = [table.cellWidget(row, 3) for row in range(table.rowCount() - 1)]
            assert all(cell is not None and cell.isVisible() for cell in cells)
            visible = [cell for cell in table.viewport().findChildren(QWidget, "TableActionCell")
                       if cell.isVisible()]
            assert set(visible) == set(cells), "Replaced extension actions cover the value column"
            for row, cell in enumerate(cells):
                assert table.visualRect(table.model().index(row, 3)).contains(cell.geometry())
                assert not cell.geometry().intersects(table.visualRect(table.model().index(0, 0)))

        def inspect():
            try:
                assert app.activeModalWidget() is dialog
                assert_cells()
                page.widgets["extension_filter"]._refresh_actions()
                app.processEvents()
                assert_cells()
            except BaseException as exc:
                errors.append(exc)
            finally:
                dialog.reject()

        QTimer.singleShot(30, inspect)
        dialog.exec()
        loop.quit()

    def timeout():
        errors.append(AssertionError("Modal extension editor did not finish"))
        for dialog in dialogs:
            dialog.reject()
        loop.quit()

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(timeout)
    watchdog.start(5000)
    try:
        QTimer.singleShot(0, open_dialog)
        loop.exec()
        if errors:
            raise errors[0]
    finally:
        watchdog.stop()
        for dialog in dialogs:
            dialog.close()
            dialog.deleteLater()
        app.processEvents()
