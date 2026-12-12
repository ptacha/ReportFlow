"""Character-count filters explain date operands and validate before reading rows."""
from __future__ import annotations

import copy
from datetime import date
import json

import pandas as pd
import pytest

from app.core.filter_comparison import length_filter_bounds
from app.core.scenario_validation import validate_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario('Length filters'), run_id='length_filters')
    try:
        yield value
    finally:
        value.close()


@pytest.mark.parametrize('raw,expected', [('0', 0), ('2', 2), ('2.0', 2), ('2e0', 2), (' 2 ', 2), (2.0, 2), (True, 1), (False, 0)])
def test_existing_float_spellings_and_zero_character_counts_are_accepted(raw, expected):
    assert length_filter_bounds('length_equals', raw, column='Code') == [expected]


@pytest.mark.parametrize('raw', [-1, 1.5, float('nan'), float('inf'), None, pd.NA, '', '1,0', 10 ** 1000])
def test_invalid_counts_have_operator_column_and_expected_value_context(raw):
    with pytest.raises(ValueError) as error:
        length_filter_bounds('length_greater', raw, column='Code')
    message = str(error.value)
    assert 'Zeichenanzahl größer als' in message and 'Spalte \"Code\"' in message
    assert 'Wert' in message and 'nichtnegative ganze Zeichenanzahl' in message and 'z. B. 10' in message
    assert 'Datumsbereiche' not in message


@pytest.mark.parametrize('raw', ['01.10.2026', '2026-10-01', '2026-10-01T12:00:00'])
def test_date_like_length_operand_suggests_the_ordinary_date_range_operator(raw):
    with pytest.raises(ValueError) as error:
        length_filter_bounds('length_between', raw, '31.10.2026', column='Datum')
    message = str(error.value)
    assert 'Zeichenanzahl zwischen' in message and 'Spalte \"Datum\"' in message and 'Von' in message
    assert 'Datumsbereiche' in message and 'Zwischen (einschließlich)' in message


def test_range_error_identifies_second_field_and_range_order_is_preserved():
    assert length_filter_bounds('length_between', '10.0', '2') == [10, 2]
    with pytest.raises(ValueError) as error:
        length_filter_bounds('length_between', '2.0', '31.10.2026', column='Datum')
    assert 'Bis' in str(error.value) and 'Spalte \"Datum\"' in str(error.value)


@pytest.mark.parametrize('operator,value,value2,expected', [
    ('length_equals', '2.0', None, ['two']),
    ('length_not_equals', '2.0', None, ['missing', 'five', 'ten']),
    ('length_greater', 2, None, ['five', 'ten']),
    ('length_greater_equal', 2, None, ['two', 'five', 'ten']),
    ('length_less', 2, None, ['missing']),
    ('length_less_equal', 2, None, ['missing', 'two']),
    ('length_between', '10.0', '2', ['two', 'five', 'ten']),
])
def test_valid_character_count_predicates_keep_existing_inclusive_and_null_semantics(runner, operator, value, value2, expected):
    frame = pd.DataFrame({'ID': ['missing', 'two', 'five', 'ten'], 'Code': pd.Series([None, 'AB', '00123', 'abcdefghij'], dtype='string')})
    mask = runner._condition_mask(frame, {'column': 'Code', 'operator': operator, 'value': value, 'value2': value2})
    assert frame.loc[mask, 'ID'].tolist() == expected


def test_typed_dates_still_allow_character_counts_without_turning_them_into_date_ranges(runner):
    frame = pd.DataFrame({'ID': ['october', 'november', 'missing'], 'Datum': pd.Series([date(2026, 10, 31), date(2026, 11, 1), None], dtype=object)})
    source = runner._store().from_frame(frame, 'typed_dates')
    runner.values['source'] = source
    result = runner._filter_rows({'inputs': {'source': 'source'}, 'output': 'filtered', 'settings': {
        'conditions': [{'column': 'Datum', 'operator': 'length_equals', 'value': '10.0'}]}})
    assert result.head(20)['ID'].tolist() == ['october', 'november']
    assert result.logical_types['Datum'] == source.logical_types['Datum'] == 'date'
    assert result.head(20)['Datum'].tolist() == [date(2026, 10, 31), date(2026, 11, 1)]
    assert source.head(20)['ID'].tolist() == ['october', 'november', 'missing']
    actual = runner._condition_mask(frame, {'column': 'Datum', 'operator': 'between', 'value': '01.10.2026', 'value2': '31.10.2026'}, logical_types={'Datum': 'date'})
    assert frame.loc[actual, 'ID'].tolist() == ['october']


