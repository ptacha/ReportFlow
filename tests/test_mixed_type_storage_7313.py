"""Streaming mixed columns retain late text and native numeric values."""
from __future__ import annotations

from datetime import date, datetime
import copy
import csv
import sqlite3

import numpy as np
import pandas as pd
import pytest

from app.core.types import infer_series_logical_type
from app.disk_table import RunTableStore, quote_identifier
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


LARGE = 9007199254740993


@pytest.fixture
def store(tmp_path):
    result = RunTableStore(tmp_path / 'mixed.sqlite', chunk_size=100)
    try:
        yield result
    finally:
        result.close()


def values(series):
    return [None if pd.isna(value) else value for value in series]


def rows(store, table, sql_columns='*'):
    with store.connect() as connection:
        return connection.execute(f'SELECT {sql_columns} FROM {quote_identifier(table)}').fetchall()


def table_state(store, table):
    with store.connect() as connection:
        schema = connection.execute(f'PRAGMA table_info({quote_identifier(table)})').fetchall()
        objects = connection.execute(
            'SELECT type, name, sql FROM sqlite_master WHERE tbl_name = ? ORDER BY type, name',
            (table,),
        ).fetchall()
    reference = store.ref(table)
    return schema, objects, rows(store, table), reference.logical_types, reference.column_aliases, reference.display_formats


@pytest.mark.parametrize('prefix', [
    list(range(20)),
    [True] * 20,
    [1.5] * 20,
    [date(2026, 10, 20)] * 20,
    [datetime(2026, 10, 20, 12, 30)] * 20,
])
def test_late_business_text_is_seen_beyond_first_twenty_values(store, prefix):
    original = pd.Series([*prefix, 'BUSINESS_TEXT', '00123', None], dtype=object)
    assert infer_series_logical_type(original) == 'text'
    reference = store.from_frame(pd.DataFrame({'Value': original}), 'late_text')
    result = values(reference.head(100)['Value'])
    assert result[-3:] == ['BUSINESS_TEXT', '00123', None]
    assert result[:-3] == [str(value) for value in prefix]
    assert reference.logical_types['Value'] == 'text'
    assert rows(store, reference.table_name, 'typeof(Value)')[-3:] == [('text',), ('text',), ('null',)]


def test_mixed_integer_and_text_preserve_large_numbers_and_leading_zeros(store):
    source = pd.Series([LARGE, None, '00123', 'BUSINESS_TEXT', LARGE + 2], dtype=object)
    reference = store.from_frame(pd.DataFrame({'Value': source}), 'mixed_large')
    expected = [str(LARGE), None, '00123', 'BUSINESS_TEXT', str(LARGE + 2)]
    assert values(reference.head(20)['Value']) == expected
    assert [value for chunk in store.iter_chunks(reference, chunk_size=2) for value in values(chunk['Value'])] == expected


def test_unsafe_integer_float_mix_after_twenty_values_keeps_every_digit_as_text(store):
    source = pd.Series([*([LARGE] * 20), 1.5, None], dtype=object)
    assert infer_series_logical_type(source) == 'text'
    reference = store.from_frame(pd.DataFrame({'Value': source}), 'unsafe_numeric_mix')
    assert reference.logical_types['Value'] == 'text'
    assert values(reference.head(50)['Value']) == [*([str(LARGE)] * 20), '1.5', None]


@pytest.mark.parametrize('integer_first', [True, False])
def test_unsafe_integer_float_mix_across_chunks_widens_before_precision_is_lost(store, integer_first):
    table = store.new_name('unsafe_numeric_chunks')
    chunks = [pd.Series([LARGE], dtype='Int64'), pd.Series([1.5], dtype='Float64')]
    expected = [str(LARGE), '1.5']
    if not integer_first:
        chunks.reverse()
        expected.reverse()
    for index, chunk in enumerate(chunks):
        store.append_frame(table, pd.DataFrame({'Value': chunk}), create=index == 0)
    reference = store.ref(table)
    assert reference.logical_types['Value'] == 'text'
    assert values(reference.head(10)['Value']) == expected
    assert rows(store, table, 'Value, typeof(Value)') == [(value, 'text') for value in expected]


