"""XML depth-based table generation and ZIP routing, always one row per file."""
from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pandas as pd
import pytest

from app.core.execution import StepOutcome
from app.dependencies import step_outputs
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema, output_schemas_for_step
from app.storage import ScenarioRepository
from app.xml_outputs import XML_REJECTED_SCHEMA
from app.xml_sources import xml_source, read_xml_source
from app.xml_structure import XmlStructure, flatten_xml, flattened_row, common_prefix_options


@pytest.fixture
def xml_runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data' / 'scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths,
                            {'id': 'xml_integration', 'name': 'XML', 'steps': [], 'options': {}}, run_id='xml_integration')
    yield runner
    runner.close()


def make_step(folder, **values):
    return {
        'id': 'step_xml', 'type': 'xml_read', 'output': 'xml_data',
        'settings': dict({'source_directory': str(folder), 'recursive': False,
                          'structure_mode': 'strict', 'multiple_mode': 'separate',
                          'rejected_output': 'xml_rejected', 'prefix_to_remove': 'Home.Order',
                          'include_attributes': False, 'missing_value': ''}, **values),
    }


def test_repeated_leaves_use_consistent_indices_and_include_missing_columns(tmp_path, xml_runner):
    (tmp_path / 'a.xml').write_text('<Home><Order><Id>1</Id><Value>100</Value><Value>100</Value></Order></Home>')
    (tmp_path / 'b.xml').write_text('<Home><Order><Id>2</Id><Value>200</Value></Order></Home>')
    (tmp_path / 'c.xml').write_text('<Home><Order><Id>3</Id><Value>300</Value><Value>400</Value><Value>500</Value></Order></Home>')
    outcome = xml_runner._xml_read(make_step(tmp_path))
    assert isinstance(outcome, StepOutcome)
    frame = xml_runner._store().head(outcome.value, 20)
    assert frame[['Id', 'Value[0]', 'Value[1]', 'Value[2]']].values.tolist() == [
        ['1', '100', '100', ''], ['2', '200', '', ''], ['3', '300', '400', '500'],
    ]
    assert outcome.value.row_count == 3
    rejected = xml_runner._store().head(outcome.extras['xml_rejected'], 10)
    assert list(rejected.columns) == XML_REJECTED_SCHEMA
    assert rejected.empty


def test_nested_groups_remain_aligned_for_missing_children(tmp_path, xml_runner):
    (tmp_path / 'a.xml').write_text('''<Order><Item><Id>1</Id><Value>10</Value></Item>
        <Item><Id>2</Id></Item><Item><Id>3</Id><Value>30</Value></Item></Order>''')
    step = make_step(tmp_path, prefix_to_remove='Order', missing_value='Wert fehlt')
    frame = xml_runner._store().head(xml_runner._xml_read(step).value, 3)
    assert frame.iloc[0]['Item[0].Id'] == '1'
    assert frame.iloc[0]['Item[0].Value'] == '10'
    assert frame.iloc[0]['Item[1].Id'] == '2'
    assert frame.iloc[0]['Item[1].Value'] == 'Wert fehlt'
    assert frame.iloc[0]['Item[2].Value'] == '30'


def test_join_only_leaf_repetitions_within_own_group(tmp_path, xml_runner):
    (tmp_path / 'j.xml').write_text('''<Order><Item><Id>1</Id><Value>10</Value><Value>11</Value></Item>
        <Item><Id>2</Id><Value>20</Value></Item></Order>''')
    step = make_step(tmp_path, prefix_to_remove='Order', multiple_mode='join', separator_mode=' | ')
    row = xml_runner._store().head(xml_runner._xml_read(step).value, 2).iloc[0]
    assert row['Item[0].Value'] == '10 | 11'
    assert row['Item[1].Value'] == '20'
    assert row['Item[1].Id'] == '2'


