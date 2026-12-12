"""Generated diagnostics use the service namespace without replacing business data."""
from __future__ import annotations

from copy import deepcopy

import pandas as pd
import pytest

from app.conversion_errors import conversion_error_diagnostic_columns, conversion_error_schema
from app.core.execution import StepOutcome
from app.paths import AppPaths
from app.provenance import (
    PROVENANCE_PUBLIC_NAMES, PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW,
    attach_provenance, expose_provenance_record, provenance_public_mapping,
)
from app.runner import ScenarioRunner
from app.schema import output_schemas_for_step
from app.source_exclusions import EXCLUDED_SCHEMA
from app.storage import ScenarioRepository
from app.system_columns import QUELLDATEI, service_column_name
from app.task_catalog import STEP_TEMPLATES
from app.xml_outputs import XML_REJECTED_SCHEMA


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    value = ScenarioRunner(ScenarioRepository(paths), paths, {
        'id': 'service_diagnostics', 'name': 'Service diagnostics', 'steps': [], 'options': {},
    }, run_id='service_diagnostics')
    try:
        yield value
    finally:
        value.close()


def test_excluded_report_headers_and_values_use_service_names(runner, tmp_path):
    source = tmp_path/'source'
    source.mkdir()
    skipped = source/'skip.txt'
    skipped.write_text('skip')
    (source/'keep.txt').write_text('keep')
    step = {'id': 'files', 'type': 'file_list', 'output': 'files', 'inputs': {}, 'settings': {
        'source_directory': str(source), 'recursive': False, 'include_extensions': ['txt'],
        'excluded_paths': [{'type': 'file', 'path': str(skipped)}], 'excluded_output': 'excluded',
    }}
    outcome = runner._file_list(step)
    assert isinstance(outcome, StepOutcome)
    frame = outcome.extras['excluded'].head(10)
    assert list(frame.columns) == ['_Service.Typ', '_Service.Pfad', '_Service.Ausschlussgrund']
    assert frame.iloc[0].tolist() == ['Datei', str(skipped), 'Datei ausgeschlossen']
    assert output_schemas_for_step(step, list(outcome.value.columns), {})['excluded'] == EXCLUDED_SCHEMA


def test_empty_excluded_report_still_has_prefixed_schema(runner, tmp_path):
    source = tmp_path/'empty_source'
    source.mkdir()
    outcome = runner._file_list({'type': 'file_list', 'output': 'files', 'settings': {
        'source_directory': str(source), 'excluded_output': 'excluded',
    }})
    assert isinstance(outcome, StepOutcome)
    assert outcome.extras['excluded'].row_count == 0
    assert list(outcome.extras['excluded'].columns) == EXCLUDED_SCHEMA
    assert all(column.startswith('_Service.') for column in EXCLUDED_SCHEMA)


def test_xml_rejection_report_preserves_coordinates_under_prefixed_headers(runner, tmp_path):
    source = tmp_path/'xml_bad'
    source.mkdir()
    bad = source/'bad.xml'
    bad.write_text('<Root><Value></Root>')
    step = {'id': 'xml', 'type': 'xml_read', 'output': 'data', 'inputs': {}, 'settings': {
        **deepcopy(STEP_TEMPLATES['xml_read']), 'source_directory': str(source),
        'rejected_output': 'rejected',
    }}
    outcome = runner._xml_read(step)
    frame = outcome.extras['rejected'].head(10)
    assert list(frame.columns) == XML_REJECTED_SCHEMA
    assert all(column.startswith('_Service.') for column in frame.columns)
    assert frame.iloc[0]['_Service.Dateiname'] == 'bad.xml'
    assert frame.iloc[0]['_Service.Dateipfad'] == str(bad)
    assert frame.iloc[0]['_Service.Grund']
    assert output_schemas_for_step(step, list(outcome.value.columns), {})['rejected'] == XML_REJECTED_SCHEMA


def test_xml_data_tags_and_service_collision_survive_import(runner, tmp_path):
    source = tmp_path/'xml_good'
    source.mkdir()
    path = source/'data.xml'
    path.write_text('<Root><Quelldatei>business</Quelldatei>'
                    '<_Service.Quelldatei>old service</_Service.Quelldatei></Root>')
    outcome = runner._xml_read({'type': 'xml_read', 'output': 'data', 'inputs': {}, 'settings': {
        **deepcopy(STEP_TEMPLATES['xml_read']), 'source_directory': str(source),
        'prefix_to_remove': 'Root', 'add_source_path_column': False, 'add_archive_columns': False,
        'rejected_output': 'rejected',
    }})
    frame = outcome.value.head(10)
    assert frame.iloc[0]['Quelldatei'] == 'business'
    assert frame.iloc[0]['_Service.Quelldatei'] == 'old service'
    assert frame.iloc[0]['_Service.Quelldatei_2'] == path.name
    assert QUELLDATEI == '_Service.Quelldatei'


