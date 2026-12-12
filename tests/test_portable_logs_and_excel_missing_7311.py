"""Regression checks for unified portable logs and Excel stale-column handling."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.app_log_paths import application_log_directory, scenario_log_directory
from app.core.diagnostics import diagnostic_log_path, log_ignored_exception
from app.json_store import JsonStore
from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.tasks.excel_runtime import ExcelTaskRuntimeMixin
from app.excel_column_sync import sync_excel_export_columns


def _paths(root: Path) -> AppPaths:
    return AppPaths(root, root / 'data', root / 'data' / 'scenarios', root / 'logs', True)


def test_diagnostic_log_is_beside_program_and_does_not_use_appdata(tmp_path, monkeypatch):
    monkeypatch.setattr('app.core.diagnostics.application_log_directory', lambda: tmp_path / 'logs')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'elsewhere'))
    log_ignored_exception('Dateiquelle', RuntimeError('Netzwerkquelle fehlt'))
    assert diagnostic_log_path() == tmp_path / 'logs' / 'diagnostics.log'
    assert 'Netzwerkquelle fehlt' in diagnostic_log_path().read_text(encoding='utf-8')
    assert not (tmp_path / 'elsewhere').exists()


def test_create_on_frozen_windows_uses_log_folder_next_to_exe(tmp_path, monkeypatch):
    import app.paths as path_module
    root = tmp_path / 'ReportFlowPortable'
    exe = root / 'ReportFlow_7.3.1.4.exe'
    root.mkdir()
    exe.write_bytes(b'MZ')
    monkeypatch.setattr(path_module.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(path_module.sys, 'executable', str(exe))
    paths = AppPaths.create()
    assert paths.app_dir == root
    assert paths.logs_dir == root / 'logs'
    assert paths.logs_dir.is_dir()
    assert not (root / 'logs' / '.reportflow_log_write_test').exists()
    assert paths.scenarios_dir == root / 'data' / 'scenarios'
    assert not (root / 'data' / 'logs').exists()


def test_new_logs_run_history_portable_and_legacy_path_still_resolves(tmp_path):
    root = tmp_path / 'ProjectA'
    paths = _paths(root)
    paths.scenarios_dir.mkdir(parents=True)
    repo = ScenarioRepository(paths)
    scenario_id = 'abc123'
    actual_log = repo.logs_dir(scenario_id) / 'run_7.log'
    actual_log.parent.mkdir(parents=True, exist_ok=True)
    actual_log.write_text('test', encoding='utf-8')
    assert actual_log.parent == root / 'logs' / 'scenarios' / scenario_id
    repo.save_run(scenario_id, {'id': 'run_7', 'started_at': '2026-10-18T09:00:00', 'status': 'success',
                                'execution_log': str(actual_log)})
    stored = JsonStore.read(repo.runs_dir(scenario_id) / 'run_7.json')
    assert stored['execution_log'] == '{LOGS_DIR}/scenarios/abc123/run_7.log'
    assert repo.list_runs(scenario_id)[0]['execution_log'] == str(actual_log)
    legacy = root / 'data' / 'scenarios' / scenario_id / 'logs' / 'run_older.log'
    assert repo.resolve_recorded_path(scenario_id, '{DATA_DIR}/scenarios/abc123/logs/run_older.log') == legacy


def test_deleting_one_run_only_deletes_its_own_new_logs(tmp_path):
    paths = _paths(tmp_path)
    paths.scenarios_dir.mkdir(parents=True)
    repo = ScenarioRepository(paths)
    sid='abcdef'
    log = repo.logs_dir(sid) / 'run_1.log'
    other = repo.logs_dir(sid) / 'run_2.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('run1', encoding='utf-8')
    other.write_text('run2', encoding='utf-8')
    repo.save_run(sid, {'id':'run_1','started_at':'2026-10-18T09:00:00','status':'success','execution_log':str(log)})
    repo.delete_run(sid,'run_1')
    assert not log.exists()
    assert other.read_text(encoding='utf-8') == 'run2'


def test_log_token_rejects_escape_attempts(tmp_path):
    paths = _paths(tmp_path)
    with pytest.raises(ValueError):
        paths.resolve_user_path('{LOGS_DIR}/../../outside.log')


def test_excel_default_ignores_missing_columns_but_keeps_strict_option():
    assert STEP_TEMPLATES['excel_export']['missing_column_action'] == 'ignore'
    class Ref:
        columns = ['Erhalten']
    mixin = ExcelTaskRuntimeMixin()
    columns, headers = mixin._excel_output_layout(Ref(), {'selected_columns':['Fehlt','Erhalten']})
    assert columns == ['Erhalten'] and headers == ['Erhalten']
    with pytest.raises(KeyError,match='Fehlende Exportspalten'):
        mixin._excel_output_layout(Ref(), {'selected_columns':['Fehlt','Erhalten'], 'missing_column_action':'error'})
    with pytest.raises(ValueError,match='Keine der ausgewählten Excel-Spalten'):
        mixin._excel_output_layout(Ref(), {'selected_columns':['Fehlt'], 'missing_column_action':'ignore'})


def test_excel_deleted_column_vanishes_from_selection_not_replaced_by_all():
    source = {'id':'s1','name':'Quelle','type':'csv_load','inputs':{}, 'output':'tbl',
              'settings':{'discovered_columns':['A'], 'selected_columns':['A']}}
    excel = {'id':'s2','name':'Bericht','type':'excel_export','inputs':{'source':'tbl'},
             'settings':{'sheets':[{'input':'source','sheet_name':'Daten',
                  'selected_columns':['Alt','A'], 'selected_columns_order':['Alt','A'],
                  'rename_columns':{'Alt':'Veraltet','A':'Neu'}}]}}
    scenario={'steps':[source, excel]}
    removed = sync_excel_export_columns(scenario)
    assert removed == [('Bericht','Daten',['Alt'])]
    sheet=excel['settings']['sheets'][0]
    assert sheet['selected_columns'] == ['A']
    assert sheet['selected_columns_order'] == ['A']
    assert sheet['rename_columns'] == {'A':'Neu'}
