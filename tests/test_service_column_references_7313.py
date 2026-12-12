"""Saved references follow proven producer columns, never matching user text."""
from __future__ import annotations

from copy import deepcopy
import json
import zipfile

import pytest

from app.paths import AppPaths
from app.json_store import JsonStore
from app.runner import ScenarioRunner
from app.service_column_migration import (
    SERVICE_COLUMN_NAMESPACE_VERSION, SERVICE_COLUMN_NAMESPACE_VERSION_KEY,
    migrate_service_column_references,
)
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def step(kind, output, source=None, **settings):
    return {
        'id': output, 'name': output, 'type': kind, 'output': output,
        'inputs': {'source': source} if source else {}, 'schema': [], 'settings': settings,
    }


def export(output, source, columns, **settings):
    return step('excel_export', output, source,
                sheets=[{'input': 'source', 'sheet_name': 'Daten',
                         'selected_columns': columns, 'selected_columns_order': columns}], **settings)


def scenario(*steps):
    return {'id': 'migration', 'name': 'Migration', 'options': {}, 'steps': list(steps)}


def run_scenario(tmp_path, configured, expected_status='success'):
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths, configured, run_id='migration')
    result = runner.run()
    assert result['status'] == expected_status, result
    return runner


def test_old_file_list_filter_excel_runs_and_preserves_explicit_alias(tmp_path):
    source = tmp_path/'source'
    source.mkdir()
    (source/'Dateiname.txt').write_text('keep')
    (source/'other.txt').write_text('skip')
    listing = step('file_list', 'files', source_directory=str(source), include_extensions=['.txt'])
    filtered = step('filter_rows', 'selected', 'files',
                    conditions=[{'column': 'Dateiname', 'operator': 'contains', 'value': 'Dateiname'}])
    excel = export('excel', 'selected', ['Dateiname', 'Vollständiger Pfad'],
                   output_file_name=str(tmp_path/'result.xlsx'), overwrite=True, include_run_info=False)
    excel['settings']['sheets'][0]['rename_columns'] = {'Dateiname': 'Dateiname'}
    original = scenario(listing, filtered, excel)
    saved = deepcopy(original)
    migrated = migrate_service_column_references(original)
    assert original == saved
    assert migrated['steps'][1]['settings']['conditions'] == [
        {'column': '_Service.Dateiname', 'operator': 'contains', 'value': 'Dateiname'}]
    sheet = migrated['steps'][2]['settings']['sheets'][0]
    assert sheet['selected_columns'] == ['_Service.Dateiname', '_Service.Vollständiger Pfad']
    assert sheet['rename_columns'] == {'_Service.Dateiname': 'Dateiname'}
    assert migrate_service_column_references(migrated) == migrated
    runner = run_scenario(tmp_path, migrated)
    try:
        from app.excel_compat import import_openpyxl
        book = import_openpyxl().load_workbook(tmp_path/'result.xlsx', read_only=True, data_only=True)
        try:
            assert list(book['Daten'].values) == [
                ('Dateiname', '_Service.Vollständiger Pfad'), ('Dateiname.txt', str(source/'Dateiname.txt'))]
        finally:
            book.close()
    finally:
        runner.close()


def test_zip_to_xml_metadata_collision_runs_and_keeps_xml_business_tag(tmp_path):
    source = tmp_path/'source'
    source.mkdir()
    archive = source/'data.zip'
    with zipfile.ZipFile(archive, 'w') as zipped:
        zipped.writestr('nested/data.xml', '<Root><Id>0001</Id><Quelldatei>business</Quelldatei></Root>')
    listing = step('zip_content', 'members', source_directory=str(source))
    xml = step('xml_read', 'xml', 'members', **{
        **deepcopy(STEP_TEMPLATES['xml_read']), 'prefix_to_remove': 'Root',
        'discovered_xml_paths': ['Id', 'Quelldatei'], 'rejected_output': 'rejected',
    })
    excel = export('excel', 'xml', ['Id', 'Quelldatei', 'Quelldatei_Quelle', 'Archivpfad', 'Pfad im Archiv'],
                   output_file_name=str(tmp_path/'result.xlsx'), overwrite=True, include_run_info=False)
    migrated = migrate_service_column_references(scenario(listing, xml, excel))
    columns = migrated['steps'][2]['settings']['sheets'][0]['selected_columns']
    assert columns == ['Id', 'Quelldatei', '_Service.Quelldatei', '_Service.Archivpfad', '_Service.Pfad im Archiv']
    assert migrate_service_column_references(migrated) == migrated
    runner = run_scenario(tmp_path, migrated)
    try:
        frame = runner.values['xml'].head(5)
        assert frame['Quelldatei'].tolist() == ['business']
        assert frame['_Service.Quelldatei'].tolist() == ['data.xml']
        assert frame['_Service.Archivpfad'].tolist() == [str(archive)]
    finally:
        runner.close()


