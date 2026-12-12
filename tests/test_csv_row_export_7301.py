"""CSV rows: fixed header/data pair, BOM, safe naming, preview and conflict modes."""
from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.tasks.csv_row_export_runtime import csv_row_export_options, safe_csv_basename


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {'id': 'csv_rows_7301', 'name': 'CSV Row Test', 'steps': [], 'options': {}}
    value = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='test_7301', output_stamp='20261016_180500')
    try:
        yield value
    finally:
        value.close()


def prepare(runner, names, columns=None, mode='number', **kwargs):
    ref = runner._store().from_frame(pd.DataFrame(names), 'data_csv')
    runner.values['source'] = ref
    opts = {
        'selected_columns': columns or ['ID', 'Text'],
        'selected_columns_order': columns or ['ID', 'Text'],
        'filename_column': 'ID',
        'duplicate_names': mode,
        'delimiter_mode': 'semicolon',
        'custom_delimiter': '',
        'quote_character': '"',
        'destination_directory': '',
    }
    opts.update(kwargs)
    step = {'id': 'export_1', 'type': 'csv_row_export', 'name': 'CSV export', 'output': 'exported',
            'inputs': {'source': 'source'}, 'settings': opts}
    return ref, step


def read_csv(path, *, delimiter=';', quotechar='"'):
    data = path.read_bytes()
    assert data.startswith(b'\xef\xbb\xbf')
    text = data.decode('utf-8-sig')
    assert text.count('\r\n') == 2
    assert not text.endswith('\r\n\r\n')
    return list(csv.reader(text.splitlines(), delimiter=delimiter, quotechar=quotechar))


def test_default_bom_one_header_one_record_and_umlauts(runner):
    ref,step=prepare(runner, {'ID':['A001','A002'], 'Text':['Äpfel; "Öl"', 'Grüße und ß']})
    outcome=runner._csv_row_export(step)
    assert outcome.value.table_name == ref.table_name
    folder=outcome.result_file
    assert folder.name=='CSV-Export_20261016_180500'
    assert sorted(p.name for p in folder.iterdir()) == ['A001.csv','A002.csv']
    assert read_csv(folder/'A001.csv') == [['ID','Text'],['A001','Äpfel; "Öl"']]
    assert read_csv(folder/'A002.csv') == [['ID','Text'],['A002','Grüße und ß']]
    assert '""Öl""' in (folder/'A001.csv').read_text(encoding='utf-8-sig')


def test_duplicate_numbers_and_both_sanitized_names(runner):
    _,step=prepare(runner, {'ID':['F1','F1','F1_2','F1'], 'Text':['1','2','3','4']})
    folder=runner._csv_row_export(step).result_file
    assert sorted(p.name for p in folder.iterdir())==['F1.csv','F1_2.csv','F1_2_2.csv','F1_3.csv']
    assert read_csv(folder/'F1_3.csv')[1][1]=='4'


def test_abort_duplicate_does_not_create_target(runner):
    _,step=prepare(runner, {'ID':['F1','F1'], 'Text':['1','2']}, mode='abort')
    with pytest.raises(FileExistsError,match='Doppelter Dateiname'):
        runner._csv_row_export(step)
    assert not (runner.repository.results_dir(runner.scenario_id)/'CSV-Export_20261016_180500').exists()


def test_overwrite_replaces_entire_csv_not_append(runner):
    _,step=prepare(runner, {'ID':['F1','F1'], 'Text':['1','letzte Zeile']}, mode='overwrite')
    folder=runner._csv_row_export(step).result_file
    assert [p.name for p in folder.iterdir()]==['F1.csv']
    assert read_csv(folder/'F1.csv')==[['ID','Text'],['F1','letzte Zeile']]
    runner.values['source']=runner._store().from_frame(pd.DataFrame({'ID':['F1'], 'Text':['neuer Text']}),'data2')
    new_folder = runner._csv_row_export(step).result_file
    assert new_folder.name == folder.name + '_2'
    assert read_csv(folder/'F1.csv')==[['ID','Text'],['F1','letzte Zeile']]
    assert read_csv(new_folder/'F1.csv')==[['ID','Text'],['F1','neuer Text']]


