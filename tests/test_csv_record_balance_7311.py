"""CSV output checkpoints: real published files and verified row ancestry."""
from __future__ import annotations

import csv as csv_library
from pathlib import Path

import pytest

from app.disk_table import quote_identifier
from app.runner import ScenarioRunner
from tests.test_record_balance_7102 import csv, env, excel


def csv_export(name: str, source: str, *, mode: str = 'number', folder: str = 'CSV-Export_{datetime}') -> dict:
    return {
        'id': name, 'name': name, 'type': 'csv_row_export',
        'output': name, 'inputs': {'source': source},
        'settings': {
            'selected_columns': ['ID', 'Value'],
            'selected_columns_order': ['ID', 'Value'],
            'filename_column': 'ID', 'duplicate_names': mode,
            'delimiter_mode': 'semicolon', 'quote_character': '"',
            'output_subdirectory': folder,
        },
    }


def filter_task(source: str, output: str = 'filtered') -> dict:
    return {
        'id': output, 'name': output, 'type': 'filter_rows',
        'output': output, 'inputs': {'source': source},
        'schema': ['ID', 'Value'],
        'settings': {'conditions': [
            {'column': 'Value', 'operator': 'equals', 'value': 'keep'}
        ]},
    }


def write_input(tmp_path: Path, rows: list[tuple[str, str]], name: str = 'source.csv') -> Path:
    src = tmp_path / name
    with src.open('w', encoding='utf-8', newline='') as f:
        writer = csv_library.writer(f, delimiter=';', quotechar='"', lineterminator='\n')
        writer.writerow(['ID', 'Value'])
        writer.writerows(rows)
    return src


def run_case(tmp_path, steps, name):
    runner = env(tmp_path, steps, name)
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        return run
    finally:
        runner.close()


def test_csv_only_checkpoint_appears_in_terminal_and_details(tmp_path):
    src = write_input(tmp_path, [('A', 'one'), ('B', 'two')])
    run = run_case(tmp_path, [csv('source', src, ['ID', 'Value']),
                             csv_export('export', 'source')], 'only_csv')
    audit = run['datensatzbilanz']
    assert audit['status'] == 'OK', audit
    assert len(audit['exports']) == 1
    report = audit['exports'][0]
    assert report['format'] == 'csv'
    assert (report['source_rows'], report['included'], report['rows'], report['created_files'],
            report['excluded'], report['unexplained'], report['overwritten_rows']) == (2, 2, 2, 2, 0, 0, 0)
    assert audit['total'] == {'source_rows': 2, 'included': 2, 'excluded': 0, 'unexplained': 0, 'unexpected': 0}
    assert 'Keine Excel-Kontrollpunkte' not in '\n'.join(run['log'])
    assert 'Erstellte CSV-Dateien:' in '\n'.join(run['log'])
    assert 'Erstellte CSV-Dateien:' in '\n'.join(audit['details'])
    assert len(list(Path(report['file']).glob('*.csv'))) == 2


def test_csv_filter_balance_reports_real_exclusions(tmp_path):
    src = write_input(tmp_path, [('A', 'keep'), ('B', 'drop'), ('C', 'keep'), ('D', 'drop')])
    run = run_case(tmp_path, [csv('source', src, ['ID', 'Value']),
                             filter_task('source'),
                             csv_export('export', 'filtered')], 'filtered_csv')
    report = run['datensatzbilanz']['exports'][0]
    assert (report['source_rows'], report['stage_input_rows'], report['excluded'],
            report['rows'], report['included'], report['unexplained']) == (4, 4, 2, 2, 2, 0)
    assert report['excluded_reasons'] == {'Filterung': 2}
    assert run['datensatzbilanz']['total'] == {'source_rows': 4, 'included': 2, 'excluded': 2,
                                               'unexplained': 0, 'unexpected': 0}
    assert 'Gesamtbilanz: OK' in run['log'][-1]


@pytest.mark.parametrize('mode,expected_files,expected_excluded', [
    ('number', 4, 0), ('overwrite', 2, 2),
])
def test_csv_duplicate_files_count_only_final_published_rows(tmp_path, mode, expected_files, expected_excluded):
    src = write_input(tmp_path, [('A', 'old'), ('A', 'new'), ('B', 'initial'), ('B', 'last')])
    run = run_case(tmp_path, [csv('source', src, ['ID', 'Value']),
                             csv_export('export', 'source', mode=mode)], f'dup_{mode}')
    report = run['datensatzbilanz']['exports'][0]
    assert report['status'] == 'OK', report
    assert report['processed_rows'] == 4
    assert report['rows'] == report['created_files'] == expected_files
    assert report['overwritten_rows'] == expected_excluded
    assert report['excluded'] == expected_excluded
    assert report['included'] == expected_files
    assert report['unexplained'] == 0
    assert run['datensatzbilanz']['total'] == {
        'source_rows': 4, 'included': expected_files, 'excluded': expected_excluded,
        'unexplained': 0, 'unexpected': 0,
    }
    files = list(Path(report['file']).glob('*.csv'))
    assert len(files) == expected_files
    if mode == 'overwrite':
        assert report['excluded_reasons'] == {'Doppelte CSV-Dateinamen überschrieben': 2}
        assert 'Durch Dateinamen ersetzt:' in '\n'.join(run['log'])
        content = (Path(report['file']) / 'A.csv').read_text(encoding='utf-8-sig')
        assert '"new"' in content and '"old"' not in content


