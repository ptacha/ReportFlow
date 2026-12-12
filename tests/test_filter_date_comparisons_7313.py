"""Typed date filters honor calendar literals without numeric/text coercion."""
from __future__ import annotations

import copy
from datetime import date, datetime

import pandas as pd
import pytest

from app.core.filter_comparison import date_filter_bounds, date_filter_mask
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario('Date filter'), run_id='filter_dates')
    try:
        yield value
    finally:
        value.close()


def test_user_october_range_accepts_german_bounds_and_both_boundary_dates():
    series = pd.Series([date(2026, 9, 30), date(2026, 10, 1), date(2026, 10, 15),
                        date(2026, 10, 31), date(2026, 11, 1), None], dtype=object)
    assert date_filter_mask(series, 'between', '01.10.2026', '31.10.2026', logical_type='date').tolist() == [False, True, True, True, False, False]


@pytest.mark.parametrize('operator,expected', [
    ('equals', [False, True, True, True, False, False]),
    ('not_equals', [True, False, False, False, True, True]),
    ('less', [True, False, False, False, False, False]),
    ('less_equal', [True, True, True, True, False, False]),
    ('greater', [False, False, False, False, True, False]),
    ('greater_equal', [False, True, True, True, True, False]),
])
def test_datetime_day_literal_has_consistent_calendar_comparisons(operator, expected):
    values = pd.Series([datetime(2026, 10, 30, 23, 59, 59), datetime(2026, 10, 31),
                        datetime(2026, 10, 31, 12), datetime(2026, 10, 31, 23, 59, 59, 999999),
                        datetime(2026, 11, 1), pd.NaT])
    assert date_filter_mask(values, operator, '31.10.2026').tolist() == expected


def test_datetime_between_upper_date_includes_final_microsecond_but_not_next_day():
    values = pd.Series([datetime(2026, 10, 1), datetime(2026, 10, 31, 23, 59, 59, 999999),
                        datetime(2026, 11, 1), pd.NaT])
    assert date_filter_mask(values, 'between', '2026-10-01', '31.10.2026').tolist() == [True, True, False, False]


def test_datetime_explicit_time_is_an_exact_instant_not_a_whole_day():
    values = pd.Series([datetime(2026, 10, 31, 12), datetime(2026, 10, 31, 12, 0, 0, 123456),
                        datetime(2026, 10, 31, 13), pd.NaT])
    assert date_filter_mask(values, 'equals', '31.10.2026 12:00:00.123456').tolist() == [False, True, False, False]
    assert date_filter_mask(values, 'between', '2026-10-31T12:00:00', '2026-10-31T12:00:00.123456').tolist() == [True, True, False, False]
    assert date_filter_mask(values, 'between', '31.10.2026 12:00:00.123456', '31.10.2026').tolist() == [False, True, True, False]


def test_typed_date_equals_and_in_accept_german_iso_and_day_first_ambiguity():
    values = pd.Series([date(2026, 2, 1), date(2026, 1, 2), date(2026, 10, 31), None], dtype=object)
    assert date_filter_mask(values, 'equals', '01.02.2026', logical_type='date').tolist() == [True, False, False, False]
    assert date_filter_mask(values, 'in', ['01.02.2026', '2026-10-31'], logical_type='date').tolist() == [True, False, True, False]


@pytest.mark.parametrize('operator,value,value2', [
    ('between', '01.10.2026', '31.02.2026'),
    ('between', '31.10.2026', '01.10.2026'),
    ('equals', '10/01/2026', None),
    ('in', ['01.10.2026', 'invalid'], None),
    ('greater', '', None),
])
def test_invalid_or_reversed_date_literals_fail_even_for_empty_source(runner, operator, value, value2):
    table = runner._store().new_name('empty_dates')
    runner._store().append_frame(table, pd.DataFrame({'D': pd.Series([], dtype=object)}), create=True, logical_types={'D': 'date'})
    runner.values['source'] = runner._store().ref(table)
    with pytest.raises(ValueError, match='Filterung:'):
        runner._filter_rows({'inputs': {'source': 'source'}, 'output': 'filtered', 'settings': {
            'conditions': [{'column': 'D', 'operator': operator, 'value': value, 'value2': value2}]}})


