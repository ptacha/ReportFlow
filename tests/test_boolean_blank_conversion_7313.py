"""Blank Boolean inputs stay nullable through real CSV conversion and filtering."""
from __future__ import annotations

import copy
import csv
import hashlib

import numpy as np
import pandas as pd
import pytest

from app.conversion_errors import conversion_error_diagnostic_columns
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario('CSV Boolean blanks'), run_id='bool_blank')
    try:
        yield value
    finally:
        value.close()


def imported_csv(runner, tmp_path, rows):
    fixture = tmp_path / 'input.csv'
    with fixture.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=';', quoting=csv.QUOTE_ALL)
        writer.writerow(['ID', 'Flag', 'Code'])
        writer.writerows([(ident, value, '00123') for ident, value in rows])
    settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    settings.update(file=str(fixture), csv_format_mode='manual', encoding='utf-8-sig', delimiter=';',
                    discovered_columns=['ID', 'Flag', 'Code'], selected_columns=['ID', 'Flag', 'Code'])
    source = runner._execute_step({'id': 'load', 'type': 'csv_load', 'inputs': {},
                                   'output': 'raw', 'settings': settings}).value
    runner.values['raw'] = source
    assert source.logical_types['Flag'] == 'text'
    assert source.head(100)['Flag'].tolist() == [value for _ident, value in rows]
    return fixture, source


def convert(runner, mode):
    settings = copy.deepcopy(STEP_TEMPLATES['convert_data_type'])
    settings.update(rules=[{'column': 'Flag', 'operations': ['to_boolean']}],
                    conversion_error_mode=mode,
                    conversion_error_output='rejected' if mode == 'separate' else '')
    return runner._execute_step({'id': 'convert', 'type': 'convert_data_type', 'inputs': {'source': 'raw'},
                                 'output': 'typed', 'settings': settings})


def filtered_ids(runner, operator, value=''):
    result = runner._filter_rows({'id': 'filter_' + operator, 'type': 'filter_rows',
        'inputs': {'source': 'typed'}, 'output': 'filtered_' + operator,
        'settings': {'case_sensitive': False, 'conditions': [{'column': 'Flag', 'operator': operator, 'value': value}]}})
    assert result.logical_types['Flag'] == 'boolean'
    return result.head(100)['ID'].tolist()


def assert_boolean_values(reference, expected):
    assert reference.logical_types['Flag'] == 'boolean'
    series = reference.head(100)['Flag']
    assert str(series.dtype) == 'boolean'
    assert [None if pd.isna(value) else bool(value) for value in series.array] == expected
    assert all(pd.isna(value) or isinstance(value, (bool, np.bool_)) for value in series.array)
    assert reference.head(100)['Code'].tolist() == ['00123'] * len(expected)


@pytest.mark.parametrize('mode', ['error', 'empty', 'separate'])
def test_real_csv_boolean_aliases_and_whitespace_remain_nullable_in_every_mode(runner, tmp_path, mode):
    rows = [('true', 'true'), ('false', 'false'), ('ja', 'ja'), ('nein', 'nein'),
            ('one', '1'), ('zero', '0'), ('wahr', 'wahr'), ('falsch', 'falsch'),
            ('yes', 'yes'), ('no', 'no'), ('mixed', '  TRUE  '),
            ('blank', ''), ('spaces', '   '), ('tabs', ' \t '), ('nbsp', '\u00a0')]
    fixture, source = imported_csv(runner, tmp_path, rows)
    before = source.head(100).copy(deep=True)
    source_hash = hashlib.sha256(fixture.read_bytes()).hexdigest()

    outcome = convert(runner, mode)
    runner.values['typed'] = outcome.value
    assert_boolean_values(outcome.value, [True, False, True, False, True, False, True, False,
                                          True, False, True, None, None, None, None])
    if mode == 'separate':
        assert outcome.extras['rejected'].row_count == 0
    assert filtered_ids(runner, 'empty') == ['blank', 'spaces', 'tabs', 'nbsp']
    assert filtered_ids(runner, 'equals', 'true') == ['true', 'ja', 'one', 'wahr', 'yes', 'mixed']
    assert filtered_ids(runner, 'equals', 'false') == ['false', 'nein', 'zero', 'falsch', 'no']
    assert filtered_ids(runner, 'not_empty') == [ident for ident, _value in rows[:11]]
    pd.testing.assert_frame_equal(source.head(100), before)
    assert hashlib.sha256(fixture.read_bytes()).hexdigest() == source_hash


@pytest.mark.parametrize('mode', ['error', 'empty', 'separate'])
def test_real_csv_nonempty_invalid_boolean_keeps_error_mode_policy(runner, tmp_path, mode):
    rows = [('blank', ''), ('space', ' \t '), ('good', 'ja'), ('bad', 'abc'), ('false', 'nein')]
    _fixture, source = imported_csv(runner, tmp_path, rows)
    before = source.head(100).copy(deep=True)
    if mode == 'error':
        with pytest.raises(ValueError) as error:
            convert(runner, mode)
        assert '"abc"' in str(error.value)
        assert 'Flag' in str(error.value) and 'Eingabezeile 4' in str(error.value)
    else:
        outcome = convert(runner, mode)
        runner.values['typed'] = outcome.value
        assert_boolean_values(outcome.value, [None, None, True, None, False] if mode == 'empty'
                              else [None, None, True, False])
        expected_empty_ids = ['blank', 'space', 'bad'] if mode == 'empty' else ['blank', 'space']
        assert filtered_ids(runner, 'empty') == expected_empty_ids
        assert filtered_ids(runner, 'equals', 'true') == ['good']
        if mode == 'separate':
            rejected = outcome.extras['rejected'].head(100)
            diagnostics = conversion_error_diagnostic_columns(source.columns)
            assert rejected['ID'].tolist() == ['bad']
            assert rejected['Flag'].tolist() == ['abc']
            assert rejected[diagnostics['value']].tolist() == ['abc']
            assert rejected[diagnostics['column']].tolist() == ['Flag']
            assert rejected[diagnostics['row']].tolist() == [4]
    pd.testing.assert_frame_equal(source.head(100), before)
