"""Checkpoint balance format and reuse of pre-checkpoint data branches."""
from __future__ import annotations

import re

import pytest

from tests.test_record_balance_7102 import csv, env, excel
from tests.test_record_balance_details_7102 import filter_task, reimport


def _append(first: str, second: str) -> dict:
    return {'id': 'append', 'name': 'Tabellen untereinander', 'type': 'append_tables',
            'output': 'combined', 'inputs': {'source_1': first, 'source_2': second},
            'schema': ['ID'], 'settings': {'column_structure_mode': 'flexible',
                                          'empty_table_action': 'skip'}}


def _metrics(text: list[str]) -> list[str]:
    labels = ('Ursprungsdatensätze:', 'Eingabedatensätze:',
              'Nach Regeln ausgeschlossene Datensätze:',
              'Exportierte Datensätze:', 'Im Export berücksichtigt (Herkunft):',
              'Im Endergebnis berücksichtigt:', 'Ungeklärte Datensätze:',
              'Bereits in Vorstufen ausgeschlossen:', 'Ausgeschlossen:')
    lines = []
    for value in text:
        value = re.sub(r'^\d\d:\d\d:\d\d  ', '', value)
        if any(label in value for label in labels):
            assert re.search(r':\s+\d[\d.]*$', value), repr(value)
            lines.append(value)
    return lines


def _assert_numbers_right_aligned(lines: list[str]) -> None:
    assert len(lines) >= 4
    endings = {len(line) for line in lines}
    assert len(endings) == 1, '\n'.join(lines)


@pytest.mark.parametrize('old_branch,expected_rows,expected_included,expected_excluded', [
    ('source', 7, 4, 0),
    ('filtered', 6, 3, 0),
])
def test_reuse_old_branch_after_reimport_without_double_count(
        tmp_path, old_branch, expected_rows, expected_included, expected_excluded):
    """One upstream row may reach the next Excel via two different routes."""
    origin = tmp_path / 'Quelle.csv'
    origin.write_text('ID\nA\nB\nC\nD\n', encoding='utf-8')
    intermediate = tmp_path / 'Zwischen.xlsx'
    steps = [
        csv('source', origin, ['ID']),
        filter_task('filtered', 'source', 'not_equals', 'C'),
        excel('first', intermediate, {'source': 'filtered'},
              [('source', 'Daten', ['ID'])]),
        reimport('reloaded', intermediate, 'Daten', ['ID']),
        _append('reloaded', old_branch),
        excel('second', tmp_path / 'Endbericht.xlsx', {'source': 'combined'},
              [('source', 'Ergebnis', ['ID'])]),
    ]
    runner = env(tmp_path, steps, f'fork_{old_branch}')
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        audit = run['datensatzbilanz']
        assert audit['status'] == 'OK', audit
        a, b = audit['exports']
        assert (a['source_rows'], a['included'], a['excluded'], a['rows']) == (4, 3, 1, 3)
        assert b['source_rows'] == 4
        # Physical data-entry tasks: 4 from the original CSV and 3 from Excel.
        # This differs intentionally from the number of rows at the final merge.
        assert b['stage_input_rows'] == 7
        assert b['rows'] == expected_rows
        assert b['included'] == expected_included
        assert b['excluded'] == expected_excluded
        assert b['upstream_sheets'] == [{'checkpoint': 1, 'sheet': 'Daten'}]
        assert audit['total']['source_rows'] == 4
        assert audit['total']['included'] == expected_included
        assert audit['total']['excluded'] == 4 - expected_included
        assert audit['total']['unexplained'] == 0
        assert audit['total']['unexpected'] == 0
        _assert_numbers_right_aligned(_metrics(run['log']))
        _assert_numbers_right_aligned(_metrics(audit['details']))
    finally:
        runner.close()


