"""Пользовательские CSV-папки: единое назначение, публикация и удаление истории."""
from __future__ import annotations

import itertools
from pathlib import Path

import pandas as pd
import pytest

from app.core.output_directories import (
    CSV_DEFAULT_SUBDIRECTORY, csv_output_directory, normalize_csv_subdirectory,
    unique_csv_subdirectory_name,
)
from app.core.scenario_analysis import planned_csv_outputs, analyze_scenario
from app.tasks.csv_row_export_runtime import csv_row_export_options
from app.texts_de import task_output_values
from test_csv_roundtrip_safety_7302 import runner, export_step, import_step, write_source


@pytest.mark.parametrize('proposed,expected', [
    ('CSV-Export_{datetime}', 'CSV-Export_{datetime}'), ('Metadaten', 'Metadaten'),
    (r'results\Metadaten', 'Metadaten'), ('results/Metadaten', 'Metadaten'),
    (r'RESULTS\Metadaten.v2', 'Metadaten.v2'), ('Prüfung Äöü 01', 'Prüfung Äöü 01'),
    ('日本語', '日本語'), ('{datetime}_Metadaten', '{datetime}_Metadaten'),
])
def test_safe_subdirectory_names_and_display_prefix(proposed, expected):
    assert normalize_csv_subdirectory(proposed) == expected


@pytest.mark.parametrize('name', ['', None, '.', '..', '../other', r'..\other', '/tmp/out',
    r'C:\Temp', 'C:out', r'\\server\share', 'results', 'result'])
def test_root_like_names(name):
    if name in ('results', 'result'):
        assert normalize_csv_subdirectory(name) == name  # Обычное имя внутри results.
    else:
        with pytest.raises(ValueError):
            normalize_csv_subdirectory(name)


@pytest.mark.parametrize('name', ['results/../other', 'results/a/b', 'a/b', r'a\b',
    'a\x00b', 'a\nb', 'a:b', 'a?b', 'a*b', 'a|b', 'a"b', 'a<b', 'a>b',
    'name.', 'CON', 'con.csv', 'LPT1', 'COM9', 'COM¹', 'NUL.txt', '{date}', '{bad}',
    '{datetime', '{{datetime}}', 'а'*101, 'results/'])
def test_invalid_folder_is_rejected_in_planner_and_runtime_options(tmp_path, name):
    task = export_step(output_subdirectory=name)
    with pytest.raises(ValueError):
        csv_row_export_options(task['settings'])
    with pytest.raises(ValueError):
        planned_csv_outputs({'steps': [task]}, tmp_path, output_stamp='20261017_130000')


def test_visible_numbering_casefold_templates_and_disk(tmp_path):
    assert unique_csv_subdirectory_name(r'results\Metadaten_{datetime}', ['Metadaten_{datetime}']) == 'Metadaten_{datetime}_2'
    assert unique_csv_subdirectory_name('Metadaten_{datetime}', ['METADATEN_{datetime}', 'Metadaten_{datetime}_2']) == 'Metadaten_{datetime}_3'
    assert unique_csv_subdirectory_name('Other', ['Metadaten']) == 'Other'
    (tmp_path/'Metadaten').mkdir()
    (tmp_path/'Metadaten_2').write_text('Do not change', encoding='utf-8')
    assert unique_csv_subdirectory_name('Metadaten', [], results_dir=tmp_path) == 'Metadaten_3'
    assert (tmp_path/'Metadaten_2').read_text() == 'Do not change'


def test_old_scenarios_keep_default_and_ignore_external_destination(tmp_path):
    settings = {'destination_directory': str(tmp_path.parent/'foreign')}
    target = csv_output_directory(settings, tmp_path, '20261017_130000')
    assert target == tmp_path/'CSV-Export_20261017_130000'
    assert csv_output_directory({'output_subdirectory': 'Metadaten_{datetime}'}, tmp_path, 'stamp').name == 'Metadaten_stamp'