@pytest.mark.parametrize('raw_name', ['Quelldatei', 'Dateiname', '_Service.Quelldatei'])
def test_csv_business_header_never_migrates_even_when_metadata_enabled(raw_name):
    loaded = step('csv_load', 'raw', discovered_columns=['ID', raw_name], add_source_file_column=True)
    filtered = step('filter_rows', 'filtered', 'raw', conditions=[{
        'column': raw_name, 'operator': 'equals', 'value': 'Quelldatei'}])
    migrated = migrate_service_column_references(scenario(loaded, filtered))
    assert migrated['steps'][1]['settings']['conditions'][0] == {
        'column': raw_name, 'operator': 'equals', 'value': 'Quelldatei'}


def test_tabular_metadata_not_present_in_business_headers_is_migrated():
    loaded = step('csv_load', 'raw', discovered_columns=['ID'], add_source_file_column=True)
    filtered = step('filter_rows', 'filtered', 'raw', conditions=[{'column': 'Quelldatei', 'value': 'Quelldatei'}])
    migrated = migrate_service_column_references(scenario(loaded, filtered))
    assert migrated['steps'][1]['settings']['conditions'] == [
        {'column': '_Service.Quelldatei', 'value': 'Quelldatei'}]


@pytest.mark.parametrize('raw_columns,expected', [
    (['ID'], '_Service.Quellblatt'), (['ID', 'Quellblatt'], 'Quellblatt'),
])
def test_legacy_all_sheet_excel_default_metadata_is_producer_aware(raw_columns, expected):
    loaded = step('excel_load', 'raw', discovered_columns=raw_columns, all_sheets=True)
    excel = export('excel', 'raw', ['Quellblatt'])
    migrated = migrate_service_column_references(scenario(loaded, excel))
    assert migrated['steps'][1]['settings']['sheets'][0]['selected_columns'] == [expected]


def test_join_rewrites_only_matching_input_role_and_tracks_suffix_and_unmatched_outputs():
    listing = step('file_list', 'files')
    raw = step('csv_load', 'raw', discovered_columns=['Dateiname', 'ID'])
    joined = step('data_join', 'joined',
                  keys=[{'left_column': 'Dateiname', 'right_column': 'Dateiname'}],
                  left_columns_mode='selected', left_columns=['Dateiname'],
                  right_columns_mode='selected', right_columns=['Dateiname', 'ID'],
                  unmatched_output='missing_files', right_unmatched_output='missing_raw')
    joined['inputs'] = {'left': 'files', 'right': 'raw'}
    downstream = step('sort_rows', 'sorted', 'joined', columns=[{'column': 'Dateiname_right'}])
    missing = export('missing', 'missing_files', ['Dateiname'])
    business = export('business', 'missing_raw', ['Dateiname'])
    migrated = migrate_service_column_references(scenario(listing, raw, joined, downstream, missing, business))
    configured = migrated['steps'][2]['settings']
    assert configured['keys'] == [{'left_column': '_Service.Dateiname', 'right_column': 'Dateiname'}]
    assert configured['left_columns'] == ['_Service.Dateiname']
    assert configured['right_columns'] == ['Dateiname', 'ID']
    assert migrated['steps'][3]['settings']['columns'] == [{'column': 'Dateiname'}]
    assert migrated['steps'][4]['settings']['sheets'][0]['selected_columns'] == ['_Service.Dateiname']
    assert migrated['steps'][5]['settings']['sheets'][0]['selected_columns'] == ['Dateiname']


