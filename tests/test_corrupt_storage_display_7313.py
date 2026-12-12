"""Damaged persisted data must not take down an already open Qt window."""
from __future__ import annotations

import json
import os

import pytest

from app.paths import AppPaths
from app.storage import ScenarioRepository


@pytest.fixture
def ui(tmp_path):
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(['corrupt-storage-display'])
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario('Still open')
    window = MainWindow(repo, paths)
    window.show()
    app.processEvents()
    yield app, window, repo, scenario
    window.close()
    window.deleteLater()
    app.processEvents()


def heartbeat(app):
    from PySide6.QtCore import QTimer
    seen = []
    QTimer.singleShot(0, lambda: seen.append(True))
    for _ in range(4):
        app.processEvents()
    assert seen


def test_unreadable_selected_scenario_keeps_window_and_original_bytes(ui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.qt_callback_guard import capture_qt_callback_exceptions

    app, window, repo, scenario = ui
    sid = scenario['id']
    primary = repo.scenario_dir(sid)/'scenario.json'
    backup = primary.with_suffix('.json.bak')
    primary.write_bytes(b'{incomplete')
    backup.write_bytes(b'{also incomplete')
    messages = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *a: messages.append(str(a[2])))
    with capture_qt_callback_exceptions() as errors:
        window._scenario_cards[sid].selected.emit(sid)
        heartbeat(app)
    assert not errors
    assert window.isVisible()
    assert window.current_scenario['id'] == sid
    assert len(messages) == 1 and 'nicht gelesen' in messages[0]
    assert primary.read_bytes() == b'{incomplete'
    assert backup.read_bytes() == b'{also incomplete'


@pytest.mark.parametrize('field,bad', [
    ('steps', [None]), ('steps', None), ('steps', 7),
    ('error', 'invalid'), ('warnings', {}), ('log', None), ('result_files', 'invalid'),
    ('error', {'message': []}), ('steps', [{'status': 'error', 'name': []}]),
])
def test_malformed_history_remains_visible_as_error_without_rewriting(ui, field, bad):
    from app.qt_callback_guard import capture_qt_callback_exceptions

    app, window, repo, scenario = ui
    record = {'id': 'run_bad', 'status': 'success', 'steps': [], field: bad}
    path = repo.runs_dir(scenario['id'])/'run_bad.json'
    payload = json.dumps(record).encode()
    path.write_bytes(payload)
    with capture_qt_callback_exceptions() as errors:
        window.refresh_history()
        window.refresh_steps()
        window._show_current_scenario_terminal()
        heartbeat(app)
    assert not errors
    assert window.isVisible()
    assert window.history_table.rowCount() == 1
    assert window.history_table.item(0, 1).text() == 'Fehler'
    assert 'konnte nicht gelesen werden' in window.history_table.item(0, 5).text()
    assert str(path) in window.history_table.item(0, 5).text()
    assert path.read_bytes() == payload


@pytest.mark.parametrize('backup_only', [False, True])
def test_same_second_retry_orders_by_commit_time_before_random_suffix(ui, monkeypatch, backup_only):
    _app, _window, repo, scenario = ui
    sid = scenario['id']
    ids = ['run_20261019_230000_zzzzzz', 'run_20261019_230000_aaaaaa']
    paths = []
    for index, run_id in enumerate(ids):
        path = repo.save_run(sid, {'id': run_id, 'started_at': '2026-10-19T23:00:00+02:00',
                                  'status': 'error' if index == 0 else 'success', 'steps': []})
        os.utime(path, ns=(1_790_000_000_000_000_000+index*1_000_000_000,)*2)
        paths.append(path)
    if backup_only:
        backup = paths[1].with_suffix('.json.bak')
        os.utime(backup, ns=(paths[1].stat().st_mtime_ns,)*2)
        paths[1].unlink()
    older = repo.save_run(sid, {'id': 'run_20261019_225959_zzzzzz',
                              'started_at': '2026-10-19T22:59:59+02:00', 'status': 'error', 'steps': []})
    os.utime(older, ns=(1_800_000_000_000_000_000,)*2)
    calls = []
    original = repo.path_migration.migrate_document
    def count(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(repo.path_migration, 'migrate_document', count)
    assert repo.latest_run(sid)['id'] == ids[1]
    assert len(calls) == 1
    calls.clear()
    assert repo.list_runs(sid, limit=1)[0]['id'] == ids[1]
    assert len(calls) == 1
    assert [run['id'] for run in repo.list_runs(sid, limit=2)] == [ids[1], ids[0]]
