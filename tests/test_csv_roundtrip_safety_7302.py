"""CSV без самовольного экранирования и без доступа к чужим результатам."""
from __future__ import annotations

import copy
import csv
import io
import itertools
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pandas as pd
import pytest

from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.runner import ScenarioRunner
from app.csv_schema import detect_csv_columns
from app.core.scenario_analysis import analyze_scenario, planned_csv_outputs
from app.core.resources import OutputResourceRegistry, GLOBAL_OUTPUT_RESOURCE_REGISTRY, ResourceConflictError
from app.core.output_directories import publish_new_directory
from app.tasks.csv_row_export_runtime import csv_row_writer

DELIMITERS = [('semicolon', ';'), ('comma', ','), ('tab', '\t'), ('pipe', '|'), ('custom', '^')]
COLUMNS = ['ID', 'Text', 'Leer', 'Code']


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True); paths.logs_dir.mkdir(parents=True)
    scenario = {'id': 'safe', 'name': 'Safe CSV', 'steps': [], 'options': {}}
    r = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='safe', output_stamp='20261017_020000')
    try:
        yield r
    finally:
        r.close()


def export_step(ident='export', source='source', columns=COLUMNS, **settings):
    return {'id': ident, 'name': ident, 'type': 'csv_row_export', 'inputs': {'source': source},
            'output': ident, 'settings': {'filename_column': 'ID', 'selected_columns': list(columns),
            'selected_columns_order': list(columns), 'delimiter_mode': 'semicolon',
            'quote_character': '"', 'duplicate_names': 'number', **settings}}


def import_step(path, delimiter=';', quote='"', ident='imported', columns=COLUMNS):
    return {'id': ident, 'name': ident, 'type': 'csv_load', 'inputs': {}, 'output': ident,
            'settings': {'file': str(path), 'encoding': 'utf-8-sig', 'delimiter': delimiter,
                         'quote_character': quote, 'header_mode': 'first_row',
                         'discovered_columns': list(columns), 'selected_columns': list(columns)}}


def write_source(path, rows, columns=COLUMNS):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f, delimiter=';', quotechar='"', quoting=csv.QUOTE_ALL)
        w.writerow(columns)
        w.writerows([[row[c] for c in columns] for row in rows])


def test_values(delimiter, quote):
    # pytest should not collect this helper as a test (flag below).
    texts = [r'C:\Scan\Äpfel.pdf', r'\\server\share\folder\file.pdf', 'ends\\',
             r'\literal\n\t', '"Zitat" und O\'Brien', '', '  Leerzeichen  ',
             'Grüße \u2013 Кириллица \u2013 日本語', 'N/A NULL NaN', '0000012345678901234567890']
    texts.append('a'+delimiter+'b' if quote else 'anderes Zeichen: '+next(d for _, d in DELIMITERS if d != delimiter))
    return [{'ID': f'F{i:02d}', 'Text': value, 'Leer': '', 'Code': '000123'} for i,value in enumerate(texts)]

test_values.__test__ = False


@pytest.mark.parametrize('mode,delimiter', DELIMITERS)
@pytest.mark.parametrize('quote', ['"', "'", ''])
@pytest.mark.parametrize('reader_kind', ['csv_load', 'csv_merge'])
def test_export_reimport_all_formats_exact_values(runner, tmp_path, mode, delimiter, quote, reader_kind):
    rows = test_values(delimiter, quote)
    source_file = tmp_path/'external.csv'; write_source(source_file, rows)
    original = source_file.read_bytes()
    runner.values['source'] = runner._csv_load(import_step(source_file))
    task = export_step(delimiter_mode=mode, custom_delimiter=delimiter, quote_character=quote)
    folder = runner._csv_row_export(task).result_file
    actual = []
    if reader_kind == 'csv_load':
        for i, row in enumerate(rows):
            file = folder/f'{row["ID"]}.csv'
            ref = runner._csv_load(import_step(file, delimiter, quote, ident=f'reload_{i}'))
            actual.extend(ref.head(100)[COLUMNS].to_dict('records'))
    else:
        settings = import_step(source_file, delimiter, quote)['settings']
        settings.pop('file'); settings.update(source_directory=str(folder), recursive=False, header_mode='each_file')
        ref = runner._csv_merge({'id': 'merged', 'type': 'csv_merge', 'name': 'merged', 'output': 'merged',
                                 'inputs': {}, 'settings': settings})
        actual = ref.head(100)[COLUMNS].to_dict('records')
    assert actual == rows
    assert source_file.read_bytes() == original
    for row in rows:
        file = folder/f'{row["ID"]}.csv'
        data = file.read_bytes(); assert data.startswith(b'\xef\xbb\xbf')
        text = data.decode('utf-8-sig'); assert text.count('\r\n') == 2
        kwargs = dict(delimiter=delimiter, quotechar=quote) if quote else dict(delimiter=delimiter, quoting=csv.QUOTE_NONE)
        assert list(csv.reader(io.StringIO(text), **kwargs)) == [COLUMNS, [row[c] for c in COLUMNS]]
        assert row['Text'].count('\\') == text.split('\r\n')[1].count('\\')