def test_exactly_representable_large_integer_can_mix_with_float_without_text_promotion(store):
    source = pd.Series([2**60, 1.5, None], dtype=object)
    assert infer_series_logical_type(source) == 'float'
    reference = store.from_frame(pd.DataFrame({'Value': source}), 'safe_numeric_mix')
    observed = reference.head(10)['Value']
    assert reference.logical_types['Value'] == 'float'
    assert str(observed.dtype) == 'Float64'
    assert int(observed.iloc[0]) == 2**60
    assert values(observed) == [float(2**60), 1.5, None]


def test_explicit_float_output_keeps_user_requested_float_type(store):
    table = store.new_name('explicit_float')
    source = pd.DataFrame({'Value': pd.Series([LARGE, 1.5, None], dtype=object)})
    store.append_frame(table, source, create=True, logical_types={'Value': 'float'})
    reference = store.ref(table)
    assert reference.logical_types['Value'] == 'float'
    assert str(reference.head(10)['Value'].dtype) == 'Float64'
    assert values(reference.head(10)['Value']) == [float(LARGE), 1.5, None]


def test_widening_real_storage_uses_full_python_float_text_not_sqlite_short_cast(store):
    table = store.new_name('full_float_text')
    number = 1.2345678901234567
    store.append_frame(table, pd.DataFrame({'Value': pd.Series([number, 1.0], dtype='Float64')}), create=True)
    store.append_frame(table, pd.DataFrame({'Value': pd.Series(['00123'], dtype='string')}))
    assert values(store.ref(table).head(10)['Value']) == [str(number), '1.0', '00123']


def test_boolean_text_values_keep_their_meaning_when_storage_widens_to_text(store):
    table = store.new_name('boolean_text_promotion')
    source = pd.DataFrame({'Value': pd.Series(['false', 'nein', 'TRUE', 'ja', '0', '1', None], dtype=object)})
    store.append_frame(table, source, create=True, logical_types={'Value': 'boolean'})
    assert values(store.ref(table).head(20)['Value']) == [False, False, True, True, False, True, None]
    store.append_frame(table, pd.DataFrame({'Value': pd.Series(['BUSINESS_TEXT'], dtype='string')}))
    fresh = store.ref(table)
    assert fresh.logical_types['Value'] == 'text'
    assert values(fresh.head(20)['Value']) == ['False', 'False', 'True', 'True', 'False', 'True', None, 'BUSINESS_TEXT']


@pytest.mark.parametrize('incoming', [pd.Series(['00123'], dtype='string'), pd.Series([1], dtype='Int64')])
def test_unknown_binary_storage_is_preserved_and_cannot_silently_gain_a_scalar_type(store, incoming):
    table = store.new_name('binary_contract')
    source = pd.DataFrame({'Value': pd.Series([b'\x00\xff', None], dtype=object)})
    store.append_frame(table, source, create=True)
    assert store.ref(table).logical_types == {}
    assert values(store.ref(table).head(10)['Value']) == [b'\x00\xff', None]
    assert rows(store, table, 'typeof(Value)') == [('blob',), ('null',)]
    before = table_state(store, table)
    with pytest.raises(ValueError):
        store.append_frame(table, pd.DataFrame({'Value': incoming}))
    assert table_state(store, table) == before


