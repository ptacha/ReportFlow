"""A completed CSV stream can keep its original physical rows and rowids."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import re

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.disk_table import quote_identifier
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from test_csv_single_pass_merge import runner, task, data_tables


def trace_store(store, monkeypatch):
    statements = []
    original = store.connect

    @contextmanager
    def traced():
        with original() as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(store, 'connect', traced)
    return statements


def root_page(store, name):
    with store.connect() as db:
        return db.execute("SELECT rootpage FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()[0]


def schema_metadata(store):
    with store.connect() as db:
        return {name: db.execute(f'SELECT * FROM "{name}" ORDER BY 1,2').fetchall()
                for name in ('__reportflow_column_names', '__reportflow_column_types', '__reportflow_display_formats')}


def test_adoption_keeps_same_btree_values_types_formats_and_native_rowids(runner, monkeypatch):
    store = runner._store()
    table = store.new_name('owned_stage')
    store.append_frame(table, pd.DataFrame({'stage_text': ['0005', '5,0'], 'stage_row': [2, 3],
                                           'stage_date': [date(2026, 10, 1), date(2026, 10, 31)]}),
                       create=True, logical_types={'stage_text': 'text', 'stage_row': 'integer', 'stage_date': 'date'},
                       display_formats={'stage_date': 'dd.MM.yyyy'})
    source = store.ref(table)
    original_page = root_page(store, table)
    statements = trace_store(store, monkeypatch)
    result = store.adopt_table(source, 'published', logical_columns=['Text', 'SourceRow', 'Date'],
                              logical_types={'Text': 'text', 'SourceRow': 'integer', 'Date': 'date'},
                              check_cancelled=runner._check_cancelled)
    assert result.table_name != table and root_page(store, result.table_name) == original_page
    assert data_tables(store) == [result.table_name]
    assert result.head().to_dict('list') == {'Text': ['0005', '5,0'], 'SourceRow': [2, 3],
                                            'Date': [date(2026, 10, 1), date(2026, 10, 31)]}
    assert store.ref(result.table_name).logical_types == result.logical_types == {'Text': 'text', 'SourceRow': 'integer', 'Date': 'date'}
    assert store.ref(result.table_name).display_formats == {'Date': 'dd.MM.yyyy'}
    with store.connect() as db:
        assert db.execute(f'SELECT rowid, typeof(stage_text), typeof(stage_row) FROM "{result.table_name}"').fetchall() == [(1, 'text', 'integer'), (2, 'text', 'integer')]
    assert any(sql.startswith('ALTER TABLE') for sql in statements)
    assert not any(re.search(r'CREATE\s+TABLE.*\bAS\s+SELECT|INSERT\s+INTO.*\bSELECT', sql, re.I) for sql in statements)


@pytest.mark.parametrize('failure', ['cancel_after_rename', 'cancel_after_metadata', 'metadata_write'])
def test_failed_adoption_rolls_back_table_name_and_all_metadata(runner, monkeypatch, failure):
    store = runner._store()
    source = store.from_frame(pd.DataFrame({'stage': ['0001', '0002']}), 'owned')
    before = schema_metadata(store)
    original_page = root_page(store, source.table_name)
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if (failure == 'cancel_after_rename' and calls == 3) or (failure == 'cancel_after_metadata' and calls == 4):
            raise ScenarioCancelled('stop after rename')

    if failure == 'metadata_write':
        def broken(*args, **kwargs):
            raise OSError('metadata write failed')
        monkeypatch.setattr(store, '_set_logical_types', broken)
    with pytest.raises(OSError if failure == 'metadata_write' else ScenarioCancelled):
        store.adopt_table(source, 'unpublished', logical_columns=['ID'], logical_types={'ID': 'text'}, check_cancelled=check)
    assert data_tables(store) == [source.table_name]
    assert root_page(store, source.table_name) == original_page
    assert schema_metadata(store) == before
    assert store.ref(source.table_name).head()['stage'].tolist() == ['0001', '0002']


def test_adoption_close_failure_after_commit_cannot_leave_an_orphan_output(runner, monkeypatch):
    store = runner._store()
    source = store.from_frame(pd.DataFrame({'stage': ['0001']}), 'private_stage')
    original = store.connect
    first = True

    @contextmanager
    def close_failed():
        nonlocal first
        with original() as connection:
            yield connection
        if first:
            first = False
            raise OSError('close failed after commit')

    monkeypatch.setattr(store, 'connect', close_failed)
    with pytest.raises(OSError, match='close failed'):
        store.adopt_table(source, 'unpublished', logical_columns=['ID'], logical_types={'ID': 'text'})
    assert data_tables(store) == []
    assert all(not rows for rows in schema_metadata(store).values())


def test_csv_common_schema_has_no_second_data_table_or_value_projection(runner, tmp_path, monkeypatch):
    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.csv').write_text('ID;Value\n0001;5,0\n0002;5.0\n', encoding='utf-8')
    (folder / 'b.csv').write_text('ID;Value\n0003;005\n', encoding='utf-8')
    store = runner._store()
    statements = trace_store(store, monkeypatch)
    result = runner._csv_merge(task(folder, add_source_file_column=True, add_source_path_column=True))
    assert drop_internal_provenance(result.head()).iloc[:, :2].values.tolist() == [['0001', '5,0'], ['0002', '5.0'], ['0003', '005']]
    assert result.logical_types['ID'] == result.logical_types['Value'] == 'text'
    assert result.logical_types[PROVENANCE_SOURCE_ROW] == 'integer'
    assert data_tables(store) == [result.table_name]
    assert any(sql.startswith('ALTER TABLE') and 'RENAME TO' in sql for sql in statements)
    assert not any(re.search(r'CREATE\s+TABLE.*\bAS\s+SELECT|INSERT\s+INTO.*\bSELECT', sql, re.I) for sql in statements)
    assert not any('CSV_Stream_' in name for name in result.columns)
    with store.connect() as db:
        assert db.execute(f'SELECT rowid FROM {quote_identifier(result.table_name)}').fetchall() == [(1,), (2,), (3,)]


@pytest.mark.parametrize('mode', ['late', 'subset', 'reordered', 'missing_fill', 'skip', 'include_new'])
def test_nontrivial_csv_projection_keeps_checked_local_copy_fallback(runner, tmp_path, monkeypatch, mode):
    folder = tmp_path / 'sources'
    folder.mkdir()
    changes = {}
    if mode == 'late':
        first, last = 'ID\n0001\n', 'ID;Extra\n0002;new\n'
    elif mode == 'include_new':
        first, last = 'ID;Excluded\n0001;old\n', 'ID;Late\n0002;new\n'
        changes.update(selected_columns=['ID'], discovered_columns=['ID', 'Excluded'], include_new_columns=True)
    elif mode == 'skip':
        first, last = 'ID\n0001\n', 'ID;Extra\n0002;new\n'
        changes.update(selected_columns=['ID', 'Extra'], missing_column_action='skip_file')
    elif mode == 'missing_fill':
        first, last = 'ID\n0001\n', 'ID\n0002\n'
        changes.update(selected_columns=['ID', 'Missing'], missing_column_action='fill',
                       missing_value_mode='custom', missing_value_custom='NA')
    else:
        first, last = 'ID;Value\n0001;005\n', 'ID;Value\n0002;5,0\n'
        changes.update(selected_columns=['ID'] if mode == 'subset' else ['Value', 'ID'])
    (folder / 'a.csv').write_text(first, encoding='utf-8')
    (folder / 'b.csv').write_text(last, encoding='utf-8')
    store = runner._store()
    statements = trace_store(store, monkeypatch)
    result = runner._csv_merge(task(folder, **changes))
    frame = drop_internal_provenance(result.head())
    assert frame['ID'].tolist() == (['0002'] if mode == 'skip' else ['0001', '0002'])
    if mode in {'late', 'include_new'}:
        assert frame['Extra' if mode == 'late' else 'Late'].tolist() == ['', 'new']
    elif mode == 'missing_fill':
        assert frame['Missing'].tolist() == ['NA', 'NA']
    assert any(re.search(r'CREATE\s+TABLE.*\bAS\s+SELECT', sql, re.I) for sql in statements)
    assert data_tables(store) == [result.table_name]


def test_csv_cancel_immediately_after_adoption_commit_drops_unpublished_result(runner, tmp_path, monkeypatch):
    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.csv').write_text('ID\n0001\n', encoding='utf-8')
    store = runner._store()
    original = store.adopt_table
    adopted = []

    def after_commit(*args, **kwargs):
        ref = original(*args, **kwargs)
        adopted.append(ref.table_name)
        monkeypatch.setattr(runner, '_check_cancelled', lambda: (_ for _ in ()).throw(ScenarioCancelled('after commit')))
        return ref

    monkeypatch.setattr(store, 'adopt_table', after_commit)
    with pytest.raises(ScenarioCancelled):
        runner._csv_merge(task(folder))
    assert adopted and data_tables(store) == []
