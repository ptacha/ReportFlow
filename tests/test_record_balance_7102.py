"""Datensatzbilanz, including multi-Excel chains and independent row lineage."""
from __future__ import annotations

import copy
from pathlib import Path

from app.core.execution import StepOutcome
from app.disk_table import quote_identifier
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def env(tmp_path: Path, steps: list[dict], suffix: str = "run"):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {'id': f'balance_{suffix}', 'name': 'Mehrfachbilanz', 'options': {}, 'steps': steps}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id=f'balance_{suffix}')


def csv(name: str, path: Path, cols: list[str]):
    settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    settings.update(file=str(path), delimiter=';', discovered_columns=cols, selected_columns=cols)
    return {'id': name, 'name': name, 'type': 'csv_load', 'output': name, 'inputs': {}, 'settings': settings, 'schema': cols}


def excel(name: str, path: Path, inputs: dict[str, str], sheets: list[tuple[str, str, list[str]]]):
    settings = copy.deepcopy(STEP_TEMPLATES['excel_export'])
    settings.update(output_file_name=str(path), overwrite=True, include_run_info=False,
                    sheets=[{'input': role, 'sheet_name': label, 'selected_columns': cols, 'rename_columns': {}}
                            for role, label, cols in sheets])
    return {'id': name, 'name': name, 'type': 'excel_export', 'output': name, 'inputs': inputs,
            'settings': settings, 'schema': sheets[0][2]}


def test_two_exports_reimport_filter_dedup_and_sort(tmp_path):
    path = tmp_path / 'source.csv'
    path.write_text('ID;Value\nA;10\nA;20\nB;30\nC;40\n', encoding='utf-8')
    first = tmp_path / 'first.xlsx'
    second = tmp_path / 'second.xlsx'
    load = copy.deepcopy(STEP_TEMPLATES['excel_load'])
    load.update(file=str(first), sheet='Blatt', discovered_columns=['ID', 'Value'], add_source_sheet_column=False)
    steps = [
        csv('src', path, ['ID', 'Value']),
        {'id': 'filter', 'name': 'Filter', 'type': 'filter_rows', 'inputs': {'source': 'src'},
         'output': 'filtered', 'schema': ['ID', 'Value'], 'settings': {'conditions': [
             {'column': 'ID', 'operator': 'not_equals', 'value': 'C'}]}},
        excel('export1', first, {'source': 'filtered'}, [('source', 'Blatt', ['ID', 'Value'])]),
        {'id': 'reload', 'name': 'Erneut einlesen', 'type': 'excel_load', 'inputs': {},
         'output': 'reloaded', 'schema': ['ID', 'Value'], 'settings': load},
        {'id': 'dedup', 'name': 'Duplikate', 'type': 'deduplicate', 'output': 'deduped',
         'inputs': {'source': 'reloaded'}, 'schema': ['ID', 'Value'],
         'settings': {'deduplication': {'columns_mode': 'selected', 'columns': ['ID'],
                                      'keep': 'last', 'case_sensitive': True}}},
        {'id': 'sort', 'name': 'Sortierung', 'type': 'sort_rows', 'output': 'sorted',
         'inputs': {'source': 'deduped'}, 'schema': ['ID', 'Value'],
         'settings': {'columns': [{'column': 'ID', 'ascending': False}]}},
        excel('export2', second, {'source': 'sorted'}, [('source', 'Fertig', ['ID', 'Value'])]),
    ]
    runner = env(tmp_path, steps)
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        balance = run['datensatzbilanz']
        assert balance['status'] == 'OK', balance
        a, b = balance['exports']
        assert (a['source_rows'], a['included'], a['excluded'], a['rows']) == (4, 3, 1, 3)
        assert (b['source_rows'], b['included'], b['excluded'], b['rows']) == (4, 2, 1, 2)
        assert a['excluded_reasons'] == {'Filterung': 1}
        assert b['excluded_reasons'] == {'Duplikate': 1}
        assert [e['status'] for e in balance['exports']] == ['OK', 'OK']
        assert not any('✅' in message or '⚠' in message or '❌' in message for message in run['log'])
        assert 'Gesamtbilanz: OK' in run['log'][-1]
    finally:
        runner.close()