@pytest.mark.parametrize('value,value2,field', [('01.10.2026', '31.10.2026', 'Von'), ('0', '-1', 'Bis')])
def test_empty_table_rejects_invalid_length_operands_before_entering_chunk_transform(runner, monkeypatch, value, value2, field):
    table = runner._store().new_name('empty_dates')
    runner._store().append_frame(table, pd.DataFrame({'Datum': pd.Series([], dtype=object)}), create=True, logical_types={'Datum': 'date'})
    runner.values['source'] = runner._store().ref(table)
    def no_chunks(*args, **kwargs):
        pytest.fail('Invalid length operands must fail before chunk transformation')
    monkeypatch.setattr(runner, '_transform_table_chunks', no_chunks)
    with pytest.raises(ValueError) as error:
        runner._filter_rows({'inputs': {'source': 'source'}, 'output': 'filtered', 'settings': {
            'conditions': [{'column': 'Datum', 'operator': 'length_between', 'value': value, 'value2': value2}]}})
    assert field in str(error.value) and 'Spalte \"Datum\"' in str(error.value)


def scenario_with_condition(condition):
    settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    settings.update(file='not_read_during_validation.csv', discovered_columns=['Datum'], selected_columns=['Datum'])
    return {'id': 'length_preflight', 'name': 'Length preflight', 'steps': [
        {'id': 'source', 'name': 'Source', 'type': 'csv_load', 'output': 'raw', 'inputs': {}, 'settings': settings},
        {'id': 'filter', 'name': 'Length check', 'type': 'filter_rows', 'output': 'filtered', 'inputs': {'source': 'raw'},
         'settings': {'conditions': [condition]}},
    ]}


@pytest.mark.parametrize('value,value2,field', [('01.10.2026', '31.10.2026', 'Von'), ('2.0', 'bad', 'Bis')])
def test_saved_scenario_validation_reports_invalid_length_settings_without_loading_source(value, value2, field):
    scenario = scenario_with_condition({'column': 'Datum', 'operator': 'length_between', 'value': value, 'value2': value2})
    saved = json.loads(json.dumps(scenario))
    errors = validate_scenario(saved, require_export=False)
    assert len(errors) == 1, errors
    assert errors[0].startswith('Length check: Filterung:') and 'Zeichenanzahl zwischen' in errors[0]
    assert 'Spalte \"Datum\"' in errors[0] and field in errors[0]
    assert saved == scenario


@pytest.mark.parametrize('operator,value,value2', [('length_equals', '2.0', None), ('length_between', '10', '0'), ('between', '01.10.2026', '31.10.2026')])
def test_scenario_validation_keeps_valid_lengths_and_ordinary_date_conditions(operator, value, value2):
    scenario = scenario_with_condition({'column': 'Datum', 'operator': operator, 'value': value, 'value2': value2})
    if operator == 'between':
        # Raw CSV is TEXT. The declared DATE conversion is required for calendar
        # bounds; do not silently infer a date type from the filter literals.
        assert any('endliche Zahl' in error for error in validate_scenario(scenario, require_export=False))
        conversion = copy.deepcopy(STEP_TEMPLATES['convert_data_type'])
        conversion['rules'] = [{'column': 'Datum', 'operations': ['to_date']}]
        scenario['steps'].insert(1, {'id': 'typed', 'name': 'Date conversion', 'type': 'convert_data_type',
            'inputs': {'source': 'raw'}, 'output': 'typed', 'settings': conversion})
        scenario['steps'][2]['inputs']['source'] = 'typed'
    assert validate_scenario(scenario, require_export=False) == []