@pytest.mark.parametrize('mode,delimiter', DELIMITERS)
@pytest.mark.parametrize('quote', ['"', "'", ''])
def test_structure_detection_respects_literal_values(mode, delimiter, quote):
    rows = test_values(delimiter, quote)
    for row in rows:
        buffer = io.StringIO(); w = csv_row_writer(buffer, delimiter, quote)
        w.writerow(COLUMNS); w.writerow([row[c] for c in COLUMNS])
        columns, found_delimiter = detect_csv_columns(buffer.getvalue(), delimiter, 'first_row', quote)
        assert columns == COLUMNS
        assert found_delimiter == delimiter


@pytest.mark.parametrize('mode,delimiter', DELIMITERS)
@pytest.mark.parametrize('location', ['value', 'header'])
@pytest.mark.parametrize('preview', [False, True])
def test_no_quotes_ambiguous_fields_rejected_without_publishing(runner, mode, delimiter, location, preview):
    columns = ['ID', 'Text'+delimiter+'Details'] if location == 'header' else ['ID', 'Text']
    frame = pd.DataFrame([['A', 'OK'], ['B', 'wrong'+delimiter+'field']], columns=columns)
    runner.values['source'] = runner._store().from_frame(frame, 'source')
    runner.preview_mode = preview
    task = export_step(columns=columns, delimiter_mode=mode, custom_delimiter=delimiter, quote_character='')
    with pytest.raises(ValueError, match='Trennzeichen') as exc:
        runner._csv_row_export(task)
    assert ('Spaltenüberschrift' if location == 'header' else 'Datensatz 2') in str(exc.value)
    assert not list(runner.paths.data_dir.rglob('*.csv'))
    assert not list(runner.paths.data_dir.rglob('.rf_csv_export_*'))


@pytest.mark.parametrize('mode,delimiter', DELIMITERS)
def test_plain_backslashes_and_quotes_never_gain_escape_characters(mode, delimiter):
    buffer=io.StringIO(); writer=csv_row_writer(buffer,delimiter,'')
    value='C:\\Scan\\"Äpfel".pdf'
    writer.writerow(['A', value])
    assert buffer.getvalue() == 'A'+delimiter+value+'\r\n'


@pytest.mark.parametrize('duplicate', ['number', 'overwrite', 'abort'])
def test_existing_results_are_never_modified_in_any_duplicate_mode(runner, duplicate):
    old = runner.repository.results_dir(runner.scenario_id)/'CSV-Export_20261017_020000'
    old.mkdir(parents=True); (old/'A.csv').write_bytes(b'OLD')
    (old/'foreign.txt').write_bytes(b'FOREIGN')
    runner.values['source'] = runner._store().from_frame(pd.DataFrame({'ID':['A'], 'Text':['NEW']}),'src')
    out = runner._csv_row_export(export_step(columns=['ID','Text'], duplicate_names=duplicate)).result_file
    assert out.name == old.name+'_2'
    assert {p.name:p.read_bytes() for p in old.iterdir()} == {'A.csv':b'OLD','foreign.txt':b'FOREIGN'}
    assert [p.name for p in out.iterdir()] == ['A.csv']