def test_strict_rejects_alien_xml_and_invalid_xml_without_stopping(tmp_path, xml_runner):
    (tmp_path / 'a.xml').write_text('<Home><Order><Id>1</Id></Order></Home>')
    (tmp_path / 'b.xml').write_text('<Alien><Name>other</Name></Alien>')
    (tmp_path / 'c.xml').write_text('<Home><Order></Home>')
    outcome = xml_runner._xml_read(make_step(tmp_path))
    assert outcome.value.row_count == 1
    rejected = xml_runner._store().head(outcome.extras['xml_rejected'], 8)
    assert set(rejected['_Service.Dateiname']) == {'b.xml', 'c.xml'}
    assert all(str(value).strip() for value in rejected['_Service.Grund'])
    assert all('_Service.Dateipfad' in rejected for _ in rejected.itertuples())


def test_flexible_accepts_different_roots_and_formats(tmp_path, xml_runner):
    (tmp_path / 'a.xml').write_text('<One><A>1</A></One>')
    (tmp_path / 'b.xml').write_text('<Two><B>2</B></Two>')
    outcome = xml_runner._xml_read(make_step(tmp_path, structure_mode='flexible', prefix_to_remove=''))
    assert outcome.value.row_count == 2
    assert {'One.A', 'Two.B'}.issubset(outcome.value.columns)


def test_optional_attributes_and_namespace_collision_are_safe():
    root = ET.fromstring('<Root xmlns:a="urn:a" xmlns:b="urn:b"><a:Code x="1">A</a:Code><b:Code x="2">B</b:Code></Root>')
    fields, repeats = flatten_xml(root, attributes=True)
    struct = XmlStructure();struct.add(root, fields, repeats)
    row = flattened_row(fields, struct)
    assert sum(value in ('A', 'B') for value in row.values()) == 2
    assert sorted(value for value in row.values() if value in ('1', '2')) == ['1', '2']
    assert len(row) == 4
    no_attrs, _ = flatten_xml(root, attributes=False)
    assert len(no_attrs) == 2


def test_long_paths_and_deep_nesting_are_iterative():
    doc = '<x>' * 1500 + 'abc' + '</x>' * 1500
    root = ET.fromstring(doc)
    values, repeat = flatten_xml(root)
    assert len(values) == 1
    assert next(iter(values.values())) == 'abc'
    struct = XmlStructure();struct.add(root, values, repeat)
    assert len(struct.layout()[0]) == 1
    assert len(common_prefix_options(['Home.Order.Id', 'Home.Order.Value'])) == 2


def test_zip_member_source_roundtrip_preserves_archive_provenance(tmp_path, xml_runner):
    archive = tmp_path / 'data.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('folder/a.xml', '<Home><Order><Id>001</Id></Order></Home>')
        z.writestr('folder/b.xml', '<Home><Order><Id>002</Id></Order></Home>')
    inputs = xml_runner._persist_tabular_value(pd.DataFrame({
        'Archivpfad': [str(archive)] * 2,
        'Pfad im Archiv': ['folder/a.xml', 'folder/b.xml'],
    }), 'archive_list')
    xml_runner.values['archive_list'] = inputs
    step = make_step(tmp_path);step['inputs'] = {'source': 'archive_list'}
    result = xml_runner._xml_read(step)
    frame = xml_runner._store().head(result.value, 10)
    assert frame['Id'].tolist() == ['001', '002']
    assert frame['__ReportFlow_Herkunft_Archiv'].tolist() == [str(archive)] * 2
    assert frame['__ReportFlow_Herkunft_Archivpfad'].tolist() == ['folder/a.xml', 'folder/b.xml']


def test_zip_member_path_traversal_rejected():
    with pytest.raises(ValueError, match='Pfad'):
        xml_source('', archive='C:/foo.zip', member='../secret.xml')


def test_rejected_output_is_registered_in_schemas_and_dependencies():
    step = make_step('C:/xml')
    step['settings']['discovered_xml_paths'] = ['Id', 'Value']
    schema = infer_step_schema(step, {})
    outputs = output_schemas_for_step(step, schema, {})
    assert list(outputs) == ['xml_data', 'xml_rejected']
    assert outputs['xml_rejected'] == XML_REJECTED_SCHEMA
    assert step_outputs(step) == {'xml_data', 'xml_rejected'}