def test_generated_extra_outputs_propagate_into_consumers():
    listing = step('file_list', 'files', excluded_output='excluded')
    sorting = step('sort_rows', 'sorted', 'excluded', columns=[{'column': 'Pfad'}])
    excel = export('excel', 'sorted', ['Typ', 'Pfad', 'Ausschlussgrund'])
    migrated = migrate_service_column_references(scenario(listing, sorting, excel))
    assert migrated['steps'][1]['settings']['columns'] == [{'column': '_Service.Pfad'}]
    assert migrated['steps'][2]['settings']['sheets'][0]['selected_columns'] == [
        '_Service.Typ', '_Service.Pfad', '_Service.Ausschlussgrund']


def test_custom_targets_literal_values_and_configured_output_names_are_preserved():
    listing = step('file_list', 'Dateiname')
    concat = step('concat_column_values', 'concatenated', 'Dateiname',
                  columns=['Dateiname'], columns_order=['Dateiname'], target_column='Dateiname',
                  separator_custom='Dateiname', keep_source_columns=True)
    audit = step('data_audit', 'audited', 'concatenated', result_column='Auditprobleme',
                 rules=[{'column': 'Dateiname', 'condition': 'fixed_value', 'value': 'Dateiname'}])
    replacement = step('replace_column_values', 'replaced', 'audited',
                       rules=[{'column': 'Vollständiger Pfad', 'target_column': 'Quelldatei',
                               'search_value': 'Dateiname', 'replacement_value': 'Quelldatei'}])
    exported = step('csv_row_export', 'exported', 'replaced', filename_column='Vollständiger Pfad',
                    selected_columns=['Vollständiger Pfad', 'Dateiname', 'Quelldatei'],
                    selected_columns_order=['Dateiname', 'Vollständiger Pfad', 'Quelldatei'])
    migrated = migrate_service_column_references(scenario(listing, concat, audit, replacement, exported))
    assert migrated['steps'][0]['output'] == 'Dateiname'
    assert migrated['steps'][1]['inputs']['source'] == 'Dateiname'
    configured = migrated['steps'][1]['settings']
    assert configured['columns'] == configured['columns_order'] == ['_Service.Dateiname']
    assert configured['target_column'] == configured['separator_custom'] == 'Dateiname'
    assert migrated['steps'][2]['settings']['rules'][0] == {
        'column': 'Dateiname', 'condition': 'fixed_value', 'value': 'Dateiname'}
    assert migrated['steps'][2]['settings']['result_column'] == 'Auditprobleme'
    assert migrated['steps'][3]['settings']['rules'][0] == {
        'column': '_Service.Vollständiger Pfad', 'target_column': 'Quelldatei',
        'search_value': 'Dateiname', 'replacement_value': 'Quelldatei'}
    assert migrated['steps'][4]['settings']['filename_column'] == '_Service.Vollständiger Pfad'
    assert migrated['steps'][4]['settings']['selected_columns'] == [
        '_Service.Vollständiger Pfad', 'Dateiname', 'Quelldatei']
    assert migrate_service_column_references(migrated) == migrated


def test_default_audit_generated_column_migrates_but_explicit_old_name_does_not():
    loaded = step('csv_load', 'raw', discovered_columns=['ID'])
    audit = step('data_audit', 'audited', 'raw', rules=[])
    explicit = step('data_audit', 'custom', 'raw', result_column='Auditprobleme', rules=[])
    generated_export = export('generated_export', 'audited', ['Auditprobleme'])
    custom_export = export('custom_export', 'custom', ['Auditprobleme'])
    migrated = migrate_service_column_references(scenario(loaded, audit, explicit, generated_export, custom_export))
    assert migrated['steps'][3]['settings']['sheets'][0]['selected_columns'] == ['_Service.Auditprobleme']
    assert migrated['steps'][4]['settings']['sheets'][0]['selected_columns'] == ['Auditprobleme']