def test_three_exports_join_expansion_and_consolidation(tmp_path):
    file1 = tmp_path / 'left.csv'
    file2 = tmp_path / 'right.csv'
    file1.write_text('ID;LeftVal\nA;X\nB;Y\n', encoding='utf-8')
    file2.write_text('ID;RightVal\nA;T1\nA;T2\nB;T3\nZ;T4\n', encoding='utf-8')
    joined = {'id': 'join', 'type': 'data_join', 'name': 'JOIN', 'output': 'joined',
              'inputs': {'left': 'left', 'right': 'right'}, 'schema': ['ID', 'LeftVal', 'ID_right', 'RightVal'],
              'settings': {'keys': [{'left_column': 'ID', 'right_column': 'ID'}],
                           'join_type': 'left', 'multiple_matches': 'expand'}}
    consolidated = {'id': 'consolidated', 'type': 'multi_source_consolidate',
                    'name': 'Konsolidierung', 'output': 'consolidated',
                    'inputs': {'source_1': 'joined_unique', 'source_2': 'right_unique'},
                    'settings': {'keys': [{'source_1': 'ID', 'source_2': 'ID'}],
                                 'key_scope': 'all',
                                 'key_transformation': 'trim', 'value_conflict': 'first'},
                    'schema': ['ID', 'LeftVal', 'RightVal']}
    appended = {'id': 'append', 'name': 'Untereinander', 'type': 'append_tables',
                'output': 'appended', 'inputs': {'source_1': 'left', 'source_2': 'right'},
                'settings': {'column_structure_mode': 'flexible', 'empty_table_action': 'skip'},
                'schema': ['ID', 'LeftVal', 'RightVal']}
    steps = [csv('left', file1, ['ID', 'LeftVal']),
             csv('right', file2, ['ID', 'RightVal']),
             excel('ex1', tmp_path / 'one.xlsx', {'source': 'left'}, [('source','Original',['ID','LeftVal'])]),
             joined,
             excel('ex2', tmp_path / 'two.xlsx', {'source': 'joined'}, [('source','Verknuepft',['ID','LeftVal','RightVal'])]),
             {'id': 'dedup_joined', 'name': 'Bereinigung JOIN', 'type': 'deduplicate',
              'output': 'joined_unique', 'inputs': {'source': 'joined'},
              'settings': {'deduplication': {'columns_mode': 'selected', 'columns': ['ID'], 'keep': 'first'}}},
             {'id': 'dedup_right', 'name': 'Bereinigung Rechts', 'type': 'deduplicate',
              'output': 'right_unique', 'inputs': {'source': 'right'},
              'settings': {'deduplication': {'columns_mode': 'selected', 'columns': ['ID'], 'keep': 'first'}}},
             consolidated,
             appended,
             excel('ex3', tmp_path / 'three.xlsx', {'source': 'consolidated', 'sheet_2':'appended'},
                   [('source', 'Konsolidiert', ['ID','LeftVal','RightVal']),
                    ('sheet_2','Angehangen',['ID','LeftVal','RightVal'])])]
    runner = env(tmp_path, steps, 'multiple')
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        balance = run['datensatzbilanz']
        assert balance['status'] == 'OK', balance
        assert len(balance['exports']) == 3
        assert [e['rows'] for e in balance['exports']] == [2, 3, 9]
        assert [e['source_rows'] for e in balance['exports']] == [2, 6, 6]
        assert [e['included'] for e in balance['exports']] == [2, 5, 6]
        assert balance['exports'][1]['excluded'] == 1  # right-only Z not selected by LEFT JOIN
        assert balance['exports'][2]['excluded'] == 0
    finally:
        runner.close()


def test_missing_row_is_reported_with_source_and_line(tmp_path, monkeypatch):
    src = tmp_path / 'source.csv'
    src.write_text('ID\nA\nB\nC\n', encoding='utf-8')
    steps = [csv('src', src, ['ID']),
             {'id': 'sort', 'name': 'Beschaedigte Sortierung', 'type': 'sort_rows',
              'output': 'sorted', 'inputs': {'source': 'src'},
              'settings': {'columns': [{'column': 'ID', 'ascending': True}]}, 'schema': ['ID']},
             excel('export', tmp_path / 'broken.xlsx', {'source': 'sorted'}, [('source','Daten',['ID'])])]
    original = ScenarioRunner._sort_rows

    def missing_last_row(self, step):
        if step['id'] != 'sort':
            return original(self, step)
        ref = self._table_ref(step)
        return self._store().create_as_select('wrong',
             f'SELECT * FROM {quote_identifier(ref.table_name)} WHERE rowid != 2',
             logical_columns=list(ref.columns))
    monkeypatch.setattr(ScenarioRunner, '_sort_rows', missing_last_row)
    runner = env(tmp_path, steps, 'missing')
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        assert run['datensatzbilanz']['status'] == 'FEHLER', run['datensatzbilanz']
        report = run['datensatzbilanz']['exports'][0]
        assert report['unexplained'] == 1
        assert any('source.csv' in entry and 'Zeile 3' in entry
                   for issue in report['issues'] for entry in issue['examples'])
    finally:
        runner.close()