def test_xml_full_scenario_to_excel_with_rejected_sheet(tmp_path):
    """Real scenario runner; both XML results remain usable downstream."""
    from app.schema import recalculate_scenario_schemas
    from tests.test_record_balance_7102 import excel
    from openpyxl import load_workbook

    folder = tmp_path / 'sources'
    folder.mkdir()
    (folder / 'a.xml').write_text('<Home><Order><Id>001</Id><Value>10</Value></Order></Home>', encoding='utf-8')
    (folder / 'b.xml').write_text('<Home><Order><Id>002</Id><Value>20</Value></Order></Home>', encoding='utf-8')
    (folder / 'wrong.xml').write_text('<Other><Id>x</Id></Other>', encoding='utf-8')
    first = make_step(folder, discovered_xml_paths=['Id', 'Value'])
    filter_step = {
        'id': 'filter', 'name': 'Filter', 'type': 'filter_rows', 'output': 'xml_filtered',
        'inputs': {'source': 'xml_data'}, 'settings': {
            'conditions': [{'column': 'Id', 'operator': 'equals', 'value': '001'}],
        }, 'schema': ['Id', 'Value'],
    }
    target = tmp_path / 'xml_report.xlsx'
    export = excel('export', target, {'data': 'xml_filtered', 'rejected': 'xml_rejected'}, [
        ('data', 'Daten', ['Id', 'Value']),
        ('rejected', 'Abgewiesen', ['_Service.Dateiname', '_Service.Grund']),
    ])
    scenario = {'id': 'xml_complete', 'name': 'XML Pipeline', 'steps': [first, filter_step, export], 'options': {}}
    recalculate_scenario_schemas(scenario)
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data' / 'scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='xml_complete')
    try:
        run = runner.run()
        assert run['status'] in {'success', 'warning'}, run.get('error')
        assert runner.values['xml_data'].row_count == 2
        assert runner.values['xml_rejected'].row_count == 1
        assert runner.values['xml_filtered'].row_count == 1
        assert target.is_file()
        book = load_workbook(target, read_only=True, data_only=True)
        try:
            assert list(book['Daten'].values)[1] == ('001', '10')
            rejected_rows = list(book['Abgewiesen'].values)
            assert rejected_rows[1][0] == 'wrong.xml'
            assert 'Wurzelelement' in rejected_rows[1][1]
        finally:
            book.close()
    finally:
        runner.close()


def test_xml_fields_never_overwrite_reportflow_provenance(tmp_path, xml_runner):
    (tmp_path / 'x.xml').write_text(
        '<Root><__ReportFlow_Herkunft_Datei>user data</__ReportFlow_Herkunft_Datei></Root>', encoding='utf-8'
    )
    step = make_step(tmp_path, prefix_to_remove='Root')
    frame = xml_runner._store().head(xml_runner._xml_read(step).value, 5)
    assert frame.iloc[0]['XML___ReportFlow_Herkunft_Datei'] == 'user data'
    assert frame.iloc[0]['__ReportFlow_Herkunft_Datei'] == 'x.xml'


def test_mixed_xml_text_after_child_is_not_lost():
    root = ET.fromstring('<Root>intro<part>inner</part>outro</Root>')
    fields, repeated = flatten_xml(root)
    structure = XmlStructure()
    structure.add(root, fields, repeated)
    row = flattened_row(fields, structure)
    assert row == {'Root.#text': 'intro', 'Root.part.#tail': 'outro', 'Root.part': 'inner'}


