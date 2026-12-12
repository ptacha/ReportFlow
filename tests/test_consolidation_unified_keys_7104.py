"""Regression cases for unified consolidation keys and honest short statistics."""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.core.consolidation_settings import unified_key_output_columns
from app.core.scenario_validation import validate_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.system_columns import service_column_name


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, {'id': 'unify', 'name': 'Test', 'steps': [], 'options': {}}, run_id='unify')
    try:
        yield runner
    finally:
        runner.close()


def _table(runner, label, data):
    runner.values[label] = runner._persist_tabular_value(pd.DataFrame(data), label)


def _step(keys=None, settings=None, out='merged'):
    s = copy.deepcopy(STEP_TEMPLATES['multi_source_consolidate'])
    s['prefix_source_columns'] = False
    s['keys'] = keys or [{'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'}]
    s.update(settings or {})
    return {'id': out, 'name': 'Konsolidierung', 'type': 'multi_source_consolidate',
            'inputs': {'source_1': 'one', 'source_2': 'two', 'source_3': 'three'},
            'output': out, 'settings': s}


def _frame(runner, step):
    outcome = runner._multi_source_consolidate(step)
    return outcome, outcome.value.head(50)


def test_template_default_and_old_scenarios_remain_compatible(runner):
    assert STEP_TEMPLATES['multi_source_consolidate']['merge_key_columns'] is True
    _table(runner, 'one', {'Dateiname': ['A.pdf'], 'Status': ['OK']})
    _table(runner, 'two', {'Datei': ['A.pdf'], 'Status': ['OK']})
    _table(runner, 'three', {'Filename': ['A.pdf'], 'Status': ['OK']})
    expected = {'one': ['Dateiname', 'Status'], 'two': ['Datei', 'Status'], 'three': ['Filename', 'Status']}
    step = _step()
    assert infer_step_schema(step, expected) == ['Dateiname', 'Status']
    merged, merged_df = _frame(runner, step)
    assert list(merged_df.columns) == ['Dateiname', 'Status']
    assert merged_df.iloc[0]['Dateiname'] == 'A.pdf'
    assert 'Nach Regeln ausgeschlossene Datensätze: 0' in merged.message
    old_step = _step(settings={'merge_key_columns': False}, out='old')
    old_step['settings'].pop('merge_key_columns')
    assert infer_step_schema(old_step, expected) == ['Dateiname', 'Status', 'Datei', 'Filename']
    _, old_df = _frame(runner, old_step)
    assert list(old_df.columns) == ['Dateiname', 'Status', 'Datei', 'Filename']
    assert old_df.iloc[0]['Datei'] == 'A.pdf'


def test_key_value_originates_from_second_or_third_when_first_missing(runner):
    _table(runner, 'one', {'Dateiname': [' A.PDF '], 'Status': ['Neu'], 'Nur_1': ['X']})
    _table(runner, 'two', {'Datei': ['a.pdf', 'B.pdf'], 'Status': ['Geprüft', 'Offen'], 'Nur_2': ['Y', 'Z']})
    _table(runner, 'three', {'Filename': [' A.pdf ', 'B.PDF', 'C.pdf'], 'Status': ['Fertig', 'Offen', 'Neu'], 'Nur_3': ['Q', 'W', 'T']})
    out, frame = _frame(runner, _step(settings={
        'key_transformations': ['trim', 'lowercase'], 'value_conflict': 'join_unique',
        'separator_mode': 'semicolon', 'add_source_proof_column': True,
    }))
    assert out.value.row_count == 3
    assert list(frame.columns) == ['Dateiname', 'Status', 'Nur_1', 'Nur_2', 'Nur_3', service_column_name('Datenquellen')]
    assert frame['Dateiname'].tolist() == [' A.PDF ', 'B.pdf', 'C.pdf']
    assert frame.iloc[0]['Status'] == 'Neu; Geprüft; Fertig'
    assert frame.iloc[1]['Nur_2'] == 'Z'
    assert frame.iloc[2]['Nur_3'] == 'T'
    assert 'Eingabezeilen: 6' in out.message
    assert 'zusammengeführt: 3' in out.message
    assert 'Nach Regeln ausgeschlossene Datensätze: 0' in out.message
    assert 'Ergebniszeilen: 3' in out.message