@pytest.mark.parametrize('join_type,expected_rows,expected_included,expected_excluded', [
    ('inner', 3, 3, 0),
    ('outer', 4, 4, 0),
])
def test_join_reimport_with_original_source_recovers_provenance(
        tmp_path, join_type, expected_rows, expected_included, expected_excluded):
    source = tmp_path / 'Quelle.csv'
    source.write_text('ID\nA\nB\nC\nD\n', encoding='utf-8')
    intermediate = tmp_path / 'Zwischen.xlsx'
    steps = [
        csv('source', source, ['ID']),
        filter_task('filtered', 'source', 'not_equals', 'C'),
        excel('first', intermediate, {'source': 'filtered'},
              [('source', 'Daten', ['ID'])]),
        reimport('reloaded', intermediate, 'Daten', ['ID']),
        {'id': 'join', 'name': 'JOIN', 'type': 'data_join', 'output': 'joined',
         'inputs': {'left': 'reloaded', 'right': 'source'},
         'schema': ['ID', 'ID_right'],
         'settings': {'keys': [{'left_column': 'ID', 'right_column': 'ID'}],
                      'join_type': join_type, 'multiple_matches': 'expand'}},
        excel('second', tmp_path / 'Endbericht.xlsx', {'source': 'joined'},
              [('source', 'Ergebnis', ['ID'])]),
    ]
    runner = env(tmp_path, steps, f'join_fork_{join_type}')
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        a, b = run['datensatzbilanz']['exports']
        assert a['status'] == b['status'] == 'OK'
        assert (b['source_rows'], b['rows'], b['included'], b['excluded']) == (
            4, expected_rows, expected_included, expected_excluded)
        assert run['datensatzbilanz']['total']['included'] == expected_included
        assert run['datensatzbilanz']['total']['excluded'] == 4 - expected_included
    finally:
        runner.close()


def test_terminal_parser_keeps_balance_indentation():
    pytest.importorskip('PySide6')
    from app.ui.terminal_tab import ScenarioTerminal
    parse = ScenarioTerminal._parse_execution_log
    assert parse('12:34:56    Ursprungsdatensätze:                  1.000') == (
        'Ausführung', 'INFO', '12:34:56 |   Ursprungsdatensätze:                  1.000')
    assert parse('      Ausgeschlossen:                          3') == (
        'Ausführung', 'INFO', '      Ausgeschlossen:                          3')


def test_third_export_reuses_second_excel_and_older_filtered_branch(tmp_path):
    """An old branch stays linked to the first origin even after two checkpoints."""
    origin = tmp_path / 'Quelle.csv'
    origin.write_text('ID\nA\nB\nC\nD\n', encoding='utf-8')
    first, second = tmp_path / 'Erster.xlsx', tmp_path / 'Zweiter.xlsx'
    steps = [
        csv('source', origin, ['ID']),
        filter_task('pre', 'source', 'not_equals', 'C'),
        excel('ex1', first, {'source': 'pre'}, [('source', 'Erster', ['ID'])]),
        reimport('reload1', first, 'Erster', ['ID']),
        filter_task('next', 'reload1', 'not_equals', 'B'),
        excel('ex2', second, {'source': 'next'}, [('source', 'Zweiter', ['ID'])]),
        reimport('reload2', second, 'Zweiter', ['ID']),
        _append('reload2', 'pre'),
        excel('ex3', tmp_path / 'Dritter.xlsx', {'source': 'combined'},
              [('source', 'Dritter', ['ID'])]),
    ]
    runner = env(tmp_path, steps, 'three_forks')
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        audit = run['datensatzbilanz']
        assert audit['status'] == 'OK', audit
        assert [item['status'] for item in audit['exports']] == ['OK', 'OK', 'OK']
        last = audit['exports'][-1]
        assert (last['source_rows'], last['stage_input_rows'], last['rows'],
                last['included'], last['excluded'], last['excluded_prior']) == (4, 6, 5, 3, 0, 1)
        assert last['upstream_sheets'] == [
            {'checkpoint': 1, 'sheet': 'Erster'},
            {'checkpoint': 2, 'sheet': 'Zweiter'},
        ]
        assert audit['total'] == {
            'source_rows': 4, 'included': 3, 'excluded': 1,
            'unexplained': 0, 'unexpected': 0,
        }
    finally:
        runner.close()