@pytest.mark.parametrize('order', list(itertools.permutations(['Meta', 'Prüfung', 'Meta'])))
def test_preflight_reservation_and_runtime_paths_match_in_different_orders(runner, order):
    steps = [export_step(str(i), columns=['ID', 'Text'], output_subdirectory=name) for i,name in enumerate(order)]
    runner.scenario['steps'] = steps
    root = runner.repository.results_dir(runner.scenario_id)
    before = planned_csv_outputs(runner.scenario, root, output_stamp=runner._run_output_stamp)
    runner._plan_and_reserve_outputs()
    runner.values['source'] = runner._store().from_frame(pd.DataFrame({'ID':['001','002'], 'Text':['Äpfel',r'C:\Scan\A.pdf']}), 'source')
    folders = []
    for task, target, _ in before:
        assert runner._planned_output_paths[task['id']] == target
        result = runner._csv_row_export(task)
        assert result.result_file == target
        assert target.parent == root
        assert sorted(p.name for p in target.iterdir()) == ['001.csv', '002.csv']
        read = runner._csv_load(import_step(target/'001.csv', columns=['ID','Text']))
        assert read.head(1)['Text'].tolist() == ['Äpfel']
        folders.append(target)
    assert len(set(folders)) == 3
    assert set(p.name for p in folders) == {'Meta', 'Prüfung', 'Meta_2'}


def test_excel_inside_custom_csv_folder_is_rejected_before_first_task(runner):
    runner.scenario['steps'] = [export_step(output_subdirectory='Metadata'),
        {'id':'excel','name':'Excel','type':'excel_export', 'inputs': {'source': 'source'},
         'settings': {'output_file_name': 'Metadata/foreign.xlsx'}}]
    with pytest.raises(ValueError, match='CSV-Ausgabeordner'):
        runner._plan_and_reserve_outputs()
    assert not (runner.repository.results_dir(runner.scenario_id)/'Metadata').exists()


def test_late_foreign_folder_is_unchanged(runner):
    task = export_step(columns=['ID','Text'], output_subdirectory='Metadata')
    runner.scenario['steps'] = [task]
    runner._plan_and_reserve_outputs()
    runner.values['source'] = runner._store().from_frame(pd.DataFrame({'ID':['001'], 'Text':['OK']}),'source')
    target = runner._planned_output_paths[task['id']]
    target.mkdir(parents=True)
    old = target/'foreign.csv';old.write_bytes(b'unchanged')
    with pytest.raises(FileExistsError):
        runner._csv_row_export(task)
    assert old.read_bytes() == b'unchanged' and list(target.iterdir()) == [old]


def test_same_custom_folder_in_second_run_is_numbered(runner):
    task = export_step(columns=['ID','Text'], output_subdirectory='Metadata')
    runner.values['source'] = runner._store().from_frame(pd.DataFrame({'ID':['001'], 'Text':['OK']}),'source')
    first = runner._csv_row_export(task).result_file
    snapshot = (first/'001.csv').read_bytes()
    second = runner._csv_row_export(task).result_file
    assert first.name == 'Metadata' and second.name == 'Metadata_2'
    assert (first/'001.csv').read_bytes() == snapshot


@pytest.mark.parametrize('foreign_entry', [False, True])
def test_history_handles_custom_folder_and_retains_unexpected_contents(runner, tmp_path, foreign_entry):
    source = tmp_path/'source.csv'
    write_source(source, [{'ID':'001', 'Text':'Äpfel'}], columns=['ID','Text'])
    runner.scenario['steps'] = [import_step(source, ident='source', columns=['ID','Text']),
                               export_step(columns=['ID','Text'], output_subdirectory='Metadaten')]
    result = runner.run()
    assert result['status'] == 'success', result.get('error')
    folder = Path(result['result_files'][0]);assert folder.name == 'Metadaten'
    assert result['steps'][-1]['created_result_directory'] is True
    if foreign_entry:
        (folder/'foreign.txt').write_bytes(b'keep me')
    report = runner.repository.delete_run(runner.scenario_id, 'safe')
    assert source.exists()
    if foreign_entry:
        assert folder.exists() and (folder/'foreign.txt').read_bytes() == b'keep me'
        assert str(folder) in report['retained_export_directories']
    else:
        assert not folder.exists() and str(folder) in report['deleted_result_files']


def test_task_card_shows_configured_relative_path():
    assert task_output_values('csv_row_export', {'output_subdirectory':'Metadaten_{datetime}_2'})[-1] == r'CSV-Dateien: results\Metadaten_{datetime}_2'
