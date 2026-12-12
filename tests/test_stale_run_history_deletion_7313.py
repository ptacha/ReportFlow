"""History deletion uses live worker identity instead of a stale JSON flag."""
from __future__ import annotations

import os
import sys
import threading

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
pytest.importorskip('PySide6')
from PySide6.QtCore import QThread, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.ui.main_window import MainWindow


class WaitingWorker(QThread):
    def __init__(self, run_id, parent):
        super().__init__(parent)
        self.run_id = run_id
        self.entered = threading.Event()
        self.release = threading.Event()

    def run(self):
        self.entered.set()
        self.release.wait(5)


def make_run(repo, sid, rid, status='running'):
    result = repo.results_dir(sid)/(rid+'.xlsx')
    result.write_bytes(b'result fixture')
    cache = repo.cache_dir(sid)/rid
    cache.mkdir(parents=True, exist_ok=True)
    database = cache/'pipeline.sqlite'
    database.write_bytes(b'cache fixture')
    log = repo.logs_dir(sid)/(rid+'.log')
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('execution fixture')
    error_log = log.with_name(rid+'_error.log')
    error_log.write_text('error fixture')
    record = {'id': rid, 'scenario_id': sid, 'status': status,
              'started_at': '2026-10-20T09:00:00+02:00', 'finished_at': None,
              'steps': [], 'result_files': [str(result)], 'execution_log': str(log)}
    primary = repo.save_run(sid, record)
    paths = [primary, primary.with_suffix('.json.bak'), result, database, log, error_log]
    return record, paths, cache