@pytest.mark.parametrize('first', [
    pd.Series([1, LARGE, None], dtype='Int64'),
    pd.Series([1.5, 2.5, None], dtype='Float64'),
    pd.Series([True, False, None], dtype='boolean'),
    pd.Series([date(2026, 10, 20), date(2026, 10, 21), None], dtype=object),
    pd.Series([datetime(2026, 10, 20), datetime(2026, 10, 21), None], dtype=object),
])
def test_later_text_chunk_widens_storage_before_inserting_leading_zeros(store, first):
    table = store.new_name('later_text')
    store.append_frame(table, pd.DataFrame({'Value': first}), create=True)
    previous = store.ref(table)
    store.append_frame(table, pd.DataFrame({'Value': pd.Series(['00123', 'BUSINESS_TEXT', None], dtype='string')}))
    current = store.ref(table)
    assert values(current.head(20)['Value'])[-3:] == ['00123', 'BUSINESS_TEXT', None]
    assert current.row_count == 6
    assert current.logical_types['Value'] == 'text'
    assert previous.row_count == 3, 'References remain snapshots; obtain a fresh reference after appending'
    with store.connect() as connection:
        declared = connection.execute(f'PRAGMA table_info({quote_identifier(table)})').fetchall()[0][2]
    assert declared.upper() == 'TEXT'
    assert rows(store, table, 'Value, typeof(Value)')[-3:] == [
        ('00123', 'text'), ('BUSINESS_TEXT', 'text'), (None, 'null')]


@pytest.mark.parametrize('source,kind,expected', [
    ([np.int64(LARGE), None, np.int64(LARGE + 2)], 'integer', [LARGE, None, LARGE + 2]),
    ([np.float64(1.25), None, np.float32(2.5)], 'float', [1.25, None, 2.5]),
    ([np.bool_(True), None, np.bool_(False)], 'boolean', [True, None, False]),
])
def test_numpy_scalars_in_object_columns_bind_as_native_values(store, source, kind, expected):
    reference = store.from_frame(pd.DataFrame({'Value': pd.Series(source, dtype=object)}), 'numpy_values')
    assert reference.logical_types['Value'] == kind
    assert values(reference.head(20)['Value']) == expected
    assert all(storage_class != 'blob' for (storage_class,) in rows(store, reference.table_name, 'typeof(Value)'))


def test_text_promotion_preserves_case_aliases_indices_rowids_and_display_metadata(store):
    table = store.new_name('case_aliases')
    first = pd.DataFrame({'abc': pd.Series([1, 2, 3], dtype='Int64'),
                          'ABC': pd.Series([LARGE, LARGE + 2, LARGE + 4], dtype='Int64')})
    store.append_frame(table, first, create=True, display_formats={'abc': '0', 'ABC': '0'})
    old = store.ref(table)
    physical_lower = old.physical_column('abc')
    physical_upper = old.physical_column('ABC')
    with store.connect() as connection:
        connection.execute(f'DELETE FROM {quote_identifier(table)} WHERE rowid = 2')
        connection.execute(f'CREATE INDEX keep_case_index ON {quote_identifier(table)} ({quote_identifier(physical_upper)})')
    with store.connect() as connection:
        index_sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='keep_case_index'").fetchone()[0]
    store.append_frame(table, pd.DataFrame({'abc': pd.Series([4], dtype='Int64'),
                                            'ABC': pd.Series(['00123'], dtype='string')}))
    fresh = store.ref(table)
    assert list(fresh.columns) == ['abc', 'ABC']
    assert fresh.column_aliases == old.column_aliases
    assert fresh.display_formats == old.display_formats == {'abc': '0', 'ABC': '0'}
    assert fresh.logical_types == {'abc': 'integer', 'ABC': 'text'}
    assert values(fresh.head(20)['abc']) == [1, 3, 4]
    assert values(fresh.head(20)['ABC']) == [str(LARGE), str(LARGE + 4), '00123']
    assert rows(store, table, f'rowid, {quote_identifier(physical_lower)}') == [(1, 1), (3, 3), (4, 4)]
    with store.connect() as connection:
        assert connection.execute("SELECT sql FROM sqlite_master WHERE name='keep_case_index'").fetchone()[0] == index_sql