@pytest.mark.parametrize('count', [2, 3, 8])
def test_multiple_exports_same_root_have_separate_folders_and_preflight_info(runner, tmp_path, count):
    source=tmp_path/'source.csv'; rows=test_values(';','"'); write_source(source,rows)
    scenario={'id':'safe','name':'many outputs','options':{},'steps':[import_step(source,ident='source')]+[
        export_step(ident=f'csv_{i}',duplicate_names='overwrite') for i in range(count)]}
    issues=analyze_scenario(scenario,results_dir=runner.repository.results_dir('safe'),paths=runner.paths,output_stamp=runner._run_output_stamp)
    assert not [x for x in issues if x.severity=='error'],issues
    assert len([x for x in issues if x.code=='csv_output_numbered']) == count-1
    runner.scenario=scenario
    result=runner.run(); assert result['status']=='success',result.get('error')
    names=[Path(p).name for p in result['result_files']]
    base='CSV-Export_'+runner._run_output_stamp
    assert names == [base]+[base+f'_{i}' for i in range(2,count+1)]
    assert all(len(list(Path(p).glob('*.csv'))) == len(rows) for p in result['result_files'])
    assert all(record['created_result_directory'] for record in result['steps'][1:])


@pytest.mark.parametrize('foreign_type', ['empty_directory', 'nonempty_directory', 'file', 'symlink'])
def test_atomic_publication_never_replaces_destination(runner,tmp_path,foreign_type):
    staged=tmp_path/'stage';staged.mkdir();(staged/'new.csv').write_text('NEW')
    dest=tmp_path/'foreign'
    if foreign_type.endswith('directory'):
        dest.mkdir()
        if foreign_type=='nonempty_directory':(dest/'old.csv').write_text('OLD')
    elif foreign_type=='file':dest.write_text('FOREIGN')
    else:
        victim=tmp_path/'victim';victim.mkdir();(victim/'old.csv').write_text('OLD')
        try:dest.symlink_to(victim,target_is_directory=True)
        except OSError:pytest.skip('Symlink privilege unavailable')
    with pytest.raises(OSError):publish_new_directory(staged,dest)
    assert (staged/'new.csv').read_text()=='NEW'
    assert not (dest/'new.csv').exists()


def test_collision_created_at_publication_leaves_foreign_folder_untouched(runner):
    runner.values['source']=runner._store().from_frame(pd.DataFrame({'ID':['A','B'],'Text':['1','2']}),'source')
    task=export_step(columns=['ID','Text'])
    original=publish_new_directory
    def occupied_late(staged,target):
        target.mkdir();(target/'foreign.txt').write_text('MUST STAY')
        return original(staged,target)
    with patch('app.tasks.csv_row_export_runtime.publish_new_directory',side_effect=occupied_late):
        with pytest.raises(FileExistsError):runner._csv_row_export(task)
    target=runner._planned_output_paths['export']
    assert [p.name for p in target.iterdir()]==['foreign.txt']
    assert (target/'foreign.txt').read_text()=='MUST STAY'
    assert not list(target.parent.glob('.rf_csv_export_*'))
    assert runner._csv_created_directory is False


def test_publication_permission_error_has_no_partial_result(runner):
    runner.values['source']=runner._store().from_frame(pd.DataFrame({'ID':['A','B'],'Text':['1','2']}),'source')
    with patch('app.tasks.csv_row_export_runtime.publish_new_directory',side_effect=PermissionError('locked')):
        with pytest.raises(PermissionError):runner._csv_row_export(export_step(columns=['ID','Text']))
    assert not list(runner.paths.data_dir.rglob('*.csv'))
    assert not list(runner.paths.data_dir.rglob('.rf_csv_export_*'))


def test_directory_registry_blocks_nested_writes_both_directions(tmp_path):
    registry=OutputResourceRegistry();folder=tmp_path/'out'
    registry.reserve('a',[folder],directory_paths=[folder])
    with pytest.raises(ResourceConflictError):registry.reserve('b',[folder/'sub/report.xlsx'])
    with pytest.raises(ResourceConflictError):registry.reserve('b',[folder.parent],directory_paths=[folder.parent])
    registry.release_owner('a')
    registry.reserve('b',[folder/'report.xlsx'])
    with pytest.raises(ResourceConflictError):registry.reserve('a',[folder],directory_paths=[folder])