def test_existing_files_number_without_overwriting(runner):
    _,step=prepare(runner, {'ID':['A'], 'Text':['neu']})
    target=runner.repository.results_dir(runner.scenario_id)/'CSV-Export_20261016_180500'
    target.mkdir(parents=True,exist_ok=True)
    (target/'A.csv').write_text('ALT',encoding='utf-8')
    new_folder = runner._csv_row_export(step).result_file
    assert (target/'A.csv').read_text(encoding='utf-8')=='ALT'
    assert new_folder.name == target.name + '_2'
    assert read_csv(new_folder/'A.csv')==[['ID','Text'],['A','neu']]


def test_abort_existing_file_leaves_original_untouched(runner):
    _,step=prepare(runner, {'ID':['A'], 'Text':['neu']},mode='abort')
    target=runner.repository.results_dir(runner.scenario_id)/'CSV-Export_20261016_180500'
    target.mkdir(parents=True,exist_ok=True)
    (target/'A.csv').write_text('ALT',encoding='utf-8')
    new_folder = runner._csv_row_export(step).result_file
    assert new_folder.name == target.name + '_2'
    assert (target/'A.csv').read_text(encoding='utf-8')=='ALT'
    assert read_csv(new_folder/'A.csv')==[['ID','Text'],['A','neu']]


def test_newlines_are_single_line_and_logged(runner):
    _,step=prepare(runner, {'ID':['A'], 'Text':['Zeile1\r\nZeile2\u2028Zeile3\x85Vier']})
    output=runner._csv_row_export(step)
    assert read_csv(output.result_file/'A.csv')==[['ID','Text'],['A','Zeile1 Zeile2 Zeile3 Vier']]
    assert any('Zeilenumbrüche' in w for w in runner.warnings)


def test_filename_column_line_break_is_reported_even_when_not_exported(runner):
    _, step = prepare(runner, {'ID': ['Datei\r\nA'], 'Text': ['Eintrag'], 'Extra': ['E']},
                      columns=['Text'])
    result = runner._csv_row_export(step)
    assert read_csv(result.result_file / 'Datei A.csv') == [['Text'], ['Eintrag']]
    assert any('Zeilenumbrüche' in item for item in runner.warnings)


def test_columns_order_and_filename_column_need_not_be_exported(runner):
    _,step=prepare(runner, {'ID':['A'], 'Text':['T'], 'Tag':['X']},columns=['Tag','Text'])
    folder=runner._csv_row_export(step).result_file
    assert read_csv(folder/'A.csv')==[['Tag','Text'],['X','T']]


def test_preview_creates_no_files_and_shows_names(runner):
    runner.preview_mode=True
    _,step=prepare(runner, {'ID':['A','B'], 'Text':['T','U']})
    result=runner._csv_row_export(step)
    assert result.result_file is None
    assert result.value['_Service.CSV-Dateiname'].tolist()==['A.csv','B.csv']
    assert not (runner.repository.results_dir(runner.scenario_id)/'CSV-Export_20261016_180500').exists()


def test_invalid_filenames_and_dangerous_path_parts(runner):
    assert safe_csv_basename('CON')=='_CON'
    assert safe_csv_basename('../some\\name')=='.._some_name'
    with pytest.raises(ValueError): safe_csv_basename('')
    with pytest.raises(ValueError): safe_csv_basename('   ') 


def test_custom_quote_and_delimiter(runner):
    _,step=prepare(runner, {'ID':['A'], 'Text':["O'Brien|AB"]}, delimiter_mode='custom', custom_delimiter='|', quote_character="'")
    folder=runner._csv_row_export(step).result_file
    assert read_csv(folder/'A.csv',delimiter='|',quotechar="'")==[['ID','Text'],['A',"O'Brien|AB"]]
    assert "O''Brien" in (folder/'A.csv').read_text(encoding='utf-8-sig')