def test_promotion_preserves_custom_trigger_and_rolls_back_failed_insert(store):
    table = store.new_name('trigger_rollback')
    store.append_frame(table, pd.DataFrame({'Value': pd.Series([1, 2], dtype='Int64')}), create=True)
    with store.connect() as connection:
        connection.execute(f'CREATE INDEX keep_index ON {quote_identifier(table)} (Value)')
        connection.execute(
            f'CREATE TRIGGER reject_block BEFORE INSERT ON {quote_identifier(table)} '
            "WHEN NEW.Value = 'BLOCK' BEGIN SELECT RAISE(ABORT, 'blocked'); END")
    before = table_state(store, table)
    with pytest.raises(sqlite3.IntegrityError, match='blocked'):
        store.append_frame(table, pd.DataFrame({'Value': pd.Series(['00123', 'BLOCK'], dtype='string')}))
    assert table_state(store, table) == before
    store.append_frame(table, pd.DataFrame({'Value': pd.Series(['00123'], dtype='string')}))
    assert values(store.ref(table).head(20)['Value']) == ['1', '2', '00123']
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name='reject_block'").fetchone()[0] == 1


def test_business_rowid_column_does_not_hide_row_identity_during_promotion(store):
    table = store.new_name('business_rowid')
    store.append_frame(table, pd.DataFrame({'rowid': pd.Series([101, 102], dtype='Int64'),
                                            'Value': pd.Series([1, 2], dtype='Int64')}), create=True)
    with store.connect() as connection:
        connection.execute(f'DELETE FROM {quote_identifier(table)} WHERE _rowid_ = 1')
    store.append_frame(table, pd.DataFrame({'rowid': pd.Series([103], dtype='Int64'),
                                            'Value': pd.Series(['00123'], dtype='string')}))
    business_rowid = quote_identifier(store.ref(table).physical_column('rowid'))
    assert rows(store, table, f'_rowid_, {business_rowid}, Value') == [(2, 102, '2'), (3, 103, '00123')]


def test_all_rowid_aliases_shadowed_cannot_be_rebuilt_silently(store):
    table = store.new_name('shadowed_rowids')
    source = pd.DataFrame({name: pd.Series([index], dtype='Int64')
                           for index, name in enumerate(['rowid', '_rowid_', 'oid', 'Value'], 1)})
    # Only a custom table bypassing the storage factory can now shadow all
    # identifiers; the factory reserves them while retaining public headers.
    with store.connect() as connection:
        connection.execute(f'CREATE TABLE {quote_identifier(table)} (rowid INTEGER, _rowid_ INTEGER, oid INTEGER, Value INTEGER)')
        connection.execute(f'INSERT INTO {quote_identifier(table)} VALUES (1, 2, 3, 4)')
    before = table_state(store, table)
    source['Value'] = pd.Series(['00123'], dtype='string')
    with pytest.raises(ValueError):
        store.append_frame(table, source)
    assert table_state(store, table) == before


@pytest.mark.parametrize('constraint', [
    'PRIMARY KEY', 'NOT NULL', 'DEFAULT 0', 'UNIQUE', 'REFERENCES other_table(Value)', 'COLLATE NOCASE',
])
def test_unsupported_constrained_tables_are_not_silently_rebuilt(store, constraint):
    table = store.new_name('constrained')
    with store.connect() as connection:
        connection.execute('CREATE TABLE other_table (Value INTEGER PRIMARY KEY)')
        connection.execute('INSERT INTO other_table VALUES (1)')
        connection.execute(f'CREATE TABLE {quote_identifier(table)} (Value INTEGER {constraint})')
    store.append_frame(table, pd.DataFrame({'Value': pd.Series([1], dtype='Int64')}))
    before = table_state(store, table)
    with pytest.raises(ValueError):
        store.append_frame(table, pd.DataFrame({'Value': pd.Series(['00123'], dtype='string')}))
    assert table_state(store, table) == before


def test_table_referenced_by_another_table_cannot_be_rebuilt_silently(store):
    table = store.new_name('referenced_parent')
    store.append_frame(table, pd.DataFrame({'Value': pd.Series([1], dtype='Int64')}), create=True)
    with store.connect() as connection:
        connection.execute(f'CREATE UNIQUE INDEX parent_value_unique ON {quote_identifier(table)} (Value)')
        connection.execute(f'CREATE TABLE child (Value INTEGER REFERENCES {quote_identifier(table)} (Value))')
        connection.execute('INSERT INTO child VALUES (1)')
    before = table_state(store, table)
    with pytest.raises(ValueError):
        store.append_frame(table, pd.DataFrame({'Value': pd.Series(['00123'], dtype='string')}))
    assert table_state(store, table) == before
    assert rows(store, 'child') == [(1,)]