def test_legacy_date_aliases_keep_old_after_instant_and_flexible_text_dates():
    values = pd.Series(['31.10.2026 12:00:00', '01.11.2026', None])
    assert date_filter_mask(values, 'date_after', '31.10.2026').tolist() == [True, True, False]
    assert date_filter_mask(values, 'date_before', '01.11.2026').tolist() == [True, False, False]
    assert date_filter_mask(values, 'date_between', '31.10.2026', '31.10.2026').tolist() == [True, False, False]
    native_dates = pd.Series([date(2026, 10, 31), date(2026, 11, 1), None], dtype=object)
    assert date_filter_mask(native_dates, 'date_before', '31.10.2026 12:00:00', logical_type='date').tolist() == [True, False, False]


def test_precision_and_timezone_boundaries_are_not_silently_truncated_or_converted():
    with pytest.raises(ValueError, match='Nanosekunden'):
        date_filter_bounds('equals', '2026-10-31T12:00:00.123456789')
    exact = pd.Series([datetime(2026, 10, 31, 12, 0, 0, 123456)])
    assert date_filter_mask(exact, 'equals', '2026-10-31T12:00:00.123456000').tolist() == [True]
    with pytest.raises(ValueError, match='Zeitzone'):
        date_filter_mask(exact, 'equals', '2026-10-31T12:00:00.123456+02:00')
    aware = pd.Series([pd.Timestamp('2026-10-31T12:00:00+02:00')])
    assert date_filter_mask(aware, 'between', '31.10.2026', '31.10.2026').tolist() == [True]


def test_text_in_literal_list_preserves_comma_semicolon_and_leading_zeros(runner):
    frame = pd.DataFrame({'Code': pd.Series(['00123', '123', 'A,B', 'A;B', None], dtype='string')})
    mask = runner._condition_mask(frame, {'column': 'Code', 'operator': 'in', 'value': ['00123', 'A,B', 'A;B']},
                                  logical_types={'Code': 'text'})
    assert mask.tolist() == [True, False, True, True, False]


@pytest.mark.parametrize('keep_matches,expected_ids', [(True, ['start', 'middle', 'end']), (False, ['before', 'after', 'missing'])])
def test_real_csv_conversion_filter_preview_and_export_reconcile_record_balance(tmp_path, keep_matches, expected_ids):
    source = tmp_path / 'dates.csv'
    source.write_text('ID;D;Code\nbefore;30.09.2026;001\nstart;01.10.2026;002\n'
                      'middle;15.10.2026;003\nend;31.10.2026;004\nafter;01.11.2026;005\nmissing;;006\n', encoding='utf-8-sig')
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario('October filter')
    def task(kind, name, inputs=None, **overrides):
        settings = copy.deepcopy(STEP_TEMPLATES[kind])
        settings.update(overrides)
        return {'id': name, 'name': name, 'type': kind, 'output': name, 'inputs': inputs or {}, 'settings': settings}
    scenario['steps'] = [
        task('csv_load', 'input', file=str(source), csv_format_mode='manual', delimiter=';', encoding='utf-8-sig', discovered_columns=['ID', 'D', 'Code']),
        task('convert_data_type', 'typed', {'source': 'input'}, rules=[{'column': 'D', 'operations': ['to_date']}]),
        task('filter_rows', 'filtered', {'source': 'typed'}, conditions=[{'column': 'D', 'operator': 'between', 'value': '01.10.2026', 'value2': '31.10.2026'}], keep_matches=keep_matches),
        task('excel_export', 'excel', {'source': 'filtered'}, output_file_name=str(tmp_path / 'out.xlsx'), overwrite=True, include_run_info=False,
             sheets=[{'input': 'source', 'sheet_name': 'Data', 'selected_columns': ['ID', 'D', 'Code']}]),
    ]
    preview = ScenarioRunner(repository, paths, scenario, run_id='date_preview')
    try:
        result = preview.preview('filtered', row_limit=20)
        assert result['status'] in {'success', 'warning'}, result
        assert result['preview_frame']['ID'].tolist() == expected_ids
        assert preview.values['filtered'].logical_types['D'] == 'date'
    finally:
        preview.close()
    full = ScenarioRunner(repository, paths, scenario, run_id='date_full')
    try:
        result = full.run()
        assert result['status'] == 'success', result
        assert full.values['filtered'].head(20)['ID'].tolist() == expected_ids
        assert full.values['filtered'].logical_types['D'] == 'date'
        assert result['datensatzbilanz']['status'] == 'OK', result['datensatzbilanz']
        assert (tmp_path / 'out.xlsx').is_file()
    finally:
        full.close()
