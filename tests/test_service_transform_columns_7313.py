"""Generated transform columns retain a reserved, collision-safe service name."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.system_columns import QUELLDATEI, QUELLTABELLE, service_column_name
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    obj = ScenarioRunner(ScenarioRepository(paths), paths,
                         {'id': 'service_transforms', 'name': 'Service columns', 'steps': [], 'options': {}},
                         run_id='service_transforms')
    try:
        yield obj
    finally:
        obj.close()


def sources(runner, business_name):
    frames = {
        'left': pd.DataFrame({'ID': ['A'], business_name: ['BUSINESS-A']}),
        'right': pd.DataFrame({'ID': ['B'], business_name: ['BUSINESS-B']}),
    }
    for name, frame in frames.items():
        runner.values[name] = runner._persist_tabular_value(frame, name)
    return {name: list(frame.columns) for name, frame in frames.items()}


def append_step(enabled=True):
    return {
        'id': 'append', 'type': 'append_tables', 'name': 'Append', 'output': 'appended',
        'inputs': {'source_1': 'left', 'source_2': 'right'},
        'settings': {**deepcopy(STEP_TEMPLATES['append_tables']), 'add_source_table_column': enabled},
    }


def consolidate_step(enabled=True):
    return {
        'id': 'consolidate', 'type': 'multi_source_consolidate', 'name': 'Consolidate',
        'output': 'consolidated', 'inputs': {'source_1': 'left', 'source_2': 'right'},
        'settings': {**deepcopy(STEP_TEMPLATES['multi_source_consolidate']),
                     'keys': [{'source_1': 'ID', 'source_2': 'ID'}], 'key_scope': 'all',
                     'prefix_source_columns': False,
                     'add_source_proof_column': enabled},
    }


@pytest.mark.parametrize('business_name,generated', [
    ('Quelltabelle', '_Service.Quelltabelle'),
    ('_Service.Quelltabelle', '_Service.Quelltabelle_2'),
    ('_service.quelltabelle', '_Service.Quelltabelle_2'),
])
def test_append_service_name_matches_schema_and_never_overwrites_business_values(runner, business_name, generated):
    schemas = sources(runner, business_name)
    step = append_step()
    expected = infer_step_schema(step, schemas)
    outcome = runner._append_tables(step)
    frame = outcome.value.head(10)
    assert list(frame.columns) == expected == ['ID', business_name, generated]
    assert frame[business_name].tolist() == ['BUSINESS-A', 'BUSINESS-B']
    assert frame[generated].tolist() == ['left', 'right']
    assert outcome.value.logical_types[generated] == 'text'


@pytest.mark.parametrize('business_name,generated', [
    ('Datenquellen', '_Service.Datenquellen'),
    ('_Service.Datenquellen', '_Service.Datenquellen_2'),
    ('_service.datenquellen', '_Service.Datenquellen_2'),
])
def test_consolidation_proof_matches_schema_and_preserves_business_values(runner, business_name, generated):
    schemas = sources(runner, business_name)
    step = consolidate_step()
    expected = infer_step_schema(step, schemas)
    outcome = runner._multi_source_consolidate(step)
    frame = outcome.value.head(10)
    assert list(frame.columns) == expected == ['ID', business_name, generated]
    assert frame[business_name].tolist() == ['BUSINESS-A', 'BUSINESS-B']
    assert frame[generated].tolist() == ['left', 'right']
    assert outcome.value.logical_types[generated] == 'text'


@pytest.mark.parametrize('builder,handler,business_name', [
    (append_step, '_append_tables', 'Quelltabelle'),
    (consolidate_step, '_multi_source_consolidate', 'Datenquellen'),
])
def test_disabled_optional_service_columns_are_not_added(runner, builder, handler, business_name):
    schemas = sources(runner, business_name)
    step = builder(False)
    frame = getattr(runner, handler)(step).value.head(10)
    assert list(frame.columns) == infer_step_schema(step, schemas) == ['ID', business_name]


def test_metadata_schema_reserves_unselected_raw_source_columns():
    step = {
        'type': 'csv_merge', 'output': 'csv', 'inputs': {},
        'settings': {'discovered_columns': ['ID', QUELLDATEI], 'selected_columns': ['ID'],
                     'add_source_file_column': True},
    }
    assert infer_step_schema(step, {}) == ['ID', QUELLDATEI + '_2']


@pytest.mark.parametrize('unify_keys', [False, True])
def test_source_prefix_keeps_service_namespace_outermost(runner, unify_keys):
    frames = {
        'left': pd.DataFrame({'ID': ['A'], QUELLDATEI: ['left.csv'], 'Name': ['Alpha']}),
        'right': pd.DataFrame({'ID': ['A'], QUELLDATEI: ['right.csv'], 'Name': ['Beta']}),
    }
    for name, frame in frames.items():
        runner.values[name] = runner._persist_tabular_value(frame, name)
    step = consolidate_step(False)
    step['settings'].update({
        'prefix_source_columns': True, 'merge_key_columns': unify_keys,
        'source_column_prefixes': {'source_1': 'Billing', 'source_2': 'Reference'},
    })
    schemas = {name: list(frame.columns) for name, frame in frames.items()}
    predicted = infer_step_schema(step, schemas)
    frame = runner._multi_source_consolidate(step).value.head(10)
    assert list(frame.columns) == predicted
    assert frame['_Service.Billing.Quelldatei'].tolist() == ['left.csv']
    assert frame['_Service.Reference.Quelldatei'].tolist() == ['right.csv']
    assert frame['Billing.Name'].tolist() == ['Alpha']
    assert frame['Reference.Name'].tolist() == ['Beta']
    assert not any('._Service.' in column for column in frame.columns)


def test_custom_audit_result_name_remains_user_defined():
    step = {'type': 'data_audit', 'inputs': {'source': 'data'},
            'settings': {'result_column': 'Eigene Prüfung'}}
    assert infer_step_schema(step, {'data': ['ID']}) == ['ID', 'Eigene Prüfung']


def test_xml_schema_preserves_tag_names_and_adds_service_metadata():
    step = {
        'type': 'xml_read', 'output': 'xml', 'inputs': {},
        'settings': {'discovered_xml_paths': ['Quelldatei', 'ID'],
                     'add_source_file_column': True, 'add_source_path_column': False,
                     'add_archive_columns': False},
    }
    assert infer_step_schema(step, {}) == ['Quelldatei', 'ID', QUELLDATEI]


def test_transform_service_column_survives_saved_excel_and_downstream_source(runner, tmp_path):
    sources(runner, 'Quelltabelle')
    appended = runner._append_tables(append_step()).value
    runner.values['appended'] = appended
    columns = ['ID', 'Quelltabelle', QUELLTABELLE]
    step = {
        'id': 'excel', 'type': 'excel_export', 'output': 'saved', 'inputs': {'source': 'appended'},
        'settings': {**deepcopy(STEP_TEMPLATES['excel_export']),
                     'output_file_name': str(tmp_path/'service.xlsx'), 'overwrite': True,
                     'include_run_info': False,
                     'sheets': [{'input': 'source', 'sheet_name': 'Daten', 'selected_columns': columns}]},
    }
    outcome = runner._excel_export(step)
    book = import_openpyxl().load_workbook(outcome.result_file, read_only=True, data_only=True)
    try:
        assert list(next(book['Daten'].iter_rows(values_only=True))) == columns
    finally:
        book.close()
    downstream = outcome.value.head(10)
    assert list(downstream.columns) == columns
    assert downstream['Quelltabelle'].tolist() == ['BUSINESS-A', 'BUSINESS-B']
    assert downstream[QUELLTABELLE].tolist() == ['left', 'right']