def test_consolidation_prefix_keeps_service_namespace_outermost():
    first = step('csv_load', 'first', discovered_columns=['ID'], add_source_file_column=True)
    second = step('csv_load', 'second', discovered_columns=['ID'], add_source_file_column=True)
    consolidated = step('multi_source_consolidate', 'consolidated',
                        keys=[{'source_1': 'ID', 'source_2': 'ID'}],
                        prefix_source_columns=True, merge_key_columns=True,
                        source_column_prefixes={'source_1': 'Billing', 'source_2': 'Reference'},
                        add_source_proof_column=True)
    consolidated['inputs'] = {'source_1': 'first', 'source_2': 'second'}
    excel = export('excel', 'consolidated', ['ID', 'Billing.Quelldatei', 'Reference.Quelldatei', 'Datenquellen'])
    migrated = migrate_service_column_references(scenario(first, second, consolidated, excel))
    assert migrated['steps'][3]['settings']['sheets'][0]['selected_columns'] == [
        'ID', '_Service.Billing.Quelldatei', '_Service.Reference.Quelldatei', '_Service.Datenquellen']
    assert migrate_service_column_references(migrated) == migrated


def test_consolidation_legacy_prefix_tracks_raw_namespaced_business_and_generated_metadata():
    loaded = step('csv_load', 'raw', discovered_columns=['ID', '_Service.Quelldatei'],
                  add_source_file_column=True)
    consolidated = step('multi_source_consolidate', 'consolidated',
                        keys=[{'source_1': 'ID'}], prefix_source_columns=True, merge_key_columns=True,
                        source_column_prefixes={'source_1': 'Billing'})
    consolidated['inputs'] = {'source_1': 'raw'}
    excel = export('excel', 'consolidated', ['ID', 'Billing._Service.Quelldatei', 'Billing.Quelldatei'])
    excel['settings']['sheets'][0]['rename_columns'] = {
        'Billing._Service.Quelldatei': 'Billing._Service.Quelldatei'}
    migrated = migrate_service_column_references(scenario(loaded, consolidated, excel))
    configured = migrated['steps'][2]['settings']['sheets'][0]
    assert configured['selected_columns'] == [
        'ID', '_Service.Billing.Quelldatei', '_Service.Billing.Quelldatei_2']
    assert configured['rename_columns'] == {'_Service.Billing.Quelldatei': 'Billing._Service.Quelldatei'}
    assert migrate_service_column_references(migrated) == migrated


def test_pdf_path_and_calculation_column_references_only():
    listing = step('file_list', 'files')
    calculation = step('calculated_or_conditional_column', 'calculated', 'files', calculations=[{
        'name': 'Quelldatei', 'rows': [{'kind': 'column', 'column': 'Dateiname'},
                                    {'kind': 'value', 'value': 'Dateiname'}]}])
    pdf = step('pdf_page_count', 'pdf', 'calculated', path_column='Vollständiger Pfad')
    migrated = migrate_service_column_references(scenario(listing, calculation, pdf))
    configured = migrated['steps'][1]['settings']['calculations'][0]
    assert configured['name'] == 'Quelldatei'
    assert configured['rows'] == [{'kind': 'column', 'column': '_Service.Dateiname'},
                                  {'kind': 'value', 'value': 'Dateiname'}]
    assert migrated['steps'][2]['settings']['path_column'] == '_Service.Vollständiger Pfad'


def test_conversion_error_collision_preserves_business_field_and_migrates_old_diagnostic_alias():
    loaded = step('csv_load', 'raw', discovered_columns=['Value', 'ReportFlow_Spalte'])
    conversion = step('convert_data_type', 'converted', 'raw',
                      rules=[{'column': 'Value', 'operations': ['to_integer']}],
                      conversion_error_mode='separate', conversion_error_output='errors')
    excel = export('excel', 'errors', ['ReportFlow_Spalte', 'ReportFlow_Spalte_2', 'ReportFlow_Fehler'])
    migrated = migrate_service_column_references(scenario(loaded, conversion, excel))
    assert migrated['steps'][2]['settings']['sheets'][0]['selected_columns'] == [
        'ReportFlow_Spalte', '_Service.ReportFlow_Spalte', '_Service.ReportFlow_Fehler']
    assert migrate_service_column_references(migrated) == migrated


