"""XML column identities must survive discovery and downstream Excel export."""
from __future__ import annotations

from copy import deepcopy
import json
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from app.paths import AppPaths
from app.runner import DEFAULT_PREVIEW_FILES, ScenarioRunner
from app.schema import recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.xml_structure import XmlStructure, flatten_xml
from tests.test_record_balance_7102 import excel


def structure_for(*documents):
    structure = XmlStructure()
    for document in documents:
        root = ET.fromstring(document)
        values, repeated = flatten_xml(root)
        structure.add(root, values, repeated)
    return structure


def configured_step(folder, document, **settings):
    structure = structure_for(document)
    config = deepcopy(STEP_TEMPLATES['xml_read'])
    config.update(source_directory=str(folder), recursive=False, prefix_to_remove='Root',
                  rejected_output='rejected', xml_structure_contract=structure.to_contract(),
                  discovered_xml_paths=structure.layout(prefix='Root')[0])
    config.update(settings)
    return {'id': 'xml', 'name': 'XML', 'type': 'xml_read', 'output': 'xml_data',
            'inputs': {}, 'settings': config}


def runner_for(tmp_path, steps):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {'id': 'xml_contract', 'name': 'XML contract', 'steps': steps, 'options': {}}
    recalculate_scenario_schemas(scenario)
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario)


@pytest.mark.parametrize('change,selected', [
    ('<Root><Id>001</Id><Value>10</Value><Value>20</Value></Root>', ['Id', 'Value']),
    ('<Root><Id>001</Id><Value>10</Value><Quelldatei>XML data</Quelldatei></Root>', ['Id', 'Quelldatei']),
    ('<Root><Id>001</Id><Value>10</Value><Extra>new data</Extra></Root>', ['Id', 'Value']),
])
def test_changed_existing_xml_column_stops_before_excel(tmp_path, change, selected):
    source = tmp_path / 'xml'
    source.mkdir()
    step = configured_step(source, '<Root><Id>001</Id><Value>10</Value></Root>')
    (source / 'changed.xml').write_text(change, encoding='utf-8')
    target = tmp_path / 'result.xlsx'
    export = {'id': 'excel', 'name': 'Excel', 'type': 'excel_export', 'output': 'excel_data',
              'inputs': {'source': 'xml_data'}, 'settings': {
                  'output_file_name': str(target), 'overwrite': True, 'include_run_info': False,
                  'sheets': [{'input': 'source', 'sheet_name': 'XML', 'selected_columns': selected}],
              }}
    runner = runner_for(tmp_path, [step, export])
    try:
        run = runner.run()
        assert run['status'] == 'error'
        assert 'XML-Struktur hat sich geändert' in run['error']['message']
        assert ('Extra' if '<Extra>' in change else
                'Value' if selected[-1] == 'Value' else 'Quelldatei') in run['error']['message']
        assert f"{source / 'changed.xml'} (Zeile 1, Spalte " in run['error']['message']
        assert [record['status'] for record in run['steps']] == ['error', 'skipped']
        assert not target.exists()
    finally:
        runner.close()


def test_full_zip_run_locates_repeat_beyond_preview_and_before_last_file(tmp_path):
    archive = tmp_path / 'incoming.zip'
    sample = ('<ItemMetadata xmlns:a="urn:a" xmlns:b="urn:b">\n'
              '  <ColumnMetadata><Values>\n'
              '    <a:string>Wilhelmsburg</a:string>\n'
              '    <b:string>Other namespace</b:string>\n'
              '  </Values></ColumnMetadata>\n'
              '  <ColumnMetadata><Values><a:string>Other value</a:string></Values></ColumnMetadata>\n'
              '</ItemMetadata>')
    with ZipFile(archive, 'w') as bundle:
        for index in range(DEFAULT_PREVIEW_FILES):
            bundle.writestr(f'Importdaten/{index:03d}.xml', sample.replace('Wilhelmsburg', 'Wilhelmsburg/30'))
        bundle.writestr('Importdaten/repeat.xml', sample.replace(
            '  </Values>', '    <a:string>Extra value</a:string>\n  </Values>').encode('utf-16'))
        bundle.writestr('Importdaten/z-after.xml', sample)

    zip_settings = deepcopy(STEP_TEMPLATES['zip_content'])
    zip_settings.update(source_directory=str(tmp_path), recursive=False)
    listing = {'id': 'zip', 'name': 'ZIP', 'type': 'zip_content', 'output': 'zip_refs',
               'inputs': {}, 'settings': zip_settings}
    step = configured_step(tmp_path, sample, structure_mode='strict', xml_structure_partial=True)
    step['inputs']['source'] = 'zip_refs'
    target = tmp_path / 'result.xlsx'
    value_column = 'ItemMetadata.ColumnMetadata[0].Values.string'
    export = excel('export', target, {'source': 'xml_data'}, [('source', 'XML', [value_column])])

    preview_runner = runner_for(tmp_path, [listing, step, export])
    try:
        preview = preview_runner.preview('xml')
        assert preview['status'] == 'success', preview.get('error')
        assert preview['rows'] == DEFAULT_PREVIEW_FILES
        assert preview['preview_frame'][value_column].iat[0] == 'Wilhelmsburg/30'
    finally:
        preview_runner.close()

    runner = runner_for(tmp_path, [listing, step, export])
    try:
        run = runner.run()
        assert run['status'] == 'error'
        message = run['error']['message']
        assert 'ColumnMetadata[0].Values.string' in message
        assert 'ColumnMetadata[1].Values.string' in message
        assert f'{archive}::Importdaten/repeat.xml (Zeile 5, Spalte 5)' in message
        assert 'z-after.xml' not in message
        assert [record['status'] for record in run['steps']] == ['success', 'error', 'skipped']
        assert not target.exists()
        log_context, _traceback = runner.error_log_path.read_text(encoding='utf-8').split('\n\n', 1)
        error_details = json.loads(log_context)
        assert error_details['last_source'].endswith('Importdaten/z-after.xml')
        assert message == f"Aufgabe 2 \"XML\": {error_details['message']}"
        log = runner.execution_log_path.read_text(encoding='utf-8')
        assert f'XML-Strukturprüfung: {DEFAULT_PREVIEW_FILES + 2} Dateien ausgewertet, 0 ausgeschlossen' in log
        assert f'{value_column} → {value_column}[0]' in log
        assert '/ItemMetadata[0]/ColumnMetadata[0]/Values[0]/{urn:a}string[1]' in log
        assert f'{archive}::Importdaten/repeat.xml (Zeile 5, Spalte 5)' in log
    finally:
        runner.close()


