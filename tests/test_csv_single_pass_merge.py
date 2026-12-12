"""Real single-pass merges: persist before next file, preserve data and limits."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import copy
import hashlib
from pathlib import Path

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario('Single-pass merge'), run_id='single_pass')
    try:
        yield value
    finally:
        value.close()


def task(folder, **changes):
    settings = copy.deepcopy(STEP_TEMPLATES['csv_merge'])
    settings.update(source_directory=str(folder), recursive=False, csv_format_mode='manual',
                    encoding='utf-8', delimiter=';', header_mode='each_file',
                    column_structure_mode='flexible')
    settings.update(changes)
    return {'id': 'merge', 'name': 'Merge', 'type': 'csv_merge', 'output': 'joined',
            'inputs': {}, 'settings': settings}


def data_tables(store):
    with store.connect() as connection:
        return [name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                if not name.startswith('__reportflow_')]


def test_1985_files_are_opened_once_and_first_is_saved_before_second(runner, tmp_path, monkeypatch):
    from app.tasks import csv_stream_buffer
    real_buffer = csv_stream_buffer.CsvStreamBuffer
    # The persistence observer below intentionally queries SQLite for every
    # source. Control only the buffer clock so its own observation overhead
    # does not turn this capacity check into the separate age-deadline test.
    monkeypatch.setattr(csv_stream_buffer, 'CsvStreamBuffer',
                        lambda *args, **kwargs: real_buffer(*args, **kwargs, clock=lambda: 0.0))
    folder = tmp_path / 'sources'
    folder.mkdir()
    for i in range(1985):
        (folder / f'{i:04}.csv').write_text(f'ID;Value\n{i:06};5,0\n', encoding='utf-8')
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    opened = Counter()
    original = runner._open_csv_reference_binary
    store = runner._store()
    saw_first_saved = []
    batch_rows = []
    original_append = store.append_frame

    def observe_append(table_name, frame, **kwargs):
        batch_rows.append(len(frame))
        return original_append(table_name, frame, **kwargs)

    monkeypatch.setattr(store, 'append_frame', observe_append)

    @contextmanager
    def observed(reference):
        if opened:
            with store.connect() as connection:
                tables = data_tables(store)
                assert tables
                assert any(connection.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] > 0 for t in tables)
            saw_first_saved.append(True)
        opened[Path(reference['path']).name] += 1
        with original(reference) as value:
            yield value

    monkeypatch.setattr(runner, '_open_csv_reference_binary', observed)
    monkeypatch.setattr(runner, '_csv_reference_profile', lambda *a: pytest.fail('No separate profile pass'))
    monkeypatch.setattr(runner, '_csv_metadata_aliases', lambda *a: pytest.fail('No separate header pass'))
    events = []
    runner.task_progress = lambda step, current, total, label: events.append((current, total, label))
    result = runner._csv_merge(task(folder))
    assert len(opened) == 1985 and set(opened.values()) == {1}
    assert len(saw_first_saved) == 1984
    assert 1 < len(batch_rows) <= 5
    assert batch_rows[0] == 1 and sum(batch_rows) == 1985
    assert result.row_count == 1985
    frame = drop_internal_provenance(result.head(2000))
    assert frame['ID'].tolist() == [f'{i:06}' for i in range(1985)]
    assert frame['Value'].tolist() == ['5,0'] * 1985
    assert result.logical_types['ID'] == result.logical_types['Value'] == 'text'
    assert result.head(2000)[PROVENANCE_SOURCE_ROW].tolist() == [2] * 1985
    assert max(current for current, total, label in events if total == 1985) == 1985
    assert any('Datensätze gespeichert: 1' in label for _, _, label in events)
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()} == before
    assert data_tables(store) == [result.table_name]


def test_late_private_and_service_collisions_do_not_overwrite_earlier_rows(runner, tmp_path):
    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.csv').write_text('ID;__ReportFlow_Herkunft_Datei\n0001;business-a\n', encoding='utf-8')
    (folder / 'b.csv').write_text('ID;Quelle___ReportFlow_Herkunft_Datei;_Service.Quelldatei\n0002;business-b;user-name\n', encoding='utf-8')
    result = runner._csv_merge(task(folder, add_source_file_column=True))
    frame = drop_internal_provenance(result.head(10))
    assert frame['ID'].tolist() == ['0001', '0002']
    assert frame['Quelle___ReportFlow_Herkunft_Datei_2'].tolist() == ['business-a', '']
    assert frame['Quelle___ReportFlow_Herkunft_Datei'].tolist() == ['', 'business-b']
    assert frame['_Service.Quelldatei'].tolist() == ['', 'user-name']
    assert frame['_Service.Quelldatei_2'].tolist() == ['a.csv', 'b.csv']


def test_preview_skipped_rows_do_not_exhaust_accepted_budget(runner, tmp_path):
    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.csv').write_text('Wrong\n' + 'bad\n' * 120, encoding='utf-8')
    (folder / 'b.csv').write_text('ID\n' + ''.join(f'{i:04}\n' for i in range(150)), encoding='utf-8')
    runner.preview_mode = True
    runner.preview_file_limit = 25
    runner.preview_row_limit = 100
    result = runner._csv_merge(task(folder, selected_columns=['ID'], discovered_columns=['ID'],
                                    missing_column_action='skip_file'))
    assert result.row_count == 100
    assert result.head(101)['ID'].tolist() == [f'{i:04}' for i in range(100)]


@pytest.mark.parametrize('failure', ['read', 'cancel', 'selected'])
def test_failure_or_cancellation_leaves_no_partial_output(runner, tmp_path, monkeypatch, failure):
    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.csv').write_text('ID\n0001\n', encoding='utf-8')
    (folder / 'b.csv').write_text('ID\n0002\n', encoding='utf-8')
    original = runner._open_csv_reference_binary
    if failure in {'read', 'cancel'}:
        @contextmanager
        def broken(reference):
            if Path(reference['path']).name == 'b.csv':
                if failure == 'cancel':
                    raise ScenarioCancelled('stop')
                raise OSError('read failed')
            with original(reference) as value:
                yield value
        monkeypatch.setattr(runner, '_open_csv_reference_binary', broken)
        expected = ScenarioCancelled if failure == 'cancel' else OSError
        settings = {}
    else:
        expected = KeyError
        settings = {'selected_columns': ['Missing'], 'missing_column_action': 'error'}
    with pytest.raises(expected):
        runner._csv_merge(task(folder, **settings))
    assert data_tables(runner._store()) == []


def test_local_finalization_cancellation_is_atomic(runner):
    store = runner._store()
    source = store.from_frame(pd.DataFrame({'Text': ['001'] * 1000}), 'before')
    calls = 0
    def cancel():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise ScenarioCancelled('local stop')
    with pytest.raises(ScenarioCancelled):
        store.create_as_select('unpublished', f'SELECT a.* FROM "{source.table_name}" a CROSS JOIN "{source.table_name}" b',
                               logical_types={'Text': 'text'}, check_cancelled=cancel)
    assert data_tables(store) == [source.table_name]
    assert source.head(1)['Text'].tolist() == ['001']


def test_finalized_csv_is_published_without_a_source_verification_phase(runner, tmp_path, monkeypatch):
    from app.core import csv_network_reader
    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.csv').write_text('ID\n0001\n', encoding='utf-8')
    class Session:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def handles(self, reference):
            return False
        def verify_sources(self):
            pytest.fail('Completed CSV data must not trigger a source verification pass')
    monkeypatch.setattr(csv_network_reader, 'CsvNetworkReaderSession', Session)
    result = runner._csv_merge(task(folder))
    assert result.head(1)['ID'].tolist() == ['0001']
    assert result.logical_types['ID'] == 'text'
    assert data_tables(runner._store()) == [result.table_name]


@pytest.mark.parametrize('change', ['modify', 'delete'])
def test_actual_owned_reader_retains_snapshot_after_local_finalization(runner, tmp_path, monkeypatch, change):
    from app.tasks.csv_stream_schema import CsvStreamSchema
    folder = tmp_path / 'sources'
    folder.mkdir()
    path = folder / 'a.csv'
    path.write_text('ID\n0001\n', encoding='utf-8')
    monkeypatch.setattr(runner, '_is_network_path', lambda value: True)
    original = CsvStreamSchema.finalize
    def changed_after_copy(self, *args, **kwargs):
        value = original(self, *args, **kwargs)
        # Simulate another process changing the source after local finalization.
        if change == 'modify':
            path.write_text('ID\n0002\nnew-row\n', encoding='utf-8')
        else:
            path.unlink()
        return value
    monkeypatch.setattr(CsvStreamSchema, 'finalize', changed_after_copy)
    result = runner._csv_merge(task(folder))
    assert result.head(10)['ID'].tolist() == ['0001']
    assert data_tables(runner._store()) == [result.table_name]