def test_provenance_public_mapping_uses_namespace_and_keeps_business_columns():
    public = PROVENANCE_PUBLIC_NAMES[PROVENANCE_SOURCE_FILE]
    record = {
        'ReportFlow_Quelldatei': 'business raw', public: 'business namespaced',
        PROVENANCE_SOURCE_FILE: 'actual.csv', PROVENANCE_SOURCE_ROW: 9,
    }
    mapping = provenance_public_mapping(record)
    assert mapping[PROVENANCE_SOURCE_FILE] == '_Service.ReportFlow_Quelldatei_2'
    exposed = expose_provenance_record(record)
    assert exposed['ReportFlow_Quelldatei'] == 'business raw'
    assert exposed[public] == 'business namespaced'
    assert exposed[mapping[PROVENANCE_SOURCE_FILE]] == 'actual.csv'
    assert exposed['_Service.ReportFlow_Quellzeile'] == 9
    assert PROVENANCE_SOURCE_FILE not in exposed


def test_conversion_error_table_keeps_source_and_collision_free_diagnostics(runner):
    frame = attach_provenance(pd.DataFrame({
        'Value': ['bad', '12'], 'ReportFlow_Spalte': ['plain business', 'valid business'],
        '_Service.ReportFlow_Spalte': ['namespaced business', 'valid namespaced'],
    }), source_file='input.csv', source_path='input.csv', source_rows=[3, 4])
    source = runner._store().from_frame(frame, 'source')
    runner.values['source'] = source
    step = {'id': 'convert', 'type': 'convert_data_type', 'output': 'converted',
            'inputs': {'source': 'source'}, 'settings': {
        **deepcopy(STEP_TEMPLATES['convert_data_type']),
        'rules': [{'column': 'Value', 'operations': ['to_integer']}],
        'conversion_error_mode': 'separate', 'conversion_error_output': 'errors',
    }}
    outcome = runner._convert_data_types(step)
    assert isinstance(outcome, StepOutcome)
    errors = outcome.extras['errors']
    actual = errors.head(10)
    assert list(actual.columns) == conversion_error_schema(source.columns)
    assert actual.iloc[0]['ReportFlow_Spalte'] == 'plain business'
    assert actual.iloc[0]['_Service.ReportFlow_Spalte'] == 'namespaced business'
    assert actual.iloc[0]['_Service.ReportFlow_Spalte_2'] == 'Value'
    assert actual.iloc[0]['_Service.ReportFlow_Wert'] == 'bad'
    assert actual.iloc[0]['_Service.ReportFlow_Quelldatei'] == 'input.csv'
    assert actual.iloc[0]['_Service.ReportFlow_Quellzeile'] == 3
    assert errors.logical_types['_Service.ReportFlow_Quellzeile'] == 'integer'
    assert outcome.value.head(10)['Value'].tolist() == [12]


@pytest.mark.parametrize('business_name', ['_Service.CSV-Dateiname', '_service.csv-dateiname'])
def test_csv_preview_filename_is_prefixed_and_does_not_replace_source(runner, business_name):
    runner.preview_mode = True
    runner.values['source'] = runner._store().from_frame(pd.DataFrame({
        'ID': ['document'], business_name: ['business value'],
    }), 'source')
    step = {'id': 'csv', 'type': 'csv_row_export', 'output': 'csv',
            'inputs': {'source': 'source'}, 'settings': {
        **deepcopy(STEP_TEMPLATES['csv_row_export']), 'filename_column': 'ID',
        'selected_columns': ['ID', business_name],
    }}
    result = runner._csv_row_export(step)
    preview = result.value
    assert preview.iloc[0][business_name] == 'business value'
    assert preview.iloc[0]['_Service.CSV-Dateiname_2'] == 'document.csv'
    assert preview.columns[0] == '_Service.CSV-Dateiname_2'


def test_conversion_diagnostic_aliases_reserve_case_insensitive_names():
    aliases = conversion_error_diagnostic_columns([
        '_service.reportflow_wert', '_Service.ReportFlow_Wert_2', 'ReportFlow_Wert',
    ])
    assert aliases['value'] == '_Service.ReportFlow_Wert_3'
    assert all(name.startswith('_Service.') for name in aliases.values())
    assert service_column_name('_Service.ReportFlow_Wert') == '_Service.ReportFlow_Wert'
