"""The storage controls operate on the current local workspace."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from zipfile import ZipFile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QLabel, QMessageBox, QProgressBar,
    QPushButton, QToolButton,
)

from app import data_reserve
from app.paths import AppPaths
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.storage import ScenarioRepository
from app.ui import storage_dialog
from app.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["storage-dialog-gui"])


def _wait(application, condition, *, seconds=5):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        application.processEvents()
        if condition():
            return
        sleep(0.01)
    pytest.fail("The storage dialog did not reach the expected state")


def _write(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _run(root, number, payload):
    run_id = f"run_202611{number:02}_103000_a1234f"
    record = _write(root, f"runs/{run_id}.json", json.dumps({
        "id": run_id, "scenario_id": root.name, "status": "success",
        "finished_at": f"2026-11-{number:02}T11:00:00",
    }).encode())
    database = _write(root, f"cache/{run_id}/pipeline.sqlite", payload)
    return record, database


@pytest.fixture
def local_data(tmp_path):
    data = tmp_path / "data"
    scenario = data / "scenarios" / "synthetic"
    old_record, old_table = _run(scenario, 1, b"A" * 100_000)
    protected_record, protected_table = _run(scenario, 2, b"B" * 200_000)
    newest_record, newest_table = _run(scenario, 3, b"C" * 400_000)
    export = _write(scenario, "results/result.csv", b"R" * 300_000)
    settings = _write(scenario, "scenario.json", b'{"name":"Synthetic"}')
    return data, old_table, protected_table, newest_table, export, settings, (
        old_record, protected_record, newest_record,
    )


@pytest.fixture
def dialog(application, local_data, reserve_temp):
    data, _, protected, *_ = local_data
    panel = storage_dialog.StorageDialog(data, (protected,))
    panel.show()
    try:
        with capture_qt_callback_exceptions() as errors:
            _wait(application, panel.backup_button.isEnabled)
            yield panel
        assert not errors
    finally:
        _wait(application, lambda: panel.close_button.text() == "Schließen" and panel.close_button.isEnabled())
        panel.close()


def _figures(panel):
    return {key: panel.findChild(QLabel, f"storageSize_{key}").text()
            for key in ("total", "tables", "reclaimable", "results", "other")}


def _button(widget, label):
    return next(button for button in widget.findChildren(QPushButton) if button.text() == label)


def test_storage_cleanup_refreshes_figures_and_keeps_latest_protected_and_results(application, dialog, local_data):
    _, old, protected, newest, export, settings, records = local_data
    preserved = {path: path.read_bytes() for path in (protected, newest, export, settings, *records)}
    assert dialog.windowTitle() == "Speicherbelegung"
    assert dialog.clean_button.accessibleName() == "Bereinigung alter Tabellen" and dialog.clean_button.isEnabled()
    assert not dialog.clean_button.text() and not dialog.clean_button.icon().isNull()
    assert dialog.preview_clean_button.accessibleName() == "Bereinigung des Vorschau-Caches"
    assert not dialog.preview_clean_button.isEnabled()
    assert _figures(dialog) == {
        "total": "1,0 MB", "tables": "0,7 MB", "reclaimable": "0,1 MB",
        "results": "0,3 MB", "other": "< 0,1 MB",
    }

    dialog.clean_button.click()
    assert not dialog.clean_button.isEnabled()
    assert not dialog.backup_button.isEnabled()
    assert not dialog.close_button.isEnabled()
    assert not dialog.close()
    _wait(application, dialog.backup_button.isEnabled)

    assert dialog.isVisible() and dialog.close_button.isEnabled()
    assert not dialog.clean_button.isEnabled()
    assert _figures(dialog) == {
        "total": "0,9 MB", "tables": "0,6 MB", "reclaimable": "0 MB",
        "results": "0,3 MB", "other": "< 0,1 MB",
    }
    assert not old.exists()
    assert {path: path.read_bytes() for path in preserved} == preserved
    assert any("Freigegebener Speicher: 0,1 MB" == label.text() for label in dialog.findChildren(QLabel))


def test_preview_cleanup_frees_only_unreferenced_closed_preview_databases(application, local_data):
    data, old, protected, newest, export, settings, records = local_data
    cache = old.parent.parent
    stale = _write(data, "scenarios/preview-only/cache/preview_20261101_110000_a1234f/pipeline.sqlite", b"P" * 500_000)
    active = _write(cache, "preview_20261102_110000_a1234f/pipeline.sqlite", b"A" * 200_000)
    busy = _write(cache, "preview_20261103_110000_a1234f/pipeline.sqlite", b"B" * 300_000)
    wal = _write(busy.parent, "pipeline.sqlite-wal", b"pending")
    unknown = _write(cache, "preview_custom/pipeline.sqlite", b"unrelated")
    panel = storage_dialog.StorageDialog(data, (active, protected))
    panel.show()
    try:
        with capture_qt_callback_exceptions() as errors:
            _wait(application, panel.backup_button.isEnabled)
            size = panel.findChild(QLabel, "storageSize_preview_reclaimable")
            assert size.text() == "0,5 MB"
            assert panel.preview_clean_button.isEnabled() and panel.clean_button.isEnabled()

            panel.preview_clean_button.click()
            _wait(application, panel.backup_button.isEnabled)
            assert not stale.exists()
            assert size.text() == "0 MB"
            assert not panel.preview_clean_button.isEnabled() and panel.clean_button.isEnabled()
            assert all(path.is_file() for path in (old, active, busy, wal, unknown))

            panel.clean_button.click()
            _wait(application, panel.backup_button.isEnabled)
            assert not old.exists()
            assert all(path.is_file() for path in (active, busy, wal, unknown, protected, newest, export, settings, *records))
        assert not errors
    finally:
        _wait(application, panel.close_button.isEnabled)
        panel.close()


def _click_reserve(application, panel, *, results=True, tables=False):
    scope = []

    def choose_scope():
        options = application.activeModalWidget()
        if not isinstance(options, QDialog):
            return
        choices = {checkbox.text(): checkbox for checkbox in options.findChildren(QCheckBox)}
        try:
            location = options.findChild(QLabel, "reserveLocation")
            scope.append((options.windowTitle(), location.text(),
                          {name: checkbox.isChecked() for name, checkbox in choices.items()}))
            choices["Ergebnisdateien einschließen"].setChecked(results)
            choices["Zwischentabellen einschließen"].setChecked(tables)
            buttons = options.findChild(QDialogButtonBox)
            next(button for button in buttons.buttons() if button.text() == "Erstellen").click()
        finally:
            if options.isVisible():
                options.reject()

    QTimer.singleShot(0, choose_scope)
    panel.backup_button.click()
    assert scope == [("Sicherungsumfang", panel.findChild(QLabel, "reserveLocation").text(), {
        "Ergebnisdateien einschließen": True, "Zwischentabellen einschließen": False,
    })]


@pytest.fixture
def reserve_temp(tmp_path, monkeypatch):
    class LocalTime(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 10, 16, 7, 9)

    def fail_on_picker(*args, **kwargs):
        pytest.fail("Creating a backup opened a destination picker")

    target = tmp_path / "windows-temp"
    monkeypatch.setattr(storage_dialog, "default_reserve_directory", lambda: target)
    monkeypatch.setattr(data_reserve, "default_reserve_directory", lambda: target)
    monkeypatch.setattr(data_reserve, "datetime", LocalTime)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", fail_on_picker)
    return target


@pytest.mark.parametrize("results,tables", [(True, False), (False, True)])
def test_manual_reserve_writes_zip_using_visible_scope_choices(
    application, dialog, local_data, reserve_temp, results, tables,
):
    data, old, protected, newest, export, settings, records = local_data
    target = reserve_temp / "ReportFlow_Data_Reserve_2026-11-10_16-07-09.zip"
    assert dialog.findChild(QLabel, "reserveLocation").text() == f"Speicherort: {reserve_temp.resolve()}"
    _click_reserve(application, dialog, results=results, tables=tables)
    _wait(application, dialog.backup_button.isEnabled)

    selected = [settings, *records]
    if results:
        selected.append(export)
    if tables:
        selected.extend((old, protected, newest))
    with ZipFile(target) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == {
            "data/" + path.relative_to(data).as_posix(): path.read_bytes() for path in selected
        }
    assert any(label.text().startswith(f"Sicherung erstellt: {target}\nGröße: ") for label in dialog.findChildren(QLabel))

    first_archive = target.read_bytes()
    _click_reserve(application, dialog, results=results, tables=tables)
    _wait(application, dialog.backup_button.isEnabled)
    second = target.with_name(f"{target.stem}_1.zip")
    assert set(reserve_temp.iterdir()) == {target, second}
    assert target.read_bytes() == first_archive
    assert any(label.text().startswith(f"Sicherung erstellt: {second}\nGröße: ") for label in dialog.findChildren(QLabel))


def test_closing_during_reserve_requests_cancellation_and_preserves_old_zip(
    application, dialog, local_data, reserve_temp, monkeypatch,
):
    data, *_ = local_data
    target = data_reserve.create_dated_data_reserve(data, reserve_temp).path
    previous = target.read_bytes()
    _write(data, "new-settings.json", b'{}')
    entered, release = Event(), Event()
    verify = data_reserve._verify_archive

    def hold_at_verification(*args):
        entered.set()
        if not release.wait(10):
            raise TimeoutError("The GUI did not resume backup verification")
        return verify(*args)

    monkeypatch.setattr(data_reserve, "_verify_archive", hold_at_verification)
    try:
        _click_reserve(application, dialog)
        _wait(application, entered.is_set)
        assert list(reserve_temp.glob(f".{target.name}.*.tmp"))
        assert not dialog.backup_button.isEnabled() and not dialog.clean_button.isEnabled()
        assert dialog.close_button.text() == "Abbrechen" and dialog.close_button.isEnabled()
        assert dialog.findChild(QProgressBar).isVisible()
        assert any(label.text() == "Erstellung der Sicherung …" for label in dialog.findChildren(QLabel))

        assert not dialog.close()
        assert dialog.isVisible() and not dialog.close_button.isEnabled()
    finally:
        release.set()
    _wait(application, dialog.backup_button.isEnabled)
    assert dialog.close_button.text() == "Schließen" and dialog.close_button.isEnabled()
    assert not dialog.findChild(QProgressBar).isVisible()
    assert any(label.text() == "Abbruch der Sicherung" for label in dialog.findChildren(QLabel))
    assert target.read_bytes() == previous
    assert set(reserve_temp.iterdir()) == {target}


def test_scenario_toolbar_blocks_storage_during_edit_and_main_close_during_dialog(
    application, tmp_path, monkeypatch,
):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    repo.create_scenario("Synthetic")
    window = MainWindow(repo, paths)
    window.show()
    notifications, opened = [], []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: notifications.append(args))

    def respond():
        panel = application.activeModalWidget()
        if not isinstance(panel, storage_dialog.StorageDialog) or not panel.close_button.isEnabled():
            return
        close_request = QCloseEvent()
        application.sendEvent(window, close_request)
        opened.append((panel.windowTitle(), panel.isModal(), close_request.isAccepted(), panel.backup_button.isEnabled()))
        panel.close_button.click()

    timer = QTimer(window)
    timer.setInterval(10)
    timer.timeout.connect(respond)
    try:
        with capture_qt_callback_exceptions() as errors:
            button = window.findChild(QToolButton, "storageUsageButton")
            assert button.accessibleName() == "Speicherbelegung"
            assert not button.text() and not button.icon().isNull()
            window._step_editor_active = True
            button.click()
            window._step_editor_active = False
            assert len(notifications) == 1
            assert notifications[0][:2] == (window, "Speicherbelegung")
            assert "laufenden Vorgänge" in notifications[0][2]
            assert not opened

            timer.start()
            button.click()
            assert opened == [("Speicherbelegung", True, False, True)]
            assert window.isVisible()
            assert len(notifications) == 1
        assert not errors
    finally:
        timer.stop()
        window._step_editor_active = False
        window.close()


def test_automatic_reserve_on_close_is_opt_in_and_keeps_dated_snapshots(
    application, tmp_path, reserve_temp, monkeypatch,
):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Synthetic")
    scenario_dir = repo.scenario_dir(scenario["id"])
    run, _ = _run(scenario_dir, 1, b"table")
    _write(scenario_dir, "results/result.csv", b"result")
    target_folder = reserve_temp
    target_folder.mkdir()
    fixed_name = _write(target_folder, data_reserve.RESERVE_FILENAME, b"foreign backup file")
    settings = paths.data_dir / data_reserve.RESERVE_SETTINGS_FILENAME

    def dated_archives():
        archives = set(target_folder.glob("ReportFlow_Data_Reserve_*.zip"))
        for path in archives:
            assert re.fullmatch(r"ReportFlow_Data_Reserve_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:[_-]\d+)?\.zip",
                                path.name)
        return archives

    with capture_qt_callback_exceptions() as errors:
        panel = storage_dialog.StorageDialog(paths.data_dir, ())
        panel.show()
        _wait(application, panel.backup_button.isEnabled)
        automatic = next(check for check in panel.findChildren(QCheckBox)
                         if check.text() == "Automatische Sicherung beim Schließen")
        assert automatic.isEnabled() and not automatic.isChecked()
        assert all(button.text() != "Ordner auswählen" for button in panel.findChildren(QPushButton))

        automatic.click()
        _wait(application, panel.backup_button.isEnabled)
        assert automatic.isChecked()
        assert json.loads(settings.read_bytes()) == {"enabled": True}
        location = panel.findChild(QLabel, "reserveLocation")
        assert location.isVisible() and location.text() == f"Speicherort: {target_folder.resolve()}"
        assert not dated_archives()
        panel.close()

        window = MainWindow(repo, paths)
        window.show()
        assert window.close()
        assert not window.isVisible()
        target, = dated_archives()
        with ZipFile(target) as archive:
            assert archive.testzip() is None
            assert archive.read(f"data/{run.relative_to(paths.data_dir).as_posix()}") == run.read_bytes()
            assert any(name.endswith("/scenario.json") for name in archive.namelist())
            assert not any("/cache/" in name or "/results/" in name for name in archive.namelist())
        first_stat = target.stat()
        first_bytes = target.read_bytes()

        # The previous format keeps the feature enabled but discards its saved destination.
        legacy_folder = tmp_path / "legacy-backup-folder"
        settings.write_text(json.dumps({"directory": str(legacy_folder)}), encoding="utf-8")
        window.show()
        assert window.close()
        assert not window.isVisible()
        assert dated_archives() == {target}
        next_stat = target.stat()
        assert os.path.samestat(first_stat, next_stat)
        assert first_stat.st_mtime_ns == next_stat.st_mtime_ns
        assert target.read_bytes() == first_bytes
        changed = _write(paths.data_dir, "additional-settings.json", b'{"changed":true}')
        window.show()
        assert window.close()
        assert not window.isVisible()
        assert target in dated_archives()
        new_target, = dated_archives() - {target}
        with ZipFile(new_target) as archive:
            assert archive.testzip() is None
            assert archive.read("data/additional-settings.json") == changed.read_bytes()
        assert target.read_bytes() == first_bytes
        assert fixed_name.read_bytes() == b"foreign backup file"
        assert not legacy_folder.exists()

        # A write failure can still return the user to the open application.
        def fail_automatic_reserve(*args, **kwargs):
            raise OSError("Testziel ist nicht beschreibbar")

        monkeypatch.setattr(storage_dialog, "create_automatic_data_reserve", fail_automatic_reserve)
        shown = []

        def return_to_application():
            warning = application.activeModalWidget()
            if not isinstance(warning, storage_dialog.CloseReserveDialog):
                return
            back = _button(warning, "Zurück")
            if back.isVisible():
                shown.extend(label.text() for label in warning.findChildren(QLabel))
                back.click()

        timer = QTimer(window)
        timer.setInterval(10)
        timer.timeout.connect(return_to_application)
        window.show()
        timer.start()
        try:
            assert not window.close()
            assert window.isVisible()
            assert any("Datensicherung fehlgeschlagen\nTestziel ist nicht beschreibbar" in text for text in shown)
            assert dated_archives() == {target, new_target}
        finally:
            timer.stop()
            # Shared Qt teardown normally calls close() again. Dispose this
            # test window without requesting a second intentionally failed backup.
            window.hide()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    assert not errors