def test_excel_cannot_write_inside_another_task_csv_directory(runner):
    first=export_step('one',columns=['ID','Text'])
    first_folder=runner.repository.results_dir('safe')/('CSV-Export_'+runner._run_output_stamp)
    other={'id':'two','name':'two','type':'excel_export','inputs':{'source':'source'},
           'settings':{'output_file_name':str(first_folder/'bad.xlsx')}}
    runner.scenario={'id':'safe','name':'overlap','steps':[first,other]}
    with pytest.raises(ValueError,match='überschneiden|CSV-Ausgabeordner'):
        runner._plan_and_reserve_outputs()
    assert not first_folder.exists()


def test_old_csv_task_destination_is_ignored_and_sibling_exports_are_isolated(runner, tmp_path):
    foreign=tmp_path/'foreign';foreign.mkdir()
    (foreign/'old.csv').write_bytes(b'OLD')
    first=export_step('one', columns=['ID','Text'],destination_directory=str(foreign))
    second=export_step('two', columns=['ID','Text'],destination_directory=str(foreign))
    runner.scenario={'id':'safe','name':'old outputs','steps':[first,second]}
    root=runner.repository.results_dir(runner.scenario_id)
    plans=planned_csv_outputs(runner.scenario, root, paths=runner.paths, output_stamp=runner._run_output_stamp)
    assert len(plans)==2
    assert all(target.parent==root for _step,target,_proposed in plans)
    assert plans[0][1].name=='CSV-Export_'+runner._run_output_stamp
    assert plans[1][1].name=='CSV-Export_'+runner._run_output_stamp+'_2'
    runner.values['source']=runner._store().from_frame(pd.DataFrame({'ID':['A'],'Text':['neu']}),'source')
    runner._plan_and_reserve_outputs()
    first_out=runner._csv_row_export(first).result_file
    second_out=runner._csv_row_export(second).result_file
    assert {first_out,second_out} == {plans[0][1],plans[1][1]}
    assert (foreign/'old.csv').read_bytes() == b'OLD'
    assert sorted(p.name for p in foreign.iterdir()) == ['old.csv']


def test_legacy_destination_is_not_a_portable_setting():
    from app.portable_paths import map_scenario_paths, scenario_path_values
    from app.task_catalog import STEP_TEMPLATES
    scenario={'steps':[export_step('legacy',destination_directory=r'C:\OldRoot\exports')]}
    assert 'destination_directory' not in STEP_TEMPLATES['csv_row_export']
    assert list(scenario_path_values(scenario)) == []
    def no_output_path_rewrite(*_args,**_kwargs):
        raise AssertionError('CSV export paths must never be remapped')
    # The legacy key is ignored, not migrated into the current scenario's result folder.
    assert map_scenario_paths(scenario,no_output_path_rewrite)==scenario


def test_concurrent_directory_publish_has_exactly_one_winner(tmp_path):
    stages=[]
    for i in range(6):
        path=tmp_path/f'stage{i}';path.mkdir();(path/f'{i}.csv').write_text(str(i));stages.append(path)
    target=tmp_path/'target'
    def attempt(stage):
        try:publish_new_directory(stage,target);return True
        except FileExistsError:return False
    with ThreadPoolExecutor(max_workers=6) as pool:results=list(pool.map(attempt,stages))
    assert results.count(True)==1
    assert len(list(target.iterdir()))==1
    assert sum(p.exists() for p in stages)==5


@pytest.mark.parametrize('quote', ['"', "'", ''])
def test_explicit_all_empty_csv_record_is_not_dropped(runner,quote):
    runner.values['source']=runner._store().from_frame(pd.DataFrame({'ID':['A'],'X':[''],'Y':['']}),'source')
    out=runner._csv_row_export(export_step(columns=['X','Y'],quote_character=quote)).result_file/'A.csv'
    value=runner._csv_load(import_step(out,quote=quote,columns=['X','Y']))
    assert value.head(10)[['X','Y']].to_dict('records')==[{'X':'','Y':''}]