def test_csv_exclusions_do_not_contaminate_parallel_excel_export(tmp_path):
    src = write_input(tmp_path, [('A', 'old'), ('A', 'new'), ('B', 'final')])
    steps = [csv('source', src, ['ID', 'Value']),
             csv_export('csv_out', 'source', mode='overwrite'),
             excel('xlsx_out', tmp_path / 'out.xlsx', {'source': 'source'},
                   [('source', 'Alle', ['ID', 'Value'])])]
    run = run_case(tmp_path, steps, 'csv_excel')
    csv_report, excel_report = run['datensatzbilanz']['exports']
    assert (csv_report['source_rows'], csv_report['rows'], csv_report['excluded']) == (3, 2, 1)
    assert (excel_report['source_rows'], excel_report['rows'], excel_report['excluded']) == (3, 3, 0)
    assert excel_report['excluded_reasons'] == {}
    assert run['datensatzbilanz']['total'] == {'source_rows': 3, 'included': 3, 'excluded': 0,
                                               'unexplained': 0, 'unexpected': 0}


def test_excel_then_csv_keeps_two_reported_checkpoints(tmp_path):
    src = write_input(tmp_path, [('A', 'one'), ('B', 'two'), ('C', 'three')])
    steps = [csv('source', src, ['ID', 'Value']),
             excel('xlsx_out', tmp_path / 'out.xlsx', {'source': 'source'},
                   [('source', 'Alle', ['ID', 'Value'])]),
             filter_task('source'),
             csv_export('csv_out', 'filtered')]
    run = run_case(tmp_path, steps, 'excel_csv')
    assert len(run['datensatzbilanz']['exports']) == 2
    assert [r['rows'] for r in run['datensatzbilanz']['exports']] == [3, 0]
    assert run['datensatzbilanz']['status'] == 'OK'
    assert run['datensatzbilanz']['total']['included'] == 3


def test_csv_without_rows_has_zero_files_and_reconciles_exclusions(tmp_path):
    src = write_input(tmp_path, [('A', 'drop'), ('B', 'drop')])
    run = run_case(tmp_path, [csv('source', src, ['ID', 'Value']),
                             filter_task('source'), csv_export('export', 'filtered')], 'empty_csv')
    report = run['datensatzbilanz']['exports'][0]
    assert (report['rows'], report['created_files'], report['source_rows'], report['excluded']) == (0, 0, 2, 2)
    assert report['status'] == 'OK'
    assert run['datensatzbilanz']['total']['unexplained'] == 0


def test_csv_checkpoint_detects_unexplained_loss_in_transformation(tmp_path, monkeypatch):
    src = write_input(tmp_path, [('A', 'keep'), ('B', 'keep'), ('C', 'keep')])
    original = ScenarioRunner._sort_rows
    def broken_sort(self, step):
        value = self._table_ref(step)
        return self._store().create_as_select('broken',
            f'SELECT * FROM {quote_identifier(value.table_name)} WHERE rowid <> 2',
            logical_columns=list(value.columns))
    monkeypatch.setattr(ScenarioRunner, '_sort_rows', broken_sort)
    steps = [csv('source', src, ['ID', 'Value']),
             {'id': 'sort', 'name': 'Sort', 'type': 'sort_rows',
              'inputs': {'source': 'source'}, 'output': 'sorted',
              'schema': ['ID', 'Value'], 'settings': {'columns': [{'column': 'ID', 'ascending': True}]}},
             csv_export('export', 'sorted')]
    run = run_case(tmp_path, steps, 'lost_csv')
    assert run['datensatzbilanz']['status'] == 'FEHLER'
    assert run['datensatzbilanz']['exports'][0]['unexplained'] == 1