import pytest


@pytest.mark.parametrize('mode,multiple,expected', [
    ('left', 'expand', (4, 5, 1)),
    ('inner', 'expand', (2, 3, 3)),
    ('right', 'expand', (3, 4, 2)),
    ('outer', 'expand', (5, 6, 0)),
    ('left', 'first', (3, 4, 2)),
    ('inner', 'last', (1, 2, 4)),
    ('right', 'first', (2, 3, 3)),
    ('outer', 'last', (4, 5, 1)),
])
def test_join_modes_each_have_separate_excel_balance(tmp_path, mode, multiple, expected):
    left = tmp_path / 'l.csv'
    right = tmp_path / 'r.csv'
    left.write_text('ID;L\nA;L1\nB;L2\nU;L3\n', encoding='utf-8')
    right.write_text('ID;R\nA;R1\nA;R2\nC;R3\n', encoding='utf-8')
    steps = [csv('l', left, ['ID', 'L']), csv('r', right, ['ID', 'R']),
        excel('raw', tmp_path / 'raw.xlsx', {'source': 'l'}, [('source', 'Left', ['ID','L'])]),
        {'id':'j', 'name':'Join', 'type':'data_join', 'output':'joined',
         'inputs':{'left':'l','right':'r'}, 'schema':['ID','L','ID_right','R'],
         'settings':{'keys':[{'left_column':'ID','right_column':'ID'}],
                     'join_type':mode,'multiple_matches':multiple}},
        excel('joined_excel', tmp_path / 'joined.xlsx', {'source':'joined'},
              [('source','Join',['ID','L','R'])])]
    runner = env(tmp_path, steps, f'join_{mode}_{multiple}')
    try:
        run = runner.run()
        assert run['status'] in ('success','warning'), run.get('error')
        audit = run['datensatzbilanz']
        assert audit['status'] == 'OK', audit
        a,b = audit['exports']
        assert (a['source_rows'],a['included'],a['excluded'],a['rows']) == (3,3,0,3)
        assert (b['source_rows'],b['included'],b['excluded'],b['rows']) == (6,expected[1],expected[2],expected[0])
        assert b['unexplained'] == 0
    finally:
        runner.close()


@pytest.mark.parametrize('scope,action,expected', [
    ('all','first',(3,4,1)),
    ('common','first',(1,2,3)),
    ('common','last',(1,2,3)),
])
def test_consolidation_common_and_duplicates_balance(tmp_path, scope, action, expected):
    left = tmp_path / 'l.csv'
    right = tmp_path / 'r.csv'
    left.write_text('ID;L\nA;L1\nA;L2\nB;L3\n', encoding='utf-8')
    right.write_text('ID;R\nA;R1\nC;R2\n', encoding='utf-8')
    steps = [csv('l', left, ['ID','L']), csv('r', right, ['ID','R']),
       {'id': 'dedup', 'name': 'Bereinigung', 'type': 'deduplicate',
        'output': 'unique_l', 'inputs': {'source': 'l'},
        'settings': {'deduplication': {'columns_mode': 'selected', 'columns': ['ID'], 'keep': action}}},
       {'id':'cons','name':'Konsolidierung','type':'multi_source_consolidate','output':'consolidated',
        'inputs':{'source_1':'unique_l','source_2':'r'}, 'schema':['ID','L','R'],
        'settings':{'keys':[{'source_1':'ID','source_2':'ID'}],
                    'key_scope':scope,'key_transformations':['trim'],'value_conflict':'first'}},
       excel('save', tmp_path / 'result.xlsx', {'source':'consolidated'},
             [('source','Result',['ID','L','R'])])]
    runner=env(tmp_path,steps,f'cons_{scope}_{action}')
    try:
        run=runner.run()
        assert run['status'] in ('success','warning'),run.get('error')
        report=run['datensatzbilanz']['exports'][0]
        assert run['datensatzbilanz']['status']=='OK',run['datensatzbilanz']
        assert (report['rows'],report['included'],report['excluded']) == expected,report
        assert report['source_rows']==5
    finally:
        runner.close()