@pytest.mark.parametrize('kind,business,old_generated,new_generated,flag', [
    ('append_tables', 'Quelltabelle', 'Quelltabelle_2', '_Service.Quelltabelle', 'add_source_table_column'),
    ('multi_source_consolidate', 'Datenquellen', 'Datenquellen_x', '_Service.Datenquellen', 'add_source_proof_column'),
])
def test_transform_generated_collision_alias_never_replaces_business_field(kind, business, old_generated,
                                                                         new_generated, flag):
    loaded = step('csv_load', 'raw', discovered_columns=['ID', business])
    transformed = step(kind, 'transformed', **{flag: True})
    transformed['inputs'] = {'source_1': 'raw'}
    excel = export('excel', 'transformed', ['ID', business, old_generated])
    migrated = migrate_service_column_references(scenario(loaded, transformed, excel))
    assert migrated['steps'][2]['settings']['sheets'][0]['selected_columns'] == ['ID', business, new_generated]
    assert migrate_service_column_references(migrated) == migrated


def test_legacy_single_sheet_alias_keys_migrate_and_values_stay_user_defined():
    listing = step('file_list', 'files')
    excel = step('excel_export', 'excel', 'files', selected_columns=['Dateiname'],
                 selected_columns_order=['Dateiname'], rename_columns={'Dateiname': 'Quelldatei'})
    migrated = migrate_service_column_references(scenario(listing, excel))
    assert migrated['steps'][1]['settings']['selected_columns'] == ['_Service.Dateiname']
    assert migrated['steps'][1]['settings']['selected_columns_order'] == ['_Service.Dateiname']
    assert migrated['steps'][1]['settings']['rename_columns'] == {'_Service.Dateiname': 'Quelldatei'}


def test_each_excel_sheet_and_passthrough_tracks_its_own_source():
    listing = step('file_list', 'files')
    raw = step('csv_load', 'raw', discovered_columns=['Dateiname'])
    excel = step('excel_export', 'excel', sheets=[
        {'input': 'source', 'sheet_name': 'Generated', 'selected_columns': ['Dateiname']},
        {'input': 'sheet_2', 'sheet_name': 'Business', 'selected_columns': ['Dateiname']},
    ])
    excel['inputs'] = {'source': 'files', 'sheet_2': 'raw'}
    first = step('filter_rows', 'first', 'excel', conditions=[{'column': 'Dateiname'}])
    second = step('filter_rows', 'second', 'excel__sheet_2', conditions=[{'column': 'Dateiname'}])
    migrated = migrate_service_column_references(scenario(listing, raw, excel, first, second))
    assert migrated['steps'][2]['settings']['sheets'][0]['selected_columns'] == ['_Service.Dateiname']
    assert migrated['steps'][2]['settings']['sheets'][1]['selected_columns'] == ['Dateiname']
    assert migrated['steps'][3]['settings']['conditions'] == [{'column': '_Service.Dateiname'}]
    assert migrated['steps'][4]['settings']['conditions'] == [{'column': 'Dateiname'}]
    assert migrate_service_column_references(migrated) == migrated


def legacy_repository(tmp_path):
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    repo = ScenarioRepository(paths)
    configured = scenario(step('file_list', 'files'), step(
        'filter_rows', 'filtered', 'files', conditions=[{'column': 'Dateiname', 'value': 'Dateiname'}]))
    configured.update(scenario_revision=7, created_at='2026-10-01T12:00:00',
                      updated_at='2026-10-01T12:00:00', revision_created_at='2026-10-01T12:00:00')
    configured = repo.path_migration.normalize(configured, 'scenario', configured['id'])
    repo._ensure_structure(configured['id'])
    primary = repo.scenario_dir(configured['id'])/'scenario.json'
    JsonStore.write_atomic(primary, configured, backup=False)
    return repo, configured, primary