def test_report_distinguishes_xml_syntax_from_schema_and_preserves_slash(tmp_path):
    archive = tmp_path / 'incoming.zip'
    sample = '<Root>\n  <string>Wilhelmsburg</string>\n</Root>'
    with ZipFile(archive, 'w') as bundle:
        bundle.writestr('Importdaten/valid.xml', sample.replace('Wilhelmsburg', 'Wilhelmsburg/30 &amp; Nord'))
        bundle.writestr('Importdaten/invalid.xml', sample.replace('Wilhelmsburg', 'Wilhelmsburg/30 & Nord'))
    zip_settings = deepcopy(STEP_TEMPLATES['zip_content'])
    zip_settings.update(source_directory=str(tmp_path), recursive=False)
    listing = {'id': 'zip', 'name': 'ZIP', 'type': 'zip_content', 'output': 'zip_refs',
               'inputs': {}, 'settings': zip_settings}
    step = configured_step(tmp_path, sample, structure_mode='strict')
    step['inputs']['source'] = 'zip_refs'
    runner = runner_for(tmp_path, [listing, step])
    try:
        preview = runner.preview('xml')
        assert preview['status'] == 'warning', preview.get('error')
        assert preview['preview_frame']['string'].tolist() == ['Wilhelmsburg/30 & Nord']
        assert any(f'{archive}::Importdaten/invalid.xml: XML-Syntaxfehler in Zeile 2, Spalte 28' in warning
                   for warning in preview['warnings']), preview['warnings']
    finally:
        runner.close()