def test_common_key_accurate_statistics_and_unified_columns(runner):
    _table(runner, 'one', {'Dateiname': ['A', 'B', 'E'], 'Status': ['OK', 'Neu', 'Neu']})
    _table(runner, 'two', {'Datei': ['A', 'B', 'C'], 'Status': ['OK', 'Neu', 'Neu']})
    _table(runner, 'three', {'Filename': ['A', 'C', 'D'], 'Status': ['OK', 'Neu', 'Neu']})
    outcome, frame = _frame(runner, _step(settings={'key_scope': 'common'}))
    assert outcome.value.row_count == 1
    assert list(frame.columns) == ['Dateiname', 'Status']
    assert frame['Dateiname'].tolist() == ['A']
    assert 'Eingabezeilen: 9' in outcome.message
    assert 'zusammengeführt: 2' in outcome.message
    assert 'Nach Regeln ausgeschlossene Datensätze: 6' in outcome.message
    assert 'Ergebniszeilen: 1' in outcome.message


def test_common_no_matching_key_reports_all_excluded(runner):
    _table(runner, 'one', {'Dateiname': ['A'], 'S1': ['X']})
    _table(runner, 'two', {'Datei': ['B'], 'S2': ['Y']})
    _table(runner, 'three', {'Filename': ['C'], 'S3': ['Z']})
    outcome, frame = _frame(runner, _step(settings={'key_scope': 'common'}))
    assert outcome.value.row_count == 0
    assert 'zusammengeführt: 0' in outcome.message
    assert 'Nach Regeln ausgeschlossene Datensätze: 3' in outcome.message


def test_composite_key_creates_two_columns_with_first_names(runner):
    keys = [
        {'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'},
        {'source_1': 'Ordner', 'source_2': 'Folder', 'source_3': 'Verzeichnis'},
    ]
    _table(runner, 'one', {'Dateiname': ['A.pdf'], 'Ordner': ['Berlin'], 'One': [1]})
    _table(runner, 'two', {'Datei': ['A.pdf', 'A.pdf'], 'Folder': ['Berlin', 'Hamburg'], 'Two': [2, 3]})
    _table(runner, 'three', {'Filename': ['A.pdf'], 'Verzeichnis': ['Hamburg'], 'Three': [4]})
    schema = {
        'one': ['Dateiname', 'Ordner', 'One'],
        'two': ['Datei', 'Folder', 'Two'],
        'three': ['Filename', 'Verzeichnis', 'Three'],
    }
    step = _step(keys, settings={'key_scope': 'all'})
    assert infer_step_schema(step, schema) == ['Dateiname', 'Ordner', 'One', 'Two', 'Three']
    outcome, frame = _frame(runner, step)
    assert outcome.value.row_count == 2
    assert list(frame.columns) == ['Dateiname', 'Ordner', 'One', 'Two', 'Three']
    assert frame['Ordner'].tolist() == ['Berlin', 'Hamburg']
    assert frame['Two'].tolist() == [2, 3]


@pytest.mark.parametrize('mode,expected', [
    ('first', 'Neu'), ('last', 'Fertig'), ('join_unique', 'Neu; Fertig'),
])
def test_value_conflict_modes_unchanged_after_unification(runner, mode, expected):
    _table(runner, 'one', {'Dateiname': ['X'], 'Status': ['Neu']})
    _table(runner, 'two', {'Datei': ['X'], 'Status': [None]})
    _table(runner, 'three', {'Filename': ['X'], 'Status': ['Fertig']})
    _, frame = _frame(runner, _step(settings={'value_conflict': mode, 'separator_mode': 'semicolon'}))
    assert frame.iloc[0]['Status'] == expected