def test_repository_get_and_list_migrate_in_memory_and_preserve_legacy_file(tmp_path):
    repo, original, primary = legacy_repository(tmp_path)
    before = primary.read_bytes()
    loaded = repo.get_scenario(original['id'])
    listed = repo.list_scenarios()
    assert loaded['steps'][1]['settings']['conditions'] == [
        {'column': '_Service.Dateiname', 'value': 'Dateiname'}]
    assert listed[0]['steps'][1]['settings']['conditions'] == loaded['steps'][1]['settings']['conditions']
    assert loaded['scenario_revision'] == listed[0]['scenario_revision'] == 7
    assert primary.read_bytes() == before
    assert list(repo.versions_dir(original['id']).glob('*.json')) == []


def test_repository_save_versions_legacy_payload_before_persisting_migration(tmp_path):
    repo, original, primary = legacy_repository(tmp_path)
    loaded = repo.get_scenario(original['id'])
    repo.save_scenario(loaded)
    current = json.loads(primary.read_text(encoding='utf-8'))
    snapshots = [json.loads(path.read_text(encoding='utf-8'))
                 for path in sorted(repo.versions_dir(original['id']).glob('*.json'))]
    assert [snapshot['scenario_revision'] for snapshot in snapshots] == [7, 8]
    assert snapshots[0]['steps'][1]['settings']['conditions'] == [
        {'column': 'Dateiname', 'value': 'Dateiname'}]
    assert snapshots[1]['steps'][1]['settings']['conditions'] == [
        {'column': '_Service.Dateiname', 'value': 'Dateiname'}]
    assert current['scenario_revision'] == loaded['scenario_revision'] == 8
    snapshot_bytes = {path: path.read_bytes() for path in repo.versions_dir(original['id']).glob('*.json')}
    repo.save_scenario(repo.get_scenario(original['id']))
    assert {path: path.read_bytes() for path in repo.versions_dir(original['id']).glob('*.json')} == snapshot_bytes
    assert repo.get_scenario(original['id'])['scenario_revision'] == 8


def test_direct_runner_migrates_raw_old_chain_without_mutating_caller(tmp_path):
    source = tmp_path/'source'
    source.mkdir()
    (source/'keep.txt').write_text('kept')
    configured = scenario(
        step('file_list', 'files', source_directory=str(source), include_extensions=['.txt']),
        step('filter_rows', 'filtered', 'files',
             conditions=[{'column': 'Dateiname', 'operator': 'equals', 'value': 'keep.txt'}]),
        export('exported', 'filtered', ['Dateiname'], output_file_name=str(tmp_path/'raw.xlsx'),
               overwrite=True, include_run_info=False))
    original = deepcopy(configured)
    runner = run_scenario(tmp_path, configured)
    try:
        assert runner.scenario['steps'][1]['settings']['conditions'][0]['column'] == '_Service.Dateiname'
        assert runner.values['filtered'].head(5)['_Service.Dateiname'].tolist() == ['keep.txt']
        assert configured == original
    finally:
        runner.close()


def test_incomplete_consolidation_remains_readable_for_correction(tmp_path):
    repo, original, primary = legacy_repository(tmp_path)
    invalid = step('multi_source_consolidate', 'invalid', merge_key_columns=True,
                   keys=[{'source_1': 'ID'}, {'source_1': 'ID'}])
    invalid['inputs'] = {'source_1': 'raw'}
    original['steps'] = [step('csv_load', 'raw', discovered_columns=['ID']), invalid]
    JsonStore.write_atomic(primary, original, backup=False)
    before = primary.read_bytes()
    loaded = repo.get_scenario(original['id'])
    assert loaded['steps'][1]['settings'] == invalid['settings']
    assert len(repo.list_scenarios()) == 1
    assert primary.read_bytes() == before


@pytest.mark.parametrize('kind,settings', [
    ('csv_load', {'discovered_columns': 42}),
    ('pdf_page_count', {'pdf_analysis_depth': 'broken'}),
    ('replace_column_values', {'rules': None}),
    ('calculated_or_conditional_column', {'calculations': None}),
])
def test_malformed_tasks_remain_listed_and_keep_original_schema(tmp_path, kind, settings):
    repo, original, primary = legacy_repository(tmp_path)
    malformed = step(kind, 'malformed', **settings)
    malformed['schema'] = ['original schema']
    original['steps'] = [malformed]
    JsonStore.write_atomic(primary, original, backup=False)
    before = primary.read_bytes()
    loaded = repo.get_scenario(original['id'])
    assert loaded['steps'][0]['settings'] == settings
    assert loaded['steps'][0]['schema'] == ['original schema']
    assert len(repo.list_scenarios()) == 1
    assert primary.read_bytes() == before