def test_saved_schema_mismatch_does_not_invent_an_xml_line(tmp_path):
    sample = '<Root><Id>001</Id><Value>10</Value></Root>'
    step = configured_step(tmp_path, sample, discovered_xml_paths=['Id'])
    (tmp_path / 'same.xml').write_text(sample, encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        with pytest.raises(ValueError, match='keine eindeutige Stelle') as failure:
            runner._xml_read(step)
        assert 'same.xml' not in str(failure.value)
        assert 'Zeile ' not in str(failure.value)
    finally:
        runner.close()


@pytest.mark.parametrize('document,expected', [
    ('<Root><Id>002</Id><Value>30</Value></Root>', ['30', 'missing']),
    ('<Root><Id>002</Id></Root>', ['missing', 'missing']),
])
def test_known_indexed_columns_survive_missing_optional_occurrences(tmp_path, document, expected):
    source = tmp_path / 'xml'
    source.mkdir()
    step = configured_step(source, '<Root><Id>001</Id><Value>10</Value><Value>20</Value></Root>',
                           missing_value='missing')
    (source / 'current.xml').write_text(document, encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        result = runner._xml_read(step)
        row = result.value.head(1).iloc[0]
        assert [row['Value[0]'], row['Value[1]']] == expected
    finally:
        runner.close()


def test_additional_occurrence_requires_refresh_instead_of_omitting_new_value(tmp_path):
    source = tmp_path / 'xml'
    source.mkdir()
    step = configured_step(source, '<Root><Id>001</Id><Value>10</Value><Value>20</Value></Root>')
    (source / 'current.xml').write_text(
        '<Root><Id>002</Id><Value>30</Value><Value>40</Value><Value>50</Value></Root>', encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        with pytest.raises(ValueError, match=r'Value\[2\]'):
            runner._xml_read(step)
    finally:
        runner.close()


def test_partial_xml_contract_accepts_new_fields_and_preserves_known_occurrences(tmp_path):
    source = tmp_path / 'xml'
    source.mkdir()
    first = '<Root><Id>001</Id><Value>10</Value><Value>20</Value></Root>'
    later = '<Root><Id>002</Id><Value>30</Value><Value>40</Value><Value>50</Value><Late>new</Late></Root>'
    step = configured_step(source, first, xml_structure_partial=True)
    (source / 'first.xml').write_text(first, encoding='utf-8')
    (source / 'later.xml').write_text(later, encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        result = runner._xml_read(step)
        frame = result.value.head(5)
        columns = ['Id', 'Value[0]', 'Value[1]', 'Value[2]', 'Late']
        assert list(frame.columns[:len(columns)]) == columns
        assert frame[columns].values.tolist() == [['001', '10', '20', '', ''], ['002', '30', '40', '50', 'new']]
        assert frame['_Service.Quelldatei'].tolist() == ['first.xml', 'later.xml']
    finally:
        runner.close()


@pytest.mark.parametrize('document,settings,affected_column', [
    ('<Root><Id>002</Id><Value>20</Value><Value>30</Value></Root>', {}, 'Value'),
    ('<Root><Id>002</Id><Value>20</Value><_Service.Quelldatei>own</_Service.Quelldatei></Root>',
     {}, 'Quelldatei'),
    ('<Root><Id>002</Id><Value>20</Value></Root>', {'discovered_xml_paths': ['Id']}, 'Value'),
])
def test_partial_xml_contract_still_protects_saved_column_identity(tmp_path, document, settings, affected_column):
    source = tmp_path / 'xml'
    source.mkdir()
    step = configured_step(source, '<Root><Id>001</Id><Value>10</Value></Root>',
                           xml_structure_partial=True, **settings)
    (source / 'current.xml').write_text(document, encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        with pytest.raises(ValueError, match=rf'XML-Struktur hat sich geändert.*{affected_column}'):
            runner._xml_read(step)
    finally:
        runner.close()


@pytest.mark.parametrize('contract', [None, {}, XmlStructure().to_contract()])
def test_partial_xml_contract_requires_saved_qualified_fields(tmp_path, contract):
    source = tmp_path / 'xml'
    source.mkdir()
    first = '<Root><Id>001</Id></Root>'
    step = configured_step(source, first, xml_structure_partial=True, xml_structure_contract=contract)
    (source / 'first.xml').write_text(first, encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        with pytest.raises(ValueError, match='XML-Struktur erneut ermitteln'):
            runner._xml_read(step)
    finally:
        runner.close()


def test_saved_qualified_fields_keep_their_namespace_labels_after_reordering(tmp_path):
    first = '<Root xmlns:a="urn:a" xmlns:b="urn:b"><a:Code>A</a:Code><b:Code>B</b:Code></Root>'
    current = '<Root xmlns:a="urn:a" xmlns:b="urn:b"><b:Code>B2</b:Code><a:Code>A2</a:Code></Root>'
    source = tmp_path / 'xml'
    source.mkdir()
    step = configured_step(source, first)
    (source / 'current.xml').write_text(current, encoding='utf-8')
    runner = runner_for(tmp_path, [])
    try:
        row = runner._xml_read(step).value.head(1).iloc[0]
        assert row['Code'] == 'A2'
        assert row['Code_2'] == 'B2'
    finally:
        runner.close()


def test_real_xml_boundaries_drive_common_prefix_choices():
    dotted = structure_for('<Home><Order.Id>001</Order.Id><Order.Value>10</Order.Value></Home>')
    assert dotted.common_prefix_options() == ['Home']
    nested = structure_for('<Home><Order><Id>001</Id><Value>10</Value></Order></Home>')
    assert nested.common_prefix_options() == ['Home', 'Home.Order']


@pytest.mark.parametrize('contract', [None, {}, {'root_tag': '', 'keys': 'not a list'},
    {'root_tag': 'Root', 'base_fields': [], 'keys': [[['Root', -1]]], 'repeats': []}])
def test_invalid_saved_structure_has_actionable_error(contract):
    with pytest.raises(ValueError, match='XML-Struktur erneut ermitteln'):
        XmlStructure.from_contract(contract)


def test_saved_structure_roundtrip_preserves_qualified_repeats_and_labels():
    structure = structure_for('<Root xmlns:a="urn:a"><a:Item><Id>1</Id></a:Item>'
                              '<a:Item><Value>2</Value></a:Item></Root>')
    restored = XmlStructure.from_contract(structure.to_contract())
    assert restored.to_contract() == structure.to_contract()
    assert restored.layout(prefix='Root') == structure.layout(prefix='Root')