@pytest.fixture
def gui(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication(['stale-history-deletion'])
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario('Interrupted run')
    sid = scenario['id']
    rid = 'run_20261020_090000_stale'
    record, artifacts, cache = make_run(repo, sid, rid)
    window = MainWindow(repo, paths)
    window.show()
    notices, hooks, pulses, workers = [], [], [], []
    control = {'answer': QMessageBox.StandardButton.Yes, 'on_confirm': None}
    monkeypatch.setattr(sys, 'excepthook', lambda *args: hooks.append(args))

    def respond():
        pulses.append(True)
        for box in app.topLevelWidgets():
            if isinstance(box, QMessageBox) and box.isVisible():
                notices.append((box.windowTitle(), box.text()))
                if box.standardButtons() & QMessageBox.StandardButton.Yes:
                    callback = control.pop('on_confirm', None)
                    if callback is not None:
                        callback()
                    box.done(control['answer'])
                else:
                    box.accept()

    timer = QTimer(window)
    timer.timeout.connect(respond)
    timer.start(10)

    def activate(run_id, *, finished=False):
        worker = WaitingWorker(run_id, window)
        workers.append(worker)
        worker.start()
        assert worker.entered.wait(1)
        if finished:
            worker.release.set()
            assert worker.wait(1000)
        window.workers[sid] = worker
        window.execution_states[sid] = {
            'mode': 'run', 'run_id': run_id or '', 'completed': False,
            'snapshot': scenario, 'started_at': record['started_at'], 'log': [],
        }
        return worker

    def select(target=rid):
        window.refresh_history()
        for row in range(window.history_table.rowCount()):
            item = window.history_table.item(row, 0)
            if item.data(Qt.ItemDataRole.UserRole)['id'] == target:
                window.history_table.setCurrentCell(row, 0)
                return row
        raise AssertionError('Expected history entry is missing')

    select()
    yield app, window, repo, scenario, record, artifacts, cache, notices, hooks, pulses, control, activate, select
    timer.stop()
    for worker in workers:
        worker.release.set()
        assert worker.wait(2000)
    window.workers.clear()
    window.execution_states.clear()
    window.close()
    window.deleteLater()
    app.processEvents()


def alive(gui):
    _app, window, *_ = gui
    hooks, pulses = gui[8:10]
    before = len(pulses)
    QTest.qWait(40)
    assert len(pulses) > before
    assert window.isVisible() and not hooks


def test_repository_default_keeps_conservative_running_guard(gui):
    _app, _window, repo, scenario, record, paths, *_ = gui
    before = {path: path.read_bytes() for path in paths}
    with pytest.raises(RuntimeError, match='laufende'):
        repo.delete_run(scenario['id'], record['id'])
    assert {path: path.read_bytes() for path in paths} == before


def test_checked_inactive_repository_deletes_all_owned_artifacts(gui):
    _app, _window, repo, scenario, record, paths, cache, *_ = gui
    report = repo.delete_run(scenario['id'], record['id'], active_run_id='')
    assert report['deleted_result_files'] == [str(paths[2])]
    assert not any(path.exists() for path in paths)
    assert not cache.exists()


def test_stale_error_row_deletes_through_real_confirmation(gui):
    _app, window, _repo, _scenario, _record, paths, cache, notices, *_ = gui
    assert window.history_table.item(0, 1).text() == 'Fehler'
    window.delete_selected_run()
    assert not any(path.exists() for path in paths) and not cache.exists()
    assert window.history_table.rowCount() == 0
    assert any('löschen?' in text for _title, text in notices)
    assert not any('nicht vollständig' in text for _title, text in notices)
    alive(gui)


@pytest.mark.parametrize('stored_status', ['running', 'error'])
def test_matching_live_worker_is_protected_even_with_terminal_saved_status(gui, stored_status):
    _app, window, repo, scenario, record, paths, _cache, notices, *_ = gui
    record['status'] = stored_status
    repo.save_run(scenario['id'], record)
    gui[11](record['id'])
    gui[12]()
    before = {path: path.read_bytes() for path in paths}
    window.delete_selected_run()
    assert any('laufende' in text for _title, text in notices)
    assert not any('löschen?' in text for _title, text in notices)
    assert {path: path.read_bytes() for path in paths} == before
    with pytest.raises(RuntimeError, match='laufende'):
        repo.delete_run(scenario['id'], record['id'], active_run_id=record['id'])
    alive(gui)


def test_old_stale_run_can_be_deleted_while_different_run_is_active(gui):
    _app, window, repo, scenario, record, paths, _cache, *_ = gui
    current, current_paths, _ = make_run(repo, scenario['id'], 'run_20261020_090100_active')
    gui[11](current['id'])
    gui[12](record['id'])
    assert window._selected_run()['status'] == 'error'
    before = {path: path.read_bytes() for path in current_paths}
    window.delete_selected_run()
    assert not any(path.exists() for path in paths)
    assert {path: path.read_bytes() for path in current_paths} == before
    alive(gui)


def test_worker_activation_during_confirmation_prevents_deletion(gui):
    _app, window, _repo, _scenario, record, paths, _cache, notices, *_ = gui
    before = {path: path.read_bytes() for path in paths}
    gui[10]['on_confirm'] = lambda: gui[11](record['id'])
    window.delete_selected_run()
    assert any('löschen?' in text for _title, text in notices)
    assert any('laufende' in text for _title, text in notices)
    assert {path: path.read_bytes() for path in paths} == before
    alive(gui)


def test_declining_confirmation_leaves_every_artifact_untouched(gui):
    _app, window, _repo, _scenario, _record, paths, _cache, *_ = gui
    before = {path: path.read_bytes() for path in paths}
    gui[10]['answer'] = QMessageBox.StandardButton.No
    window.delete_selected_run()
    assert {path: path.read_bytes() for path in paths} == before
    alive(gui)


def test_shared_result_is_kept_when_stale_history_is_deleted(gui):
    _app, window, repo, _scenario, _record, paths, cache, *_ = gui
    other = repo.create_scenario('Uses shared output')
    other_path = repo.save_run(other['id'], {
        'id': 'run_shared', 'status': 'success', 'steps': [], 'result_files': [str(paths[2])],
    })
    window.delete_selected_run()
    assert paths[2].read_bytes() == b'result fixture'
    assert other_path.exists()
    assert not paths[0].exists() and not paths[1].exists() and not cache.exists()
    alive(gui)


def test_finished_worker_not_yet_removed_does_not_block_stale_run(gui):
    _app, window, _repo, _scenario, record, paths, *_ = gui
    gui[11](record['id'], finished=True)
    gui[12]()
    window.delete_selected_run()
    assert not any(path.exists() for path in paths)
    alive(gui)


def test_unknown_live_worker_identity_keeps_deletion_conservative(gui):
    _app, window, _repo, _scenario, _record, paths, _cache, notices, *_ = gui
    gui[11]('')
    gui[12]()
    before = {path: path.read_bytes() for path in paths}
    window.delete_selected_run()
    assert {path: path.read_bytes() for path in paths} == before
    assert any('laufende' in text for _title, text in notices)
    alive(gui)
