"""Optional fields must exist in every known occurrence of their XML group."""
from __future__ import annotations

from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.xml_structure import XmlStructure, flatten_xml, flattened_row


def structure_and_fields(document, *, attributes=False):
    root = ET.fromstring(document)
    fields, repeated = flatten_xml(root, attributes=attributes)
    structure = XmlStructure()
    structure.add(root, fields, repeated)
    return structure, fields


@pytest.mark.parametrize('mode', ['separate', 'join'])
@pytest.mark.parametrize('reverse', [False, True])
def test_optional_leaves_fill_beginning_and_end_of_repeated_group(mode, reverse):
    groups = ['<Item><Id>001</Id><V>A</V><V>B</V></Item>',
              '<Item><Id>002</Id><Extra>additional</Extra></Item>']
    if reverse:
        groups.reverse()
    structure, fields = structure_and_fields('<Root>' + ''.join(groups) + '</Root>')
    row = flattened_row(fields, structure, mode=mode, prefix='Root', missing=' MISSING ')
    populated = 1 if reverse else 0
    absent = 1 - populated
    assert row[f'Item[{populated}].Id'] == '001'
    assert row[f'Item[{absent}].Id'] == '002'
    assert row[f'Item[{populated}].Extra'] == ' MISSING '
    assert row[f'Item[{absent}].Extra'] == 'additional'
    if mode == 'join':
        assert row[f'Item[{populated}].V'] == 'A; B'
        assert row[f'Item[{absent}].V'] == ' MISSING '
    else:
        assert [row[f'Item[{populated}].V[{i}]'] for i in range(2)] == ['A', 'B']
        assert [row[f'Item[{absent}].V[{i}]'] for i in range(2)] == [' MISSING '] * 2


@pytest.mark.parametrize('mode', ['separate', 'join'])
def test_optional_attributes_and_qualified_groups_are_completed(mode):
    doc = ('<Root xmlns:a="urn:a" xmlns:b="urn:b">'
           '<a:Item b:code="001"><a:Id>A</a:Id><a:Value>one</a:Value></a:Item>'
           '<a:Item><a:Id>B</a:Id><b:Extra>two</b:Extra></a:Item></Root>')
    structure, fields = structure_and_fields(doc, attributes=True)
    row = flattened_row(fields, structure, mode=mode, prefix='Root', missing='missing')
    assert row['Item[0].@code'] == '001'
    assert row['Item[1].@code'] == 'missing'
    assert row['Item[0].Value'] == 'one'
    assert row['Item[1].Value'] == 'missing'
    assert row['Item[0].Extra'] == 'missing'
    assert row['Item[1].Extra'] == 'two'


@pytest.mark.parametrize('mode', ['separate', 'join'])
def test_nested_repeat_union_and_saved_contract_keep_all_optional_positions(mode):
    initial = ('<Root><Group>'
               '<Item><Id>A0</Id><Value>value</Value></Item><Item><Id>A1</Id></Item>'
               '</Group><Group><Item><Id>B0</Id><Extra>extra</Extra></Item></Group></Root>')
    structure, fields = structure_and_fields(initial)
    row = flattened_row(fields, structure, mode=mode, prefix='Root', missing='missing')
    assert row['Group[0].Item[0].Value'] == 'value'
    assert row['Group[0].Item[1].Value'] == 'missing'
    assert row['Group[1].Item[0].Value'] == 'missing'
    assert row['Group[1].Item[1].Value'] == 'missing'
    assert row['Group[0].Item[0].Extra'] == 'missing'
    assert row['Group[1].Item[0].Extra'] == 'extra'
    assert row['Group[1].Item[1].Extra'] == 'missing'
    restored = XmlStructure.from_contract(structure.to_contract())
    assert restored.layout(mode=mode, prefix='Root') == structure.layout(mode=mode, prefix='Root')
    later, _ = flatten_xml(ET.fromstring('<Root><Group><Item><Id>current</Id></Item></Group></Root>'))
    current = flattened_row(later, restored, mode=mode, prefix='Root', missing='missing')
    assert current['Group[0].Item[0].Id'] == 'current'
    assert current['Group[1].Item[1].Id'] == 'missing'
    assert set(current) == set(row)


def test_optional_group_completion_keeps_column_resource_guard():
    first = '<Item><Id>0</Id>' + ''.join(f'<V{i}>{i}</V{i}>' for i in range(45)) + '</Item>'
    rest = ''.join(f'<Item><Id>{i}</Id></Item>' for i in range(1, 45))
    structure, _ = structure_and_fields('<Root>' + first + rest + '</Root>')
    with pytest.raises(ValueError, match='1900'):
        structure.layout(prefix='Root')


@pytest.mark.parametrize('mode', ['separate', 'join'])
def test_runtime_to_excel_keeps_empty_final_optional_column(tmp_path, mode):
    from openpyxl import load_workbook

    source = tmp_path / 'sources'
    source.mkdir()
    document = '<Root><Item><Id>001</Id><Value>one</Value></Item><Item><Id>002</Id></Item></Root>'
    (source / 'source.xml').write_text(document, encoding='utf-8')
    structure, _ = structure_and_fields(document)
    settings = deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(source_directory=str(source), recursive=False, prefix_to_remove='Root',
                    multiple_mode=mode, rejected_output='rejected',
                    xml_structure_contract=structure.to_contract(),
                    discovered_xml_paths=structure.layout(mode=mode, prefix='Root')[0])
    xml = {'id': 'xml', 'name': 'XML', 'type': 'xml_read', 'output': 'xml_data',
           'inputs': {}, 'settings': settings}
    selected = ['Item[0].Id', 'Item[0].Value', 'Item[1].Id', 'Item[1].Value']
    target = tmp_path / 'optional.xlsx'
    export = {'id': 'excel', 'name': 'Excel', 'type': 'excel_export', 'output': 'exported',
              'inputs': {'source': 'xml_data'}, 'settings': {
                  'output_file_name': str(target), 'overwrite': True, 'include_run_info': False,
                  'sheets': [{'input': 'source', 'sheet_name': 'Optional', 'selected_columns': selected}],
              }}
    scenario = {'id': 'optional', 'name': 'Optional XML', 'steps': [xml, export], 'options': {}}
    recalculate_scenario_schemas(scenario)
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario)
    try:
        result = runner.run()
        assert result['status'] == 'success', result.get('error')
        assert runner.values['xml_data'].head(1).iloc[0]['Item[1].Value'] == ''
        assert runner.warnings == []
        book = load_workbook(target, read_only=True, data_only=True)
        try:
            assert list(book['Optional'].values) == [tuple(selected), ('001', 'one', '002', None)]
        finally:
            book.close()
    finally:
        runner.close()