def test_namespace_collision_join_remains_idempotent_through_repository_and_runner(tmp_path):
    repo, configured, primary = legacy_repository(tmp_path)
    listing = step('file_list', 'files')
    loaded = step('csv_load', 'raw', discovered_columns=['_Service.Dateiname', 'ID'])
    joined = step('data_join', 'joined',
                  keys=[{'left_column': 'Dateiname', 'right_column': '_Service.Dateiname'}])
    joined['inputs'] = {'left': 'files', 'right': 'raw'}
    sorted_step = step('sort_rows', 'sorted', 'joined',
                       columns=[{'column': 'Dateiname'}, {'column': '_Service.Dateiname'}])
    configured['steps'] = [listing, loaded, joined, sorted_step]
    JsonStore.write_atomic(primary, configured, backup=False)
    migrated = migrate_service_column_references(configured)
    expected = [{'column': '_Service.Dateiname'}, {'column': '_Service.Dateiname_right'}]
    assert migrated['steps'][3]['settings']['columns'] == expected
    assert migrated['service_column_namespace_version'] == 1
    assert migrate_service_column_references(migrated) == migrated
    from_repository = repo.get_scenario(configured['id'])
    runner = ScenarioRunner(repo, repo.paths, from_repository, run_id='collision')
    try:
        assert runner.scenario['steps'][3]['settings']['columns'] == expected
    finally:
        runner.close()


def test_new_scenarios_start_in_current_namespace_and_skip_legacy_interpretation(tmp_path):
    from app.models import new_scenario
    configured = new_scenario('Current')
    assert configured[SERVICE_COLUMN_NAMESPACE_VERSION_KEY] == SERVICE_COLUMN_NAMESPACE_VERSION
    listing = step('file_list', 'files')
    loaded = step('csv_load', 'raw', discovered_columns=['_Service.Dateiname', 'ID'])
    joined = step('data_join', 'joined',
                  keys=[{'left_column': '_Service.Dateiname', 'right_column': '_Service.Dateiname'}])
    joined['inputs'] = {'left': 'files', 'right': 'raw'}
    sorted_step = step('sort_rows', 'sorted', 'joined', columns=[{'column': '_Service.Dateiname'}])
    configured['steps'] = [listing, loaded, joined, sorted_step]
    original = deepcopy(configured)
    assert migrate_service_column_references(configured) == original
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    repo = ScenarioRepository(paths)
    repo.save_scenario(configured)
    assert configured['steps'][3]['settings']['columns'] == [{'column': '_Service.Dateiname'}]
    assert repo.get_scenario(configured['id'])['steps'][3]['settings']['columns'] == [
        {'column': '_Service.Dateiname'}]


def test_newer_namespace_version_is_preserved_without_reinterpretation():
    configured = scenario(step('file_list', 'files'))
    configured[SERVICE_COLUMN_NAMESPACE_VERSION_KEY] = SERVICE_COLUMN_NAMESPACE_VERSION + 1
    assert migrate_service_column_references(configured) == configured