def test_csv_multiple_checkpoints_shared_origins_not_counted_twice(tmp_path):
    src = write_input(tmp_path, [('A', 'one'), ('B', 'two')])
    steps = [csv('source', src, ['ID', 'Value']),
             csv_export('out1', 'source', folder='first_{datetime}'),
             csv_export('out2', 'source', folder='second_{datetime}')]
    run = run_case(tmp_path, steps, 'two_csv')
    assert [r['rows'] for r in run['datensatzbilanz']['exports']] == [2, 2]
    assert run['datensatzbilanz']['total'] == {'source_rows': 2, 'included': 2, 'excluded': 0,
                                               'unexplained': 0, 'unexpected': 0}


def test_reported_36684_to_10_case_matches_real_export_and_balance(tmp_path):
    """Matches reported import + merge + append + filter + ten physical CSVs."""
    from app.task_catalog import STEP_TEMPLATES
    import copy

    first = write_input(tmp_path, [('ONE', 'drop')], name='one.csv')
    merged_dir = tmp_path / 'merge_inputs'
    merged_dir.mkdir()
    huge_rows = [('ROW'+str(number).zfill(6), 'keep' if number <= 10 else 'drop')
                 for number in range(1, 36684)]
    write_input(merged_dir, huge_rows, name='huge.csv')
    merge_settings = copy.deepcopy(STEP_TEMPLATES['csv_merge'])
    merge_settings.update(source_directory=str(merged_dir), recursive=False,
                          csv_format_mode='manual', delimiter=';', quote_character='"',
                          header_mode='each_file', selected_columns=['ID','Value'],
                          automatic_columns=['ID','Value'])
    merge_step = {'id':'many', 'type':'csv_merge', 'name':'CSV zusammenführen',
                  'inputs':{}, 'output':'many', 'schema':['ID','Value'], 'settings':merge_settings}
    append_step = {'id':'appended','type':'append_tables','name':'Tabellen untereinander',
                   'inputs':{'source_1':'one', 'source_2':'many'},'output':'appended',
                   'schema':['ID','Value'],
                   'settings':{'column_structure_mode':'flexible', 'empty_table_action':'skip'}}
    steps = [csv('one', first, ['ID', 'Value']), merge_step, append_step,
             filter_task('appended'), csv_export('final', 'filtered')]
    run = run_case(tmp_path, steps, 'reported_example')
    report = run['datensatzbilanz']['exports'][0]
    assert (report['source_rows'], report['included'], report['excluded'],
            report['rows'], report['created_files'], report['unexplained']) == (36684, 10, 36674, 10, 10, 0)
    assert report['excluded_reasons'] == {'Filterung': 36674}
    assert run['datensatzbilanz']['total'] == {
        'source_rows': 36684, 'included': 10, 'excluded': 36674,
        'unexplained': 0, 'unexpected': 0,
    }
    assert len(list(Path(report['file']).glob('*.csv'))) == 10
    log = '\n'.join(run['log'])
    assert 'Ursprungsdatensätze:' in log and '36.684' in log
    assert 'Nach Regeln ausgeschlossene Datensätze:' in log and '36.674' in log
    assert 'Erstellte CSV-Dateien:' in log


def test_csv_export_task_output_can_feed_excel_without_losing_origins(tmp_path):
    src = write_input(tmp_path, [('A', 'left'), ('B', 'right')])
    steps = [csv('source', src, ['ID', 'Value']),
             csv_export('csv_out', 'source'),
             excel('excel_out', tmp_path / 'after_csv.xlsx', {'source': 'csv_out'},
                   [('source', 'Alle', ['ID', 'Value'])])]
    run = run_case(tmp_path, steps, 'csv_then_excel')
    assert run['datensatzbilanz']['status'] == 'OK'
    csv_result, excel_result = run['datensatzbilanz']['exports']
    assert csv_result['format'] == 'csv'
    assert [csv_result['rows'], excel_result['rows']] == [2, 2]
    assert [csv_result['source_rows'], excel_result['source_rows']] == [2, 2]
    assert run['datensatzbilanz']['total'] == {
        'source_rows': 2, 'included': 2, 'excluded': 0,
        'unexplained': 0, 'unexpected': 0,
    }


def test_failed_csv_export_cannot_create_false_successful_checkpoint(tmp_path):
    src = write_input(tmp_path, [('A', 'one'), ('A', 'two')])
    steps = [csv('source', src, ['ID', 'Value']),
             csv_export('csv_out', 'source', mode='abort')]
    runner = env(tmp_path, steps, 'conflicting_export')
    try:
        run = runner.run()
        assert run['status'] == 'error'
        assert run['datensatzbilanz']['status'] == 'UNVOLLSTAENDIG'
        assert all(report.get('format') != 'csv' for report in run['datensatzbilanz']['exports'])
        assert not list(runner.repository.results_dir(runner.scenario_id).rglob('*.csv'))
    finally:
        runner.close()