def test_settings_reject_missing_columns_and_invalid_delimiter(runner):
    for settings in ({'selected_columns':['X'],'filename_column':'A','delimiter_mode':'custom','custom_delimiter':''},
                     {'selected_columns':['X'],'filename_column':'A','delimiter_mode':'semicolon','quote_character':';'}):
        with pytest.raises(ValueError): csv_row_export_options(settings)


def test_full_scenario_csv_is_legal_final_step(runner,tmp_path):
    csv_in=tmp_path/'source.csv'
    csv_in.write_text('ID;Text\n1;München\n2;Köln\n',encoding='utf-8')
    scenario={'id':runner.scenario_id,'name':'CSV Scenario','options':{},'steps':[
        {'id':'1','name':'Import','type':'csv_load','inputs':{},'output':'imported',
         'settings': {'file':str(csv_in),'delimiter':';','quote_character':'"','encoding':'utf-8-sig',
                      'header_mode':'first_row','discovered_columns':['ID','Text'],'selected_columns':['ID','Text']}},
        {'id':'2','name':'CSV rows','type':'csv_row_export','inputs':{'source':'imported'}, 'output':'result',
         'settings':{'filename_column':'ID','selected_columns':['ID','Text'],'selected_columns_order':['ID','Text'],
                     'duplicate_names':'number','delimiter_mode':'semicolon','quote_character':'"'}}
    ]}
    assert runner.validate(scenario)==[]
    new_runner=ScenarioRunner(runner.repository, runner.paths, scenario, run_id='endtoend_7301',output_stamp='20261016_181000')
    try:
        result=new_runner.run()
        assert result['status'] in {'success','warning'}, result.get('error')
        folder=Path(result['result_files'][-1]); assert folder.is_dir()
        assert read_csv(folder/'1.csv')==[['ID','Text'],['1','München']]
        assert read_csv(folder/'2.csv')==[['ID','Text'],['2','Köln']]
    finally:
        new_runner.close()


def test_no_columns_selected_is_rejected():
    with pytest.raises(ValueError, match='Mindestens eine'):
        csv_row_export_options({'filename_column':'ID', 'selected_columns': [],
                                'selected_columns_order':['ID','Text']})


def test_history_deletion_removes_only_owned_csv_directory(runner, tmp_path):
    source = tmp_path/'input.csv'
    source.write_text('ID;Text\nA;Äpfel\n',encoding='utf-8')
    scenario={'id':runner.scenario_id, 'name':'CSV history', 'options':{}, 'steps':[
        {'id':'1','name':'Import','type':'csv_load','inputs':{},'output':'src',
         'settings':{'file':str(source),'delimiter':';','encoding':'utf-8-sig','quote_character':'"',
                     'header_mode':'first_row','discovered_columns':['ID','Text'],'selected_columns':['ID','Text']}},
        {'id':'2','name':'Rows','type':'csv_row_export','inputs':{'source':'src'},'output':'exported',
         'settings':{'filename_column':'ID','selected_columns':['ID','Text'],
                     'selected_columns_order':['ID','Text'],'delimiter_mode':'semicolon',
                     'quote_character':'"', 'duplicate_names':'number'}}]}
    the_run = ScenarioRunner(runner.repository, runner.paths, scenario,
                             run_id='csv_history_7301',output_stamp='20261016_193000')
    try:
        result=the_run.run()
        assert result['status'] in {'success','warning'}, result.get('error')
        assert result['steps'][-1]['created_result_directory'] is True
        folder=Path(result['result_files'][-1]); assert folder.exists()
        report=runner.repository.delete_run(runner.scenario_id, 'csv_history_7301')
        assert str(folder) in report['deleted_result_files']
        assert not folder.exists()
        assert source.exists()
    finally:
        the_run.close()