def test_duplicate_first_source_mapping_is_rejected(runner):
    keys = [
        {'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'},
        {'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'},
    ]
    with pytest.raises(ValueError, match='eindeutig zugeordnet'):
        unified_key_output_columns(keys, ['source_1', 'source_2', 'source_3'])
    _table(runner, 'one', {'Dateiname': ['X']})
    _table(runner, 'two', {'Datei': ['X']})
    _table(runner, 'three', {'Filename': ['X']})
    with pytest.raises(ValueError, match='eindeutig zugeordnet'):
        runner._multi_source_consolidate(_step(keys))


def test_gui_label_and_description_without_gui_dependency():
    root = Path(__file__).parents[1]
    ui = (root / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    assert 'Schlüsselspalten im Ergebnis nur einmal ausgeben (Namen aus der ersten Tabelle)' in ui
    assert '"merge_key_columns",' in ui
    assert '7.5.1.1' in (root / 'app/branding.py').read_text(encoding='utf-8')


def test_non_key_with_same_name_as_foreign_key_is_detected(runner):
    # Dateiname in source 2 is a regular field, while it is the key of source 1.
    # Silently removing it would lose user data.
    _table(runner, 'one', {'Dateiname': ['A'], 'S1': ['ok']})
    _table(runner, 'two', {'Datei': ['A'], 'Dateiname': ['unrelated'], 'S2': ['x']})
    _table(runner, 'three', {'Filename': ['A'], 'S3': ['y']})
    with pytest.raises(ValueError, match='keine zugeordnete Schlüsselspalte'):
        runner._multi_source_consolidate(_step())

    # Legacy mode still supports the old visible columns and merge semantics.
    legacy, df = _frame(runner, _step(settings={'merge_key_columns': False}, out='legacy'))
    assert legacy.value.row_count == 1
    assert 'Dateiname' in df.columns
    assert 'Datei' in df.columns


def test_scenario_check_detects_unified_key_column_collision():
    from app.core.scenario_analysis import _column_reference_issues

    def source(name, cols):
        return {
            'id': name, 'name': name, 'type': 'csv_load', 'inputs': {}, 'output': name,
            'settings': {'file': f'{name}.csv', 'discovered_columns': cols},
        }

    steps = [
        source('one', ['Dateiname', 'S1']),
        source('two', ['Datei', 'Dateiname', 'S2']),
        source('three', ['Filename', 'S3']),
        _step(),
    ]
    issues = _column_reference_issues({'steps': steps})
    assert any(i.code == 'consolidation_key_column_conflict' for i in issues)


def test_scenario_check_rejects_duplicated_first_source_key_mapping():
    keys = [
        {'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'},
        {'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'},
    ]
    steps = [
        {'name': name, 'type': 'csv_load', 'inputs': {}, 'output': name,
         'settings': {'file': f'{name}.csv'}}
        for name in ('one', 'two', 'three')
    ] + [_step(keys)]
    errors = validate_scenario({'steps': steps}, require_export=False)
    assert any('eindeutig zugeordnet' in error for error in errors)


@pytest.mark.parametrize('scope, expected_rows, merged, excluded', [
    ('all', 3500, 2500, 0), ('common', 500, 1000, 4500),
])
def test_six_thousand_mixed_source_rows_with_unified_keys_and_stats(
    runner, scope, expected_rows, merged, excluded,
):
    for label, start, key in (
        ('one', 0, 'Dateiname'),
        ('two', 1000, 'Datei'),
        ('three', 1500, 'Filename'),
    ):
        frame = {
            key: [f'FILE_{i:05d}.PDF' for i in range(start, start + 2000)],
            f'Only_{label}': [f'{label}_{i}' for i in range(2000)],
        }
        _table(runner, label, frame)
    outcome = runner._multi_source_consolidate(_step(settings={'key_scope': scope}))
    assert outcome.value.row_count == expected_rows
    assert list(outcome.value.columns) == ['Dateiname', 'Only_one', 'Only_two', 'Only_three']
    assert f'zusammengeführt: {merged}' in outcome.message
    assert f'Nach Regeln ausgeschlossene Datensätze: {excluded}' in outcome.message