@pytest.mark.parametrize('unit', ['D', 's', 'ns'])
def test_numpy_object_datetimes_are_dates_not_integer_counts(store, unit):
    text = '2026-10-20' if unit == 'D' else '2026-10-20T12:34:56'
    source = pd.Series([np.datetime64(text, unit), np.datetime64('NaT', unit)], dtype=object)
    reference = store.from_frame(pd.DataFrame({'Value': source}), 'numpy_datetime')
    observed = reference.head(10)['Value']
    assert reference.logical_types['Value'] == 'datetime'
    assert pd.Timestamp(observed.iloc[0]) == pd.Timestamp(text)
    assert pd.isna(observed.iloc[1])
    assert rows(store, reference.table_name, 'typeof(Value)') == [('text',), ('null',)]


@pytest.mark.parametrize('unit', ['D', 'ns'])
def test_numpy_timedelta_cannot_silently_become_an_integer_column(store, unit):
    table = store.new_name('reject_timedelta')
    store.append_frame(table, pd.DataFrame({'Value': pd.Series([1], dtype='Int64')}), create=True)
    before = table_state(store, table)
    with pytest.raises(ValueError, match='NumPy'):
        store.append_frame(table, pd.DataFrame({'Value': pd.Series([np.timedelta64(5, unit)], dtype=object)}))
    assert table_state(store, table) == before


@pytest.mark.parametrize('numeric_rows', [20, 500])
def test_real_excel_filter_csv_pipeline_retains_late_text_and_leading_zeros(tmp_path, numeric_rows):
    source = tmp_path / 'mixed.xlsx'
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    sheet.title = 'Data'
    sheet.append(['Filename', 'Value'])
    for index in range(numeric_rows):
        sheet.append([f'skip_{index}', index])
    sheet.append(['keep_business', 'BUSINESS_TEXT'])
    sheet.append(['keep_zeros', '00123'])
    sheet.append(['keep_empty', None])
    workbook.save(source)
    workbook.close()
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario('Mixed Excel')
    scenario['options'] = {'chunk_rows': 500}

    def task(kind, output, previous=None, **overrides):
        settings = {**copy.deepcopy(STEP_TEMPLATES[kind]), **overrides}
        return {'id': output, 'name': output, 'type': kind, 'output': output,
                'inputs': {'source': previous} if previous else {}, 'settings': settings}

    scenario['steps'] = [
        task('excel_load', 'raw', file=str(source), sheet='Data',
             discovered_columns=['Filename', 'Value'], add_source_sheet_column=False),
        task('filter_rows', 'selected', 'raw', conditions=[
            {'column': 'Filename', 'operator': 'starts_with', 'value': 'keep_'}]),
        task('csv_row_export', 'exported', 'selected', filename_column='Filename',
             selected_columns=['Value'], selected_columns_order=['Value']),
    ]
    runner = ScenarioRunner(repository, paths, scenario, run_id='mixed', output_stamp='mixed')
    try:
        result = runner.run()
        assert result['status'] == 'success', result
        assert runner.values['raw'].row_count == numeric_rows + 3
        assert values(runner.values['selected'].head(10)['Value']) == ['BUSINESS_TEXT', '00123', None]
        exported = {}
        for path in repository.results_dir(scenario['id']).rglob('*.csv'):
            with path.open(encoding='utf-8-sig', newline='') as handle:
                records = list(csv.reader(handle, delimiter=';'))
            assert records[0] == ['Value']
            exported[path.stem] = records[1]
        assert exported == {'keep_business': ['BUSINESS_TEXT'], 'keep_zeros': ['00123'], 'keep_empty': ['']}
    finally:
        runner.close()
