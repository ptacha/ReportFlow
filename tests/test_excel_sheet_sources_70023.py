"""7.2.0.2: an Excel export's outputs come from its saved XLSX worksheets.

No view, source-table shortcut, or pre-export headers may reach a successor.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from app.disk_table import DiskTableRef, quote_identifier
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {'id': 'excel_saved_sources', 'name': 'Echte Excel-Blätter', 'steps': [], 'options': {}}
    value = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='excel_saved_sources')
    try:
        yield value
    finally:
        value.close()


def _export(runner: ScenarioRunner, refs: list[DiskTableRef], sheets: list[dict], *, sysinfo=False):
    inputs = {}
    for i, ref in enumerate(refs, 1):
        name = 'source' if i == 1 else f'sheet_{i}'
        source = f'input_{i}'
        runner.values[source] = ref
        inputs[name] = source
    return runner._excel_export({
        'id': 'excel_70023', 'type': 'excel_export', 'name': 'Excel-Export',
        'output': 'excel_output', 'inputs': inputs,
        'settings': {
            'output_file_name': 'real_sheet_output.xlsx',
            'overwrite': True, 'include_run_info': sysinfo,
            'sheets': sheets,
        },
    })


def _sheet(input_name, sheet_name, selected_columns, rename=None):
    return {'input': input_name, 'sheet_name': sheet_name,
            'selected_columns': selected_columns, 'rename_columns': rename or {}}


def _database_object_type(runner: ScenarioRunner, value: DiskTableRef):
    with runner._store().connect() as connection:
        row = connection.execute(
            'SELECT type FROM sqlite_master WHERE name=?', (value.table_name,)
        ).fetchone()
    return row[0] if row else None


def test_output_is_saved_worksheet_not_source_or_view_even_with_rowid_header(runner):
    source = runner._store().from_frame(pd.DataFrame({
        'Old': ['drop', 'drop', 'drop'],
        'ID': ['00123', '00123', '00456'],
        'Value': [10, 20, 30],
    }), 'original')
    outcome = _export(runner, [source], [
        _sheet('source', 'Ergebnis', ['Value', 'ID'], {'Value': 'Neu', 'ID': 'rowid'})
    ])
    exported = outcome.value
    assert exported.table_name != source.table_name
    assert _database_object_type(runner, exported) == 'table'
    assert list(exported.columns) == ['Neu', 'rowid']
    assert exported.head(10).to_dict('records') == [
        {'Neu': 10, 'rowid': '00123'},
        {'Neu': 20, 'rowid': '00123'},
        {'Neu': 30, 'rowid': '00456'},
    ]
    with runner._store().connect() as connection:
        assert [v[0] for v in connection.execute(
            f'SELECT rowid FROM {quote_identifier(exported.table_name)} ORDER BY rowid'
        )] == [1, 2, 3]
        connection.execute(f'DELETE FROM {quote_identifier(source.table_name)}')
    assert list(exported['rowid']) == ['00123', '00123', '00456']
    assert exported.row_count == 3

    runner.values['after_excel'] = exported
    dedup = runner._deduplicate({
        'type': 'deduplicate', 'name': 'Duplikate',
        'inputs': {'source': 'after_excel'}, 'output': 'no_duplicates',
        'settings': {'deduplication': {
            'columns_mode': 'selected', 'columns': ['rowid'],
            'keep': 'last', 'case_sensitive': True,
            'empty_values_as_duplicates': True,
            'trim_strings': False, 'highlight_duplicates_in_cleaned': False,
        }},
    }).value
    assert dedup.head(10).to_dict('records') == [
        {'Neu': 20, 'rowid': '00123'}, {'Neu': 30, 'rowid': '00456'}
    ]


def test_two_saved_sheets_are_independent_sources_including_actual_excel_sheet_names(runner):
    a = runner._store().from_frame(pd.DataFrame({'K': ['A', 'B'], 'Vorher': [1, 2]}), 'a')
    b = runner._store().from_frame(pd.DataFrame({'KeyOld': ['C'], 'Extra': ['neu']}), 'b')
    outcome = _export(runner, [a, b], [
        _sheet('source', 'Daten', ['Vorher', 'K'], {'K': 'Key', 'Vorher': 'Erste'}),
        _sheet('sheet_2', 'Daten', ['KeyOld', 'Extra'], {'KeyOld': 'Key'}),
    ], sysinfo=True)
    assert outcome.result_file.is_file()
    book = import_openpyxl().load_workbook(outcome.result_file, read_only=True, data_only=True)
    try:
        assert book.sheetnames == ['Daten', 'Daten 2', 'SysInfo']
        assert list(book['Daten'].values) == [('Erste', 'Key'), (1, 'A'), (2, 'B')]
        assert list(book['Daten 2'].values) == [('Key', 'Extra'), ('C', 'neu')]
    finally:
        book.close()
    assert list(outcome.extras) == ['excel_output__sheet_2']
    assert list(outcome.value.columns) == ['Erste', 'Key']
    second = outcome.extras['excel_output__sheet_2']
    assert list(second.columns) == ['Key', 'Extra']
    assert second.head().to_dict('records') == [{'Key': 'C', 'Extra': 'neu'}]
    assert _database_object_type(runner, outcome.value) == 'table'
    assert _database_object_type(runner, second) == 'table'
    assert outcome.value.table_name != second.table_name
    # SysInfo is a reporting sheet, not a user-selected data output.
    assert len(outcome.extras) == 1


def test_consolidate_can_use_multiple_real_excel_sheets_without_losing_keys(runner):
    a = runner._store().from_frame(pd.DataFrame({'KeyOld': ['A', 'A', 'B'],
                                                 'Val': ['first', 'last', 'only']}), 'a')
    b = runner._store().from_frame(pd.DataFrame({'ID': ['C'], 'Val': ['other']}), 'b')
    outcome = _export(runner, [a, b], [
        _sheet('source', 'Billing', ['KeyOld', 'Val'], {'KeyOld': 'Key'}),
        _sheet('sheet_2', 'Referenzliste', ['ID', 'Val'], {'ID': 'Key'}),
    ])
    runner.values['sheet_billing'] = outcome.value
    runner.values['sheet_references'] = outcome.extras['excel_output__sheet_2']
    with pytest.raises(ValueError, match='Doppelte Schlüssel'):
        runner._multi_source_consolidate({
            'type': 'multi_source_consolidate', 'output': 'cons_fail',
            'inputs': {'source_1': 'sheet_billing', 'source_2': 'sheet_references'},
            'settings': {'keys': [{'source_1': 'Key', 'source_2': 'Key'}],
                         'key_scope': 'all', 'key_transformations': [], 'value_conflict': 'first'},
        })

    for setting, expected_first_value in [('first', 'first'), ('last', 'last')]:
        cleaned = runner._deduplicate({
            'type': 'deduplicate', 'output': f'billing_unique_{setting}',
            'inputs': {'source': 'sheet_billing'},
            'settings': {'deduplication': {
                'columns_mode': 'selected', 'columns': ['Key'],
                'keep': setting, 'case_sensitive': True,
            }},
        }).value
        runner.values[f'unique_{setting}'] = cleaned
        result = runner._multi_source_consolidate({
            'type': 'multi_source_consolidate', 'output': f'cons_{setting}',
            'inputs': {'source_1': f'unique_{setting}', 'source_2': 'sheet_references'},
            'settings': {
                'keys': [{'source_1': 'Key', 'source_2': 'Key'}],
                'key_scope': 'all', 'key_transformations': [], 'value_conflict': 'first',
            },
        }).value
        by_key = result.head(20).set_index('Key')
        assert set(by_key.index) == {'A', 'B', 'C'}
        assert by_key.loc['A', 'Val'] == expected_first_value
        assert by_key.loc['B', 'Val'] == 'only'
        assert by_key.loc['C', 'Val'] == 'other'


def test_empty_and_fully_blank_export_rows_are_not_dropped(runner):
    source = runner._store().from_frame(pd.DataFrame({
        'Text': ['first', None, 'third', None],
        'N': [1, None, 3, None],
    }), 'with_empty_rows')
    outcome = _export(runner, [source], [_sheet('source', 'Leerzeilen', ['Text', 'N'])])
    assert outcome.value.row_count == 4
    assert outcome.value.head(10)['Text'].fillna('<empty>').tolist() == [
        'first', '<empty>', 'third', '<empty>',
    ]
    assert _database_object_type(runner, outcome.value) == 'table'
    no_rows = runner._store().from_frame(pd.DataFrame(columns=['Text', 'N']), 'empty')
    result = _export(runner, [no_rows], [_sheet('source', 'Nur Kopfzeile', ['N', 'Text'])])
    assert result.value.row_count == 0
    assert list(result.value.columns) == ['N', 'Text']
    assert _database_object_type(runner, result.value) == 'table'


def test_actual_saved_file_preserves_formulas_as_text_and_dates(runner):
    source = runner._store().from_frame(pd.DataFrame({
        'Text': ['=1+1', '+2+2'],
        'Datum': [date(2026, 10, 10), date(2026, 10, 11)],
        'Zeitstempel': [datetime(2026, 10, 10, 12, 30), datetime(2026, 10, 11, 13, 45)],
    }), 'dates_and_text')
    outcome = _export(runner, [source], [
        _sheet('source', 'TextUndZeit', ['Text', 'Datum', 'Zeitstempel'])
    ])
    workbook = import_openpyxl().load_workbook(outcome.result_file, read_only=True, data_only=True)
    try:
        values = list(workbook['TextUndZeit'].values)
        assert values[1][0] == '=1+1'
        assert values[2][0] == '+2+2'
    finally:
        workbook.close()
    result = outcome.value.head(10)
    assert result['Text'].tolist() == ['=1+1', '+2+2']
    assert result.loc[0, 'Datum'].date() == date(2026, 10, 10) if isinstance(result.loc[0, 'Datum'], datetime) else result.loc[0, 'Datum'] == date(2026, 10, 10)
    assert result.loc[0, 'Zeitstempel'].year == 2026


def test_failed_saved_sheet_import_does_not_leave_a_partial_table(runner, tmp_path):
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    sheet.title = 'Daten'
    sheet.append(['K'])
    sheet.append(['A'])
    path = tmp_path / 'already_written.xlsx'
    workbook.save(path)
    workbook.close()
    saved = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        with runner._store().connect() as connection:
            before = set(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        with pytest.raises(ValueError, match='Zeilen geschrieben'):
            runner._excel_materialize_saved_sheet(saved['Daten'], 1, expected_rows=2)
        with runner._store().connect() as connection:
            after = set(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall())
        assert before == after
    finally:
        saved.close()


def test_complete_scenario_references_excel_second_sheet_as_real_input(tmp_path):
    """A scenario must resolve sheet_2 using the new names, not its old source."""
    import copy
    from app.task_catalog import STEP_TEMPLATES

    file1 = tmp_path / 'source_1.csv'
    file2 = tmp_path / 'source_2.csv'
    file1.write_text('Alt;Value\nA;100\n', encoding='utf-8')
    file2.write_text('Alt;Value\nA;10\nA;20\nB;30\n', encoding='utf-8')

    def csv_step(name, filename):
        settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
        settings.update(file=str(filename), delimiter=';',
                        discovered_columns=['Alt', 'Value'], selected_columns=['Alt', 'Value'])
        return {'id': name, 'type': 'csv_load', 'name': name,
                'output': f'{name}_result', 'inputs': {}, 'settings': settings,
                'schema': ['Alt', 'Value']}

    settings_export = copy.deepcopy(STEP_TEMPLATES['excel_export'])
    settings_export.update(
        output_file_name='staged.xlsx', overwrite=True, include_run_info=False,
        sheets=[
            _sheet('source', 'Erstes Blatt', ['Alt'], {'Alt': 'ErsterName'}),
            _sheet('sheet_2', 'Zweites Blatt', ['Alt', 'Value'], {'Alt': 'Code', 'Value': 'Neu'}),
        ],
    )
    settings_final = copy.deepcopy(STEP_TEMPLATES['excel_export'])
    settings_final.update(
        output_file_name='final.xlsx', overwrite=True, include_run_info=False,
        sheets=[_sheet('source', 'Nach Duplikaten', ['Code', 'Neu'])],
    )
    scenario = {'id': 'end_to_end_70023', 'name': 'Excel-Ausgaben als Quellen', 'options': {}, 'steps': [
        csv_step('csv1', file1),
        csv_step('csv2', file2),
        {'id': 'excel1', 'type': 'excel_export', 'name': 'Excel mit zwei Blättern',
         'output': 'excel_stage', 'inputs': {'source': 'csv1_result', 'sheet_2': 'csv2_result'},
         'settings': settings_export, 'schema': ['ErsterName']},
        {'id': 'dedup', 'type': 'deduplicate', 'name': 'Duplikate nach Excel',
         'output': 'dedup_result', 'inputs': {'source': 'excel_stage__sheet_2'},
         'schema': ['Code', 'Neu'],
         'settings': {'deduplication': {
             'columns_mode': 'selected', 'columns': ['Code'], 'keep': 'last',
             'case_sensitive': True, 'empty_values_as_duplicates': True,
         }}},
        {'id': 'excel2', 'type': 'excel_export', 'name': 'Ergebnis',
         'output': 'excel_final', 'inputs': {'source': 'dedup_result'},
         'settings': settings_final, 'schema': ['Code', 'Neu']},
    ]}
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='end_to_end_70023')
    try:
        run = runner.run()
        assert run['status'] == 'success', run
        assert list(runner.values['excel_stage__sheet_2'].columns) == ['Code', 'Neu']
        assert runner.values['excel_stage__sheet_2'].row_count == 3
        assert runner.values['dedup_result'].head(10).to_dict('records') == [
            {'Code': 'A', 'Neu': '20'}, {'Code': 'B', 'Neu': '30'},
        ]
        workbook = import_openpyxl().load_workbook(
            runner.repository.results_dir(scenario['id']) / 'final.xlsx', read_only=True, data_only=True
        )
        try:
            assert list(workbook['Nach Duplikaten'].values) == [
                ('Code', 'Neu'), ('A', '20'), ('B', '30'),
            ]
        finally:
            workbook.close()
    finally:
        runner.close()
