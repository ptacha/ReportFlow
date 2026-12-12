"""End-to-end checkpoints, detailed audit in the existing history 'i', no version bump."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from app.disk_table import quote_identifier
from app.runner import ScenarioRunner
from app.task_catalog import STEP_TEMPLATES
from tests.test_record_balance_7102 import env, csv, excel


def reimport(name: str, file: Path, sheet: str, cols: list[str]) -> dict:
    settings = copy.deepcopy(STEP_TEMPLATES['excel_load'])
    settings.update(file=str(file), sheet=sheet, discovered_columns=cols)
    return {'id': name, 'name': name, 'type': 'excel_load', 'output': name,
            'inputs': {}, 'schema': cols, 'settings': settings}


def filter_task(name: str, source: str, operator: str, value: str, *, keep=True):
    return {'id': name, 'name': f'Filter {name}', 'type': 'filter_rows', 'output': name,
            'inputs': {'source': source}, 'schema': ['ID'],
            'settings': {'conditions': [{'column': 'ID', 'operator': operator,
                                        'value': value}], 'keep_matches': keep}}


def dedup_task(name: str, source: str, *, keep='first', removed_output=''):
    return {'id': name, 'name': 'Duplikate entfernen', 'type': 'deduplicate',
            'output': name, 'inputs': {'source': source}, 'schema': ['ID'],
            'settings': {'deduplication': {'columns_mode': 'selected', 'columns': ['ID'],
                                          'keep': keep, 'removed_output': removed_output}}}


def test_two_excel_exports_have_stage_and_original_counts_and_detailed_rules(tmp_path):
    source = tmp_path / 'Kunden.csv'
    source.write_text('ID\nA\nA\nB\nC\n', encoding='utf-8')
    first, second = tmp_path / 'Bericht_1.xlsx', tmp_path / 'Bericht_2.xlsx'
    steps = [csv('source', source, ['ID']),
             filter_task('filtered', 'source', 'not_equals', 'C'),
             excel('first', first, {'source': 'filtered'}, [('source', 'Daten', ['ID'])]),
             reimport('reload', first, 'Daten', ['ID']),
             dedup_task('cleaned', 'reload', keep='last'),
             excel('second', second, {'source': 'cleaned'}, [('source', 'Fertig', ['ID'])])]
    runner = env(tmp_path, steps, 'detail_chain')
    try:
        result = runner.run()
        assert result['status'] == 'success', result.get('error')
        audit = result['datensatzbilanz']
        assert audit['status'] == 'OK'
        a, b = audit['exports']
        assert (a['source_rows'], a['stage_input_rows'], a['excluded'], a['rows']) == (4, 4, 1, 3)
        assert (b['source_rows'], b['stage_input_rows'], b['excluded'], b['rows']) == (4, 3, 1, 2)
        assert (a['excluded_prior'], b['excluded_prior']) == (0, 1)
        assert (a['excluded_total'], b['excluded_total']) == (1, 2)
        assert a['step_exclusions'][0]['step'] == 2
        assert b['step_exclusions'][0]['step'] == 5
        assert audit['total'] == {'source_rows': 4, 'included': 2, 'excluded': 2,
                                  'unexplained': 0, 'unexpected': 0}
        short = '\n'.join(result['log'])
        detailed = '\n'.join(audit['details'])
        assert 'Nach Regeln ausgeschlossene Datensätze' in short
        assert 'Regelkonform ausgeschlossen' not in short + detailed
        assert any('Eingabedatensätze:' in line and line.rstrip().endswith('3')
                   for line in result['log'])
        assert 'Bedingung:' not in short
        assert 'Bedingung: ID != "C"; Auswahl: Treffer behalten' in detailed
        assert 'Schlüssel: ID; Regel: Letzten Datensatz behalten' in detailed
        assert any('Bereits in Vorstufen ausgeschlossen:' in line and line.rstrip().endswith('1')
                   for line in audit['details'])
        assert 'Quelle: Bericht_1.xlsx' in detailed
        assert result['log'][-1].endswith('Gesamtbilanz: OK')
        assert not any(symbol in short + detailed for symbol in ['✅','❌','⚠','🚫'])
    finally:
        runner.close()


def test_standalone_dedup_without_extra_output_explained(tmp_path):
    source = tmp_path / 'src.csv'
    source.write_text('ID\nA\nB\nB\nB\nC\n', encoding='utf-8')
    steps = [csv('src', source, ['ID']), dedup_task('cleaned', 'src', keep='none'),
             excel('end', tmp_path / 'result.xlsx', {'source': 'cleaned'},
                   [('source', 'Clean', ['ID'])])]
    runner = env(tmp_path, steps, 'dedup_no_removed')
    try:
        result = runner.run()
        assert result['status'] == 'success', result.get('error')
        report = result['datensatzbilanz']['exports'][0]
        assert (report['source_rows'], report['excluded'], report['rows']) == (5, 3, 2)
        assert report['excluded_reasons'] == {'Duplikate': 3}
        assert 'Alle Duplikate entfernen' in '\n'.join(result['datensatzbilanz']['details'])
        assert report['status'] == 'OK'
    finally:
        runner.close()


def test_partial_sheets_reimport_preserves_unconsumed_sheet_in_grand_balance(tmp_path):
    left, right = tmp_path / 'links.csv', tmp_path / 'rechts.csv'
    left.write_text('ID\nA\nB\n', encoding='utf-8')
    right.write_text('ID\nC\nD\nE\n', encoding='utf-8')
    mid = tmp_path / 'mid.xlsx'
    steps = [csv('left', left, ['ID']), csv('right', right, ['ID']),
             excel('mid', mid, {'source':'left', 'sheet_2':'right'},
                   [('source','Links',['ID']), ('sheet_2','Rechts',['ID'])]),
             reimport('reload', mid, 'Rechts', ['ID']),
             filter_task('only', 'reload', 'not_equals', 'E'),
             excel('end', tmp_path/'end.xlsx', {'source':'only'},
                   [('source','Result',['ID'])])]
    runner=env(tmp_path,steps,'partial_sheets')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        audit=run['datensatzbilanz']
        assert audit['status']=='OK', audit
        assert (audit['exports'][1]['source_rows'],audit['exports'][1]['stage_input_rows'])==(3,3)
        assert audit['total']=={'source_rows':5,'included':4,'excluded':1,
                                 'unexplained':0,'unexpected':0}
    finally:
        runner.close()


def test_two_independent_export_branches_count_union_of_results(tmp_path):
    src=tmp_path/'src.csv'
    src.write_text('ID\nA\nB\nC\nD\n',encoding='utf-8')
    steps=[csv('src',src,['ID']),filter_task('left','src','not_equals','C'),
           excel('a',tmp_path/'a.xlsx',{'source':'left'},[('source','A',['ID'])]),
           filter_task('right','src','not_equals','A'),
           excel('b',tmp_path/'b.xlsx',{'source':'right'},[('source','B',['ID'])])]
    runner=env(tmp_path,steps,'branch')
    try:
        result=runner.run()
        audit=result['datensatzbilanz']
        assert audit['status']=='OK',audit
        assert (audit['total']['source_rows'],audit['total']['included'],audit['total']['excluded']) ==(4,4,0)
        assert len(audit['exports'])==2
    finally:
        runner.close()


def test_missing_record_details_show_original_csv_and_line_from_second_checkpoint(tmp_path,monkeypatch):
    src=tmp_path/'source.csv'
    src.write_text('ID\nA\nB\nC\nD\n',encoding='utf-8')
    mid=tmp_path/'mid.xlsx'
    steps=[csv('src',src,['ID']),
           excel('first',mid,{'source':'src'},[('source','Daten',['ID'])]),
           reimport('loaded',mid,'Daten',['ID']),
           {'id':'sort','name':'Sortierung','type':'sort_rows','inputs':{'source':'loaded'},
            'output':'sorted','schema':['ID'], 'settings':{'columns':[{'column':'ID','ascending':True}]}},
           excel('second',tmp_path/'second.xlsx',{'source':'sorted'},[('source','Result',['ID'])])]
    original=ScenarioRunner._sort_rows
    def drop(self,step):
        if step['id']!='sort': return original(self,step)
        ref=self._table_ref(step)
        return self._store().create_as_select('missing',
            f'SELECT * FROM {quote_identifier(ref.table_name)} WHERE rowid != 2',
            logical_columns=list(ref.columns))
    monkeypatch.setattr(ScenarioRunner,'_sort_rows',drop)
    runner=env(tmp_path,steps,'missing_second')
    try:
        run=runner.run()
        audit=run['datensatzbilanz']
        assert [rep['status'] for rep in audit['exports']]==['OK','FEHLER']
        detailed='\n'.join(audit['details'])
        assert 'source.csv' in detailed and 'Zeile 3' in detailed
        assert 'Aufgabe 4' in detailed or 'Aufgabe 04' in detailed
        assert audit['total']['unexplained']==1
        assert audit['status']=='FEHLER'
        assert run['log'][-1].endswith('Gesamtbilanz: FEHLER')
    finally:
        runner.close()


def test_history_i_shows_details_without_adding_them_to_the_live_terminal(tmp_path):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.ui.terminal_tab import ScenarioTerminal
    app=QApplication.instance() or QApplication([])
    assert app is not None
    source=tmp_path/'src.csv'
    source.write_text('ID\nA\nA\nB\n',encoding='utf-8')
    steps=[csv('src',source,['ID']),dedup_task('dedup','src'),
           excel('export',tmp_path/'out.xlsx',{'source':'dedup'},[('source','Data',['ID'])])]
    runner=env(tmp_path,steps,'ui_details')
    try:
        run=runner.run()
        terminal=ScenarioTerminal()
        terminal.append_execution_start(run['scenario_name'],run['id'],run['started_at'])
        terminal.auto_refresh.setChecked(True)
        for line in run['log']:
            terminal.append_execution_log(line)
        terminal.append_execution_result(run)
        plain=terminal.log.toPlainText()
        assert 'DATENSATZBILANZ' in plain
        assert 'Schlüssel: ID' not in plain
        assert plain.rfind('Gesamtbilanz: OK') > plain.rfind('Ausführung erfolgreich abgeschlossen')
        terminal.show_run_details(run,{'success':'Erfolgreich'})
        assert 'Schlüssel: ID' in terminal.log.toPlainText()
        terminal.show_live_session()
        assert 'Schlüssel: ID' not in terminal.log.toPlainText()
        terminal.show_run_details({**run,'id':'another_execution'}, {'success':'Erfolgreich'})
        assert 'DATENSATZBILANZ - DETAILS' in terminal.log.toPlainText()
        terminal.show_run_details({**run,'id':'another_execution'}, {'success':'Erfolgreich'},current_scenario=True)
        assert 'Schlüssel: ID' not in terminal.log.toPlainText()
    finally:
        runner.close()


def test_intermediate_excel_plus_new_csv_then_append_and_dedup(tmp_path):
    """A checkpoint cannot count its re-import as new origins, but a new CSV can."""
    source, added = tmp_path/'first.csv', tmp_path/'additional.csv'
    source.write_text('ID\nA\nA\nB\nC\n', encoding='utf-8')
    added.write_text('ID\nD\nE\n', encoding='utf-8')
    mid = tmp_path/'mid.xlsx'
    appended = {'id':'append', 'name':'Tabellen zusammenführen', 'type':'append_tables',
                'output':'appended', 'inputs':{'source_1':'reload','source_2':'new'},
                'schema':['ID'], 'settings':{'column_structure_mode':'flexible',
                                              'empty_table_action':'skip'}}
    steps=[csv('src',source,['ID']),filter_task('filtered','src','not_equals','C'),
           excel('first',mid,{'source':'filtered'},[('source','Mid',['ID'])]),
           reimport('reload',mid,'Mid',['ID']),csv('new',added,['ID']),appended,
           dedup_task('cleaned','appended'),
           excel('last',tmp_path/'last.xlsx',{'source':'cleaned'},
                 [('source','Output',['ID'])])]
    runner=env(tmp_path,steps,'reimport_append_csv')
    try:
        run=runner.run()
        assert run['status']=='success',run.get('error')
        a,b=run['datensatzbilanz']['exports']
        assert (a['source_rows'],a['stage_input_rows'],a['excluded'],a['rows'])==(4,4,1,3)
        assert (b['source_rows'],b['stage_input_rows'],b['excluded'],b['rows'])==(6,5,1,4)
        assert b['excluded_prior']==1
        assert run['datensatzbilanz']['total']=={
            'source_rows':6, 'included':4, 'excluded':2, 'unexplained':0, 'unexpected':0}
        assert run['datensatzbilanz']['status']=='OK'
    finally:
        runner.close()
