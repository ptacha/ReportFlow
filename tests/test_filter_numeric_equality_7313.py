"""Declared numeric equality/list filters use exact values across literal formats."""
from __future__ import annotations

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario('Numeric equality'), run_id='numeric_equality')
    try:
        yield value
    finally:
        value.close()


def filtered(runner, frame, column, operator, value, keep=True):
    source = runner._store().from_frame(frame, 'numeric_source')
    before = source.head(100)
    runner.values['source'] = source
    result = runner._filter_rows({'inputs': {'source': 'source'}, 'output': 'filtered', 'settings': {
        'conditions': [{'column': column, 'operator': operator, 'value': value}], 'keep_matches': keep}})
    pd.testing.assert_frame_equal(source.head(100), before)
    assert result.logical_types == source.logical_types
    return result.head(100)['ID'].tolist()


@pytest.mark.parametrize('column,operator,value,expected', [
    ('F', 'equals', '1,25', ['fraction']),
    ('F', 'in', ['1,25'], ['fraction']),
    ('N', 'equals', '5.0', ['whole']),
    ('N', 'in', ['5.0'], ['whole']),
    ('F', 'equals', '5.0', ['whole']),
])
def test_typed_numeric_comparison_matches_equivalent_literal_spelling(runner, column, operator, value, expected):
    frame = pd.DataFrame({'ID': pd.Series(['fraction', 'whole', 'zero', 'missing'], dtype='string'),
        'F': pd.Series([1.25, 5.0, 0.0, None], dtype='Float64'),
        'N': pd.Series([1, 5, 0, None], dtype='Int64')})
    assert filtered(runner, frame, column, operator, value) == expected


@pytest.mark.parametrize('operator,value,expected', [
    ('equals', '9007199254740993.0', ['exact']),
    ('in', ['9007199254740993.0'], ['exact']),
    ('not_equals', '9007199254740993.0', ['below', 'above', 'missing']),
])
def test_numeric_equality_keeps_large_integer_digits_and_negative_null_contract(runner, operator, value, expected):
    frame = pd.DataFrame({'ID': pd.Series(['below', 'exact', 'above', 'missing'], dtype='string'),
        'N': pd.Series([9007199254740992, 9007199254740993, 9007199254740994, None], dtype='Int64')})
    assert filtered(runner, frame, 'N', operator, value) == expected


@pytest.mark.parametrize('operator,value', [
    ('equals', 'invalid'), ('not_equals', 'invalid'),
    ('in', ['invalid']), ('in', ['invalid', '1,0']), ('in', ['1', ' ']),
])
def test_invalid_numeric_literals_and_mixed_lists_are_rejected_before_filtering(runner, operator, value):
    frame = pd.DataFrame({'ID': pd.Series(['one', 'missing'], dtype='string'),
                          'N': pd.Series([1, None], dtype='Int64')})
    with pytest.raises(ValueError, match='endliche Zahl'):
        filtered(runner, frame, 'N', operator, value)


@pytest.mark.parametrize('operator,value,expected', [
    ('equals', '', ['missing']), ('not_equals', '', ['one']), ('in', [''], ['missing']),
    ('in', ['1', ''], ['one', 'missing']),
])
def test_explicit_empty_numeric_literal_or_list_item_preserves_missing_contract(runner, operator, value, expected):
    frame = pd.DataFrame({'ID': pd.Series(['one', 'missing'], dtype='string'),
                          'N': pd.Series([1, None], dtype='Int64')})
    assert filtered(runner, frame, 'N', operator, value) == expected


def test_text_barcodes_and_punctuation_remain_literal(runner):
    frame = pd.DataFrame({'ID': pd.Series(['padded', 'plain', 'comma', 'semicolon'], dtype='string'),
                          'Code': pd.Series(['00123', '123', '1,25', 'A;B'], dtype='string')})
    assert filtered(runner, frame, 'Code', 'equals', '123') == ['plain']
    assert filtered(runner, frame, 'Code', 'in', ['00123', '1,25', 'A;B']) == ['padded', 'comma', 'semicolon']


def test_scalar_legacy_list_still_splits_commas_and_json_numeric_list_does_not(runner):
    frame = pd.DataFrame({'ID': pd.Series(['one', 'twenty_five', 'fraction'], dtype='string'),
                          'F': pd.Series([1.0, 25.0, 1.25], dtype='Float64')})
    assert filtered(runner, frame, 'F', 'in', '1,25') == ['one', 'twenty_five']
    assert filtered(runner, frame, 'F', 'in', ['1,25']) == ['fraction']


def test_boolean_canonical_filtering_is_unchanged(runner):
    frame = pd.DataFrame({'ID': pd.Series(['yes', 'no', 'missing'], dtype='string'),
                          'B': pd.Series([True, False, None], dtype='boolean')})
    assert filtered(runner, frame, 'B', 'equals', 'true') == ['yes']
    assert filtered(runner, frame, 'B', 'not_equals', 'false') == ['yes', 'missing']