@pytest.mark.parametrize('export_errors,expected', [
    (False,(2,2,2)),
    (True,(4,4,0)),
])
def test_separated_type_conversion_has_proved_exclusions_and_correct_excel_columns(tmp_path, export_errors, expected):
    from openpyxl import load_workbook
    source=tmp_path/'source.csv'
    source.write_text('ID;Price\nA;10\nB;oops\nC;20\nD;broken\n',encoding='utf-8')
    conversion={'id':'conv','name':'Typumwandlung','type':'convert_data_type',
        'inputs':{'source':'src'},'output':'valid', 'schema':['ID','Price'],
        'settings':{'rules':[{'column':'Price','operations':['to_integer']}],
                    'conversion_error_mode':'separate','conversion_error_output':'errors'}}
    path=tmp_path/'clean.xlsx'
    sheet_defs=[('source','Gueltig',['ID','Price'])]
    inputs={'source':'valid'}
    if export_errors:
        inputs['sheet_2']='errors'
        sheet_defs.append(('sheet_2','Fehler',['ID','Price']))
    steps=[csv('src',source,['ID','Price']),conversion,excel('save',path,inputs,sheet_defs)]
    runner=env(tmp_path,steps, f'conversion_{export_errors}')
    try:
        run=runner.run()
        assert run['status'] in ('success','warning'),run.get('error')
        audit=run['datensatzbilanz']
        assert audit['status']=='OK',audit
        report=audit['exports'][0]
        assert (report['rows'],report['included'],report['excluded']) == expected,report
        if not export_errors:
            assert report['excluded_reasons']=={'Fehlerhafte Typkonvertierung':2}
        wb = load_workbook(path, read_only=True)
        try:
            for sheet in wb:
                headers = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
                assert not any(str(header).startswith('__ReportFlow_') for header in headers)
                assert headers == ['ID', 'Price']
        finally:
            wb.close()
    finally:
        runner.close()


def test_export_reimport_with_multiple_sheets_and_later_third_export(tmp_path):
    left=tmp_path/'left.csv'
    right=tmp_path/'right.csv'
    left.write_text('ID;Value\nA;1\nB;2\n', encoding='utf-8')
    right.write_text('ID;Value\nC;3\nD;4\nE;5\n', encoding='utf-8')
    first=tmp_path/'intermediate.xlsx'
    load_settings=copy.deepcopy(STEP_TEMPLATES['excel_load'])
    load_settings.update(file=str(first),sheet='B',discovered_columns=['ID','Value'])
    steps=[csv('l',left,['ID','Value']),csv('r',right,['ID','Value']),
      excel('save1', first, {'source':'l','sheet_2':'r'},
            [('source','A',['ID','Value']),('sheet_2','B',['ID','Value'])]),
      {'id':'reload','name':'Zwischenbericht','type':'excel_load','output':'reloaded',
       'schema':['ID','Value'],'inputs':{},'settings':load_settings},
      excel('save2',tmp_path/'two.xlsx',{'source':'reloaded'},[('source','Reloaded',['ID','Value'])]),
      {'id':'filter','name':'Filtern','type':'filter_rows','output':'filtered',
       'schema':['ID','Value'],'inputs':{'source':'reloaded'},
       'settings':{'conditions':[{'column':'ID','operator':'not_equals','value':'E'}]}},
      excel('save3',tmp_path/'three.xlsx',{'source':'filtered'},[('source','Filtered',['ID','Value'])])]
    runner=env(tmp_path,steps,'sheets_reload')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        audit=run['datensatzbilanz']
        assert audit['status']=='OK',audit
        assert [(r['source_rows'],r['included'],r['excluded'],r['rows']) for r in audit['exports']] == [
            (5,5,0,5),(3,3,0,3),(3,2,1,2)]
    finally:
        runner.close()