def test_zip_listing_to_xml_to_excel_with_real_scenario(tmp_path):
    from app.schema import recalculate_scenario_schemas
    from app.task_catalog import STEP_TEMPLATES
    from tests.test_record_balance_7102 import excel
    from openpyxl import load_workbook
    from copy import deepcopy

    archive = tmp_path / 'payload.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('docs/one.xml', '<Home><Order><Id>0001</Id></Order></Home>')
        z.writestr('docs/two.xml', '<Home><Order><Id>0002</Id></Order></Home>')
        z.writestr('docs/skip.txt', 'not an XML')
    ztask = {'id': 'zip', 'type': 'zip_content', 'name': 'ZIP-Auflistung', 'output': 'zip_refs',
             'schema': [], 'inputs': {}, 'settings': deepcopy(STEP_TEMPLATES['zip_content'])}
    ztask['settings']['source_directory'] = str(tmp_path)
    xtask = make_step(tmp_path, discovered_xml_paths=['Id'], rejected_output='bad_xml')
    xtask['inputs'] = {'source': 'zip_refs'}
    target = tmp_path / 'zip_results.xlsx'
    etask = excel('export', target, {'source': 'xml_data'}, [('source', 'ZIP-Daten', ['Id'])])
    scenario = {'id': 'xml_zip_pipeline', 'name': 'XML ZIP', 'steps': [ztask, xtask, etask], 'options': {}}
    recalculate_scenario_schemas(scenario)
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data' / 'scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='xml_zip_pipeline')
    try:
        result = runner.run()
        assert result['status'] in ('success', 'warning'), result.get('error')
        assert runner.values['xml_data'].row_count == 2
        frame = runner.values['xml_data'].head(5)
        assert frame['Id'].tolist() == ['0001', '0002']
        assert frame['_Service.Archivpfad'].tolist() == [str(archive)] * 2
        assert frame['_Service.Pfad im Archiv'].tolist() == ['docs/one.xml', 'docs/two.xml']
        book = load_workbook(target, read_only=True, data_only=True)
        try:
            assert [r[0] for r in list(book['ZIP-Daten'].values)[1:]] == ['0001', '0002']
        finally:
            book.close()
    finally:
        runner.close()


def test_only_bad_xml_still_produces_both_usable_tables(tmp_path, xml_runner):
    (tmp_path / 'broken.xml').write_text('<Root><A></Root>', encoding='utf-8')
    step = make_step(tmp_path, discovered_xml_paths=['Id', 'Value'])
    outcome = xml_runner._xml_read(step)
    primary = xml_runner._store().head(outcome.value, 10)
    rejected = xml_runner._store().head(outcome.extras['xml_rejected'], 10)
    assert primary.empty
    assert {'Id', 'Value'}.issubset(primary.columns)
    assert rejected['_Service.Dateiname'].tolist() == ['broken.xml']
    assert rejected.iloc[0]['_Service.Grund']


def test_overly_wide_xml_reports_limit_instead_of_truncating():
    xml = '<Root>' + ''.join(f'<Column{i}>{i}</Column{i}>' for i in range(2000)) + '</Root>'
    root = ET.fromstring(xml)
    values, repeated = flatten_xml(root)
    structure = XmlStructure()
    structure.add(root, values, repeated)
    with pytest.raises(ValueError, match='1900'):
        structure.layout()


def test_mixed_file_list_accepts_plain_and_zip_sources(tmp_path, xml_runner):
    local = tmp_path / 'local.xml'
    local.write_text('<Home><Order><Id>L</Id></Order></Home>', encoding='utf-8')
    archive = tmp_path / 'inside.zip'
    with zipfile.ZipFile(archive, 'w') as target:
        target.writestr('records/in_zip.xml', '<Home><Order><Id>Z</Id></Order></Home>')
    from app.system_columns import VOLLSTAENDIGER_PFAD, ARCHIVPFAD, PFAD_IM_ARCHIV
    source = pd.DataFrame({
        VOLLSTAENDIGER_PFAD: [str(local), ''],
        ARCHIVPFAD: ['', str(archive)],
        PFAD_IM_ARCHIV: ['', 'records/in_zip.xml'],
    })
    xml_runner.values['mixed_file_list'] = xml_runner._persist_tabular_value(source, 'mixed_xml_file_list')
    step = make_step(tmp_path)
    step['inputs'] = {'source': 'mixed_file_list'}
    frame = xml_runner._store().head(xml_runner._xml_read(step).value, 5)
    assert frame['Id'].tolist() == ['L', 'Z']
    assert frame['__ReportFlow_Herkunft_Archivpfad'].tolist() == ['', 'records/in_zip.xml']


def test_xml_join_empty_custom_delimiter_rejected_before_execution():
    from app.core.scenario_validation import validate_scenario
    step = make_step('C:/source', multiple_mode='join', separator_mode='custom', separator_custom='')
    step['settings']['discovered_xml_paths'] = ['Home.Order.Value']
    errors = validate_scenario({'id': 'xml_join', 'name': 'XML-Test', 'steps': [step]})
    assert any('XML-Trennzeichen darf nicht leer sein' in entry for entry in errors)
