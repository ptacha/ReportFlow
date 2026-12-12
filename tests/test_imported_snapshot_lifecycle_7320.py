"""Completed imports retain their data without accessing original files again."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.mark.parametrize('mode', ['run', 'preview'])
@pytest.mark.parametrize('change', ['modify', 'delete'])
def test_completed_import_uses_stored_rows_without_postread_source_io(tmp_path, monkeypatch, mode, change):
    source = tmp_path / 'input.csv'
    source.write_text('ID;Text\n0001;5,0\n0002;München\n', encoding='utf-8')
    output = tmp_path / 'result.xlsx'
    settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    settings.update(file=str(source), csv_format_mode='manual', encoding='utf-8', delimiter=';',
                    header_mode='first_row', discovered_columns=['ID', 'Text'])
    imported = {'id': 'import', 'name': 'Import', 'type': 'csv_load', 'output': 'data',
                'inputs': {}, 'settings': settings}
    export_settings = copy.deepcopy(STEP_TEMPLATES['excel_export'])
    export_settings.update(output_file_name=str(output), overwrite=True, include_run_info=False,
                           sheets=[{'input': 'source', 'sheet_name': 'Result',
                                    'selected_columns': ['ID', 'Text'],
                                    'selected_columns_order': ['ID', 'Text'], 'rename_columns': {}}])
    exported = {'id': 'export', 'name': 'Export', 'type': 'excel_export', 'output': 'xlsx',
                'inputs': {'source': 'data'}, 'settings': export_settings}
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario('Imported snapshot')
    scenario['steps'] = [imported, exported]
    runner = ScenarioRunner(repository, paths, scenario, run_id='snapshot')
    original_execute = runner._execute_step
    changed = False
    originals = {name: getattr(Path, name) for name in ('stat', 'resolve', 'exists', 'is_file', 'open')}

    def protect_original():
        def guard(name):
            def invoke(path, *args, **kwargs):
                if path == source:
                    pytest.fail('Already imported source was accessed again: ' + name)
                return originals[name](path, *args, **kwargs)
            return invoke
        for name in originals:
            monkeypatch.setattr(Path, name, guard(name))

    def execute(step):
        nonlocal changed
        result = original_execute(step)
        if step['id'] == 'import':
            # The real parser and its file handles have finished. A source may
            # now change independently of the already stored import result.
            if change == 'modify':
                source.write_text('ID;Text\n9999;new server data\n', encoding='utf-8')
            else:
                source.unlink()
            changed = True
            protect_original()
        return result

    monkeypatch.setattr(runner, '_execute_step', execute)
    try:
        if mode == 'preview':
            result = runner.preview('import', row_limit=100)
            frame = result['preview_frame']
        else:
            result = runner.run()
            frame = runner.values['data'].head(10)
        assert changed and result['status'] == 'success', result.get('error')
        assert frame[['ID', 'Text']].values.tolist() == [['0001', '5,0'], ['0002', 'München']]
        assert not any('Quellschutz' in message or 'Quelldateien geprüft' in message for message in result['log'])
        # Output protection still uses the registered source identity without
        # checking whether that path currently exists on the server.
        with pytest.raises(PermissionError):
            runner._assert_output_is_not_source(source)
        runner._assert_output_is_not_source(output)
        if mode == 'run':
            from openpyxl import load_workbook
            workbook = load_workbook(output)
            try:
                rows = list(workbook['Result'].values)
                assert rows[:3] == [('ID', 'Text'), ('0001', '5,0'), ('0002', 'München')]
            finally:
                workbook.close()
    finally:
        runner.close()


def test_missing_input_fails_at_actual_read_with_no_result(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario('Missing source')
    settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    settings.update(file=str(tmp_path / 'missing.csv'), csv_format_mode='manual')
    scenario['steps'] = [{'id': 'import', 'name': 'Import', 'type': 'csv_load', 'output': 'data',
                          'inputs': {}, 'settings': settings}]
    runner = ScenarioRunner(repository, paths, scenario, run_id='missing')
    try:
        result = runner.preview('import')
        assert result['status'] == 'error' and 'data' not in runner.values
    finally:
        runner.close()