def test_unexpected_duplicate_created_by_identity_task_is_reported(tmp_path,monkeypatch):
    source=tmp_path/'src.csv'
    source.write_text('ID\nA\nB\n', encoding='utf-8')
    steps=[csv('src',source,['ID']),{'id':'sort','name':'Sort','type':'sort_rows',
          'output':'sorted','inputs':{'source':'src'},
          'settings':{'columns':[{'column':'ID','ascending':True}]},'schema':['ID']},
          excel('save',tmp_path/'result.xlsx',{'source':'sorted'},[('source','Daten',['ID'])])]
    original=ScenarioRunner._sort_rows
    def duplicate_rows(self,step):
        if step['id']!='sort':
            return original(self,step)
        source_ref=self._table_ref(step)
        table=quote_identifier(source_ref.table_name)
        return self._store().create_as_select('doubled',f'SELECT * FROM {table} UNION ALL SELECT * FROM {table} WHERE rowid=1',
                                               logical_columns=list(source_ref.columns))
    monkeypatch.setattr(ScenarioRunner,'_sort_rows',duplicate_rows)
    runner=env(tmp_path,steps,'duplicated')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        report=run['datensatzbilanz']['exports'][0]
        assert run['datensatzbilanz']['status']=='FEHLER',report
        assert report['included']==2 and report['rows']==3
        assert any('doppelt erzeugte' in issue['reason'] for issue in report['issues'])
    finally:
        runner.close()


def test_join_unmatched_extra_tables_can_be_exported_independently(tmp_path):
    left = tmp_path / 'left.csv'
    right = tmp_path / 'right.csv'
    left.write_text('ID;L\nA;L1\nB;L2\n', encoding='utf-8')
    right.write_text('ID;R\nA;R1\nZ;R2\n', encoding='utf-8')
    join={'id':'join','name':'Join','type':'data_join','output':'matches',
          'inputs':{'left':'left','right':'right'},'schema':['ID','L','ID_right','R'],
          'settings':{'keys':[{'left_column':'ID','right_column':'ID'}],
                      'join_type':'inner','multiple_matches':'expand',
                      'unmatched_output':'left_missing','right_unmatched_output':'right_missing'}}
    steps=[csv('left',left,['ID','L']),csv('right',right,['ID','R']),join,
       excel('out',tmp_path/'results.xlsx',
             {'source':'matches','sheet_2':'left_missing','sheet_3':'right_missing'},
             [('source','Treffer',['ID','L','R']),('sheet_2','OhneLinks',['ID','L']),
              ('sheet_3','OhneRechts',['ID','R'])])]
    runner=env(tmp_path,steps,'join_extra')
    try:
        run=runner.run()
        assert run['status'] in ('success','warning'),run.get('error')
        assert run['datensatzbilanz']['status']=='OK',run['datensatzbilanz']
        report=run['datensatzbilanz']['exports'][0]
        assert (report['source_rows'],report['included'],report['excluded'],report['rows']) == (4,4,0,3)
    finally:
        runner.close()


def test_only_second_checkpoint_reports_an_injected_loss(tmp_path, monkeypatch):
    src = tmp_path / 'src.csv'
    src.write_text('ID\nA\nB\nC\nD\n', encoding='utf-8')
    first = tmp_path / 'first.xlsx'
    load = copy.deepcopy(STEP_TEMPLATES['excel_load'])
    load.update(file=str(first), sheet='Original', discovered_columns=['ID'])
    steps = [csv('src', src, ['ID']),
             excel('one',first,{'source':'src'},[('source','Original',['ID'])]),
             {'id':'reload','name':'Reload','type':'excel_load','output':'loaded',
              'settings':load,'inputs':{},'schema':['ID']},
             {'id':'sort','name':'Sort','type':'sort_rows','inputs':{'source':'loaded'},
              'output':'sorted','settings':{'columns':[{'column':'ID','ascending':True}]},
              'schema':['ID']},
             excel('two',tmp_path/'second.xlsx',{'source':'sorted'},[('source','Result',['ID'])])]
    original = ScenarioRunner._sort_rows
    def lose_row(self, step):
        if step['id'] != 'sort':
            return original(self, step)
        source = self._table_ref(step)
        return self._store().create_as_select('lost',
                    f'SELECT * FROM {quote_identifier(source.table_name)} WHERE rowid != 3',
                    logical_columns=list(source.columns))
    monkeypatch.setattr(ScenarioRunner,'_sort_rows',lose_row)
    runner = env(tmp_path,steps,'second_loss')
    try:
        run = runner.run()
        assert run['status']=='success',run.get('error')
        a,b=run['datensatzbilanz']['exports']
        assert a['status']=='OK'
        assert b['status']=='FEHLER'
        assert (a['source_rows'],a['included'],a['unexplained'])==(4,4,0)
        assert (b['source_rows'],b['included'],b['unexplained'])==(4,3,1)
        assert any('src.csv' in item and 'Zeile 4' in item
                   for issue in b['issues'] for item in issue['examples'])
        assert 'Gesamtbilanz: FEHLER' in run['log'][-1]
    finally:
        runner.close()


