"""XML payload whitespace survives import for explicit audit and conversion."""
from __future__ import annotations

import copy
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVPFAD, AUDITPROBLEME, PFAD_IM_ARCHIV
from app.task_catalog import STEP_TEMPLATES
from app.xml_structure import XmlStructure, flatten_xml, flattened_row


def xml_row(document, *, attributes=False, mode='separate', separator='; '):
    root = ET.fromstring(document)
    fields, repeated = flatten_xml(root, attributes=attributes)
    structure = XmlStructure()
    structure.add(root, fields, repeated)
    return flattened_row(fields, structure, mode=mode, separator=separator)


@pytest.mark.parametrize('value', [
    '  00123  ', '\n00123\r\t', '\u00a0A\u00a0', '\n\t \r',
    '\u200b00123\ufeff', '1.23E+15', '',
])
def test_xml_leaf_payload_is_not_trimmed_or_parsed(value):
    encoded = escape(value).replace('\r', '&#13;')
    assert xml_row(f'<Root><Value>{encoded}</Value></Root>') == {'Root.Value': value}


def test_xml_cdata_and_attribute_values_preserve_decoded_whitespace():
    assert xml_row(
        '<Root><Value flag="&#9;00123&#10;&#160;">'
        '<![CDATA[ \n00123\t ]]></Value></Root>', attributes=True,
    ) == {'Root.Value.@flag': '\t00123\n\u00a0', 'Root.Value': ' \n00123\t '}


def test_pretty_print_indentation_does_not_create_container_text_fields():
    assert xml_row('<Root>\n  <Group>\n    <Value> 00123 </Value>\n  </Group>\n</Root>') == {
        'Root.Group.Value': ' 00123 ',
    }


def test_mixed_content_keeps_whitespace_around_payload_segments():
    assert xml_row('<Root> \nintro <part> inner </part> outro\t </Root>') == {
        'Root.#text': ' \nintro ', 'Root.part.#tail': ' outro\t ', 'Root.part': ' inner ',
    }


def test_nonbreaking_spaces_are_payload_rather_than_xml_indentation():
    assert xml_row('<Root>&#160;<Value>00123</Value>&#160;</Root>') == {
        'Root.#text': '\u00a0', 'Root.Value.#tail': '\u00a0', 'Root.Value': '00123',
    }


def test_xml_space_preserve_is_inherited_and_default_restores_indentation_handling():
    assert xml_row(
        '<Root xml:space="preserve">\n <Group>\t<Leaf> 00123 </Leaf>\n</Group> '
        '<Default xml:space="default">\n <Leaf> A </Leaf>\n</Default>\n</Root>',
    ) == {
        'Root.#text': '\n ', 'Root.Group.#tail': ' ', 'Root.Group.#text': '\t',
        'Root.Group.Leaf.#tail': '\n', 'Root.Group.Leaf': ' 00123 ',
        'Root.Default.#tail': '\n', 'Root.Default.Leaf': ' A ',
    }


def test_joined_repeated_xml_leaves_keep_each_original_payload():
    assert xml_row('<Root><V> 00123\n</V><V>&#160;A&#160;</V></Root>',
                   mode='join', separator='|') == {'Root.V': ' 00123\n|\u00a0A\u00a0'}


@pytest.mark.parametrize('source_mode', ['folder', 'zip'])
def test_xml_import_keeps_invisible_leaf_characters_until_audit(tmp_path, source_mode):
    document = ('<Root>\n <Code> 00123&#10;</Code>\n <Note>&#160;A&#160;</Note>\n '
                '<White>&#9;&#10;</White>\n <Plain>00123</Plain>\n</Root>')
    settings = copy.deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(source_directory=str(tmp_path), recursive=False, prefix_to_remove='Root',
                    add_source_file_column=False, add_source_path_column=False,
                    add_archive_columns=False)
    inputs = {}
    if source_mode == 'folder':
        source = tmp_path / 'source.xml'
        source.write_text(document, encoding='utf-8')
    else:
        source = tmp_path / 'source.zip'
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('data/source.xml', document)
        inputs = {'source': 'references'}
    original = source.read_bytes()
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    repository = ScenarioRepository(paths)
    runner = ScenarioRunner(repository, paths, repository.create_scenario('XML whitespace'), run_id='xml_whitespace')
    try:
        if source_mode == 'zip':
            runner.values['references'] = runner._persist_tabular_value(pd.DataFrame({
                ARCHIVPFAD: [str(source)], PFAD_IM_ARCHIV: ['data/source.xml'],
            }), 'references')
        imported = runner._xml_read({'type': 'xml_read', 'output': 'raw',
                                     'inputs': inputs, 'settings': settings}).value
        expected = {'Code': ' 00123\n', 'Note': '\u00a0A\u00a0', 'White': '\t\n', 'Plain': '00123'}
        assert imported.head(1)[list(expected)].iloc[0].to_dict() == expected
        assert all(imported.logical_types[column] == 'text' for column in expected)
        runner.values['raw'] = imported
        audit_settings = copy.deepcopy(STEP_TEMPLATES['data_audit'])
        audit_settings['rules'] = [{'column': column, 'condition': 'invisible_chars', 'value': ''}
                                   for column in expected]
        audited = runner._data_audit({'type': 'data_audit', 'output': 'audited',
                                     'inputs': {'source': 'raw'}, 'settings': audit_settings}).value.head(1)
        assert audited[list(expected)].iloc[0].to_dict() == expected
        report = audited[AUDITPROBLEME].iloc[0]
        assert 'U+000A' in report and 'U+0009' in report and 'U+00A0' in report
        assert 'Code:' in report and 'Note:' in report and 'White:' in report and 'Plain:' not in report
        assert source.read_bytes() == original
    finally:
        runner.close()