@pytest.mark.parametrize('already_namespaced', [True, False])
def test_barcode_image_columns_migrate_only_references_from_barcode_output(already_namespaced):
    from app.pdf_analysis_levels import PDF_IMAGE_CM_SIZE, PDF_IMAGE_DPI, PDF_IMAGE_PIXEL_SIZE, PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT
    from app.system_columns import DATEINAME_OHNE_ENDUNG, PDF_BARCODE_SCHEMA

    old_pixels = '_Service.Seitengröße in Pixeln'
    old_dpi = '_Service.DPI der Barcode-Erkennung'
    barcode = step('pdf_barcode_scan', 'barcodes')
    old_required = [name for name in PDF_BARCODE_SCHEMA if name != DATEINAME_OHNE_ENDUNG]
    barcode['schema'] = [*old_required, old_pixels, PDF_PAGE_FORMAT, old_dpi]
    filtered = step('filter_rows', 'filtered', 'barcodes',
                    conditions=[{'column': old_dpi, 'operator': 'contains', 'value': old_dpi}])
    filtered['schema'] = list(barcode['schema'])
    excel = export('excel', 'filtered', [old_pixels, old_dpi])
    excel['settings']['sheets'][0]['rename_columns'] = {old_pixels: old_pixels}
    loaded = step('csv_load', 'raw', discovered_columns=[old_pixels])
    sorted_raw = step('sort_rows', 'sorted_raw', 'raw', columns=[{'column': old_pixels}])
    configured = scenario(barcode, filtered, excel, loaded, sorted_raw)
    if already_namespaced:
        configured[SERVICE_COLUMN_NAMESPACE_VERSION_KEY] = SERVICE_COLUMN_NAMESPACE_VERSION

    migrated = migrate_service_column_references(configured)
    new_barcode, new_filter, new_excel, _loaded, new_sort = migrated['steps']
    expected = [*PDF_BARCODE_SCHEMA, PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT, PDF_IMAGE_PIXEL_SIZE,
                PDF_IMAGE_DPI, PDF_IMAGE_CM_SIZE]
    assert new_barcode['schema'] == new_filter['schema'] == expected
    assert new_filter['settings']['conditions'] == [
        {'column': PDF_IMAGE_DPI, 'operator': 'contains', 'value': old_dpi},
    ]
    sheet = new_excel['settings']['sheets'][0]
    assert sheet['selected_columns'] == sheet['selected_columns_order'] == [PDF_IMAGE_PIXEL_SIZE, PDF_IMAGE_DPI]
    assert sheet['rename_columns'] == {PDF_IMAGE_PIXEL_SIZE: old_pixels}
    assert new_sort['settings']['columns'] == [{'column': old_pixels}]
    assert migrate_service_column_references(migrated) == migrated


def test_conversion_public_provenance_migrates_with_collision_and_exports_real_coordinates(tmp_path):
    source = tmp_path/'source.csv'
    source.write_text('Amount;ReportFlow_Quelldatei\nbad;business\n', encoding='utf-8')
    loaded = step('csv_load', 'raw', file=str(source), csv_format_mode='manual', delimiter=';',
                  encoding='utf-8', header_mode='first_row',
                  discovered_columns=['Amount', 'ReportFlow_Quelldatei'])
    filtered = step('filter_rows', 'filtered', 'raw', conditions=[])
    conversion = step('convert_data_type', 'converted', 'filtered',
                      rules=[{'column': 'Amount', 'operations': ['to_integer']}],
                      conversion_error_mode='separate', conversion_error_output='errors')
    excel = export('excel', 'errors', ['ReportFlow_Quelldatei', 'ReportFlow_Quelldatei_2',
                                     'ReportFlow_Quellzeile', 'ReportFlow_Spalte'],
                   output_file_name=str(tmp_path/'coordinates.xlsx'), overwrite=True, include_run_info=False)
    migrated = migrate_service_column_references(scenario(loaded, filtered, conversion, excel))
    expected = ['ReportFlow_Quelldatei', '_Service.ReportFlow_Quelldatei',
                '_Service.ReportFlow_Quellzeile', '_Service.ReportFlow_Spalte']
    assert migrated['steps'][3]['settings']['sheets'][0]['selected_columns'] == expected
    assert not any(column.startswith('__ReportFlow_') for task in migrated['steps'] for column in task['schema'])
    runner = run_scenario(tmp_path, migrated, expected_status='warning')
    try:
        frame = runner.values['errors'].head(5)
        assert frame['ReportFlow_Quelldatei'].tolist() == ['business']
        assert frame['_Service.ReportFlow_Quelldatei'].tolist() == ['source.csv']
        assert frame['_Service.ReportFlow_Quellzeile'].tolist() == [2]
        from app.excel_compat import import_openpyxl
        book = import_openpyxl().load_workbook(tmp_path/'coordinates.xlsx', read_only=True, data_only=True)
        try:
            assert list(book['Daten'].values) == [tuple(expected), ('business', 'source.csv', 2, 'Amount')]
        finally:
            book.close()
    finally:
        runner.close()