def test_empty_output_is_all_intentionally_excluded(tmp_path):
    src=tmp_path/'src.csv'
    src.write_text('ID\nA\nB\nC\n',encoding='utf-8')
    steps=[csv('src',src,['ID']),
      {'id':'filter','name':'Filter','type':'filter_rows','output':'empty',
       'schema':['ID'],'inputs':{'source':'src'},
       'settings':{'conditions':[{'column':'ID','operator':'equals','value':'never'}]}},
      excel('save',tmp_path/'empty.xlsx',{'source':'empty'},[('source','None',['ID'])])]
    runner=env(tmp_path,steps,'empty')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        assert run['datensatzbilanz']['status']=='OK',run['datensatzbilanz']
        report=run['datensatzbilanz']['exports'][0]
        assert (report['source_rows'],report['included'],report['excluded'],report['rows'])==(3,0,3,0)
    finally:
        runner.close()


def test_modified_intermediate_excel_is_not_trusted_for_lineage(tmp_path,monkeypatch):
    from openpyxl import load_workbook
    source=tmp_path/'source.csv'
    source.write_text('ID\nA\nB\n', encoding='utf-8')
    interim=tmp_path/'mid.xlsx'
    load_settings=copy.deepcopy(STEP_TEMPLATES['excel_load'])
    load_settings.update(file=str(interim), sheet='Mid', discovered_columns=['ID'])
    steps=[csv('src',source,['ID']),
           excel('one',interim,{'source':'src'},[('source','Mid',['ID'])]),
           {'id':'reimport','type':'excel_load','name':'Erneut',
            'output':'reloaded','schema':['ID'],'inputs':{},'settings':load_settings},
           excel('two',tmp_path/'final.xlsx',{'source':'reloaded'},[('source','Result',['ID'])])]
    original=ScenarioRunner._excel_load
    def tamper(self,step):
        if step['id']=='reimport':
            wb=load_workbook(interim)
            wb['Mid']['A2']='ALTERED'
            wb.save(interim)
            wb.close()
        return original(self,step)
    monkeypatch.setattr(ScenarioRunner,'_excel_load',tamper)
    runner=env(tmp_path,steps,'tamper')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        a,b=run['datensatzbilanz']['exports']
        assert a['status']=='OK'
        assert b['status']=='UNVOLLSTAENDIG',b
        assert any('geändert' in issue['reason'] or 'geaendert' in issue['reason']
                   for issue in b['issues'])
    finally:
        runner.close()


def test_thousands_of_rows_multiple_exports_without_loss(tmp_path):
    total=3500
    source=tmp_path/'many.csv'
    with source.open('w',encoding='utf-8') as fp:
        fp.write('ID;Value\n')
        for index in range(total):
            fp.write(f'{index:06d};{index}\n')
    interim=tmp_path/'mid.xlsx'
    load=copy.deepcopy(STEP_TEMPLATES['excel_load'])
    load.update(file=str(interim),sheet='First',discovered_columns=['ID','Value'])
    steps=[csv('src',source,['ID','Value']),
        excel('one',interim,{'source':'src'},[('source','First',['ID','Value'])]),
        {'id':'reload','name':'Reload','type':'excel_load','output':'loaded',
         'schema':['ID','Value'],'inputs':{},'settings':load},
        {'id':'filter','name':'Filter','type':'filter_rows','output':'filtered',
         'schema':['ID','Value'],'inputs':{'source':'loaded'},
         'settings':{'conditions':[{'column':'ID','operator':'not_equals','value':'000005'}]}},
        excel('two',tmp_path/'final.xlsx',{'source':'filtered'},[('source','Result',['ID','Value'])])]
    runner=env(tmp_path,steps,'scale')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        assert run['datensatzbilanz']['status']=='OK',run['datensatzbilanz']
        a,b=run['datensatzbilanz']['exports']
        assert (a['source_rows'],a['included'],a['excluded'],a['rows'])==(total,total,0,total)
        assert (b['source_rows'],b['included'],b['excluded'],b['rows'])==(total,total-1,1,total-1)
    finally:
        runner.close()
