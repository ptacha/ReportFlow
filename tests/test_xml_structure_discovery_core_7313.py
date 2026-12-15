"""XML editor discovery preserves schema, source identity and text in its sample."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import warnings
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pandas as pd
import pytest

from app.checkpoint_sources import checkpoint_file_references
from app.core.xml_structure_discovery import XML_STRUCTURE_MAX_FILES, discover_xml_structure
from app.disk_table import RunTableStore
from app.system_columns import ARCHIVPFAD, DATEIENDUNG, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD
from app.task_catalog import STEP_TEMPLATES
from app.xml_sources import read_xml_source, xml_source
from app.xml_structure import XmlStructure, flatten_xml
from app.zip_member_identity import zip_member_references
from app.zip_pdf_source import virtual_zip_path


def snapshot(folder, **settings):
    return {'step_type': 'xml_read', 'base_directory': str(folder), 'selected_output': None,
            'settings': {'source_directory': str(folder), 'prefix_to_remove': 'Root', **settings}}


def write(folder, name, document):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding='utf-8')
    return path


def checkpoint(tmp_path, rows):
    database = tmp_path / 'references.sqlite3'
    store = RunTableStore(database)
    try:
        store.append_frame('sources', pd.DataFrame(rows, columns=[VOLLSTAENDIGER_PFAD, ARCHIVPFAD, PFAD_IM_ARCHIV]),
                           create=True)
    finally:
        store.close()
    return {'checkpoint_database': str(database), 'checkpoint_table': 'sources', 'checkpoint_limited': False}


def test_import_does_not_load_qt():
    code = ('import sys; import app.core.xml_structure_discovery; '
            'assert not any(k.startswith(("PySide", "PyQt")) for k in sys.modules)')
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr


def test_folder_schema_stops_after_25_documents_and_preserves_inputs(tmp_path):
    originals = {}
    for index in range(137):
        late = {24: '<LastSampled>sample value</LastSampled>', 25: '<Unseen>hidden</Unseen>'}.get(index, '')
        path = write(tmp_path, f'A{index:03d}.xml', f'<Root><Id> 00{index:03d} </Id>{late}</Root>')
        originals[path] = path.read_bytes()
    request = snapshot(tmp_path)
    before = copy.deepcopy(request)
    events = []
    result = discover_xml_structure(request, events.append)
    assert result['status'] == 'ok', result
    assert result['files'] == result['records'] == result['accepted_files'] == XML_STRUCTURE_MAX_FILES == 25
    assert result['rejected_files'] == 0
    assert result['xml_structure_checked'] is False
    assert result['xml_structure_partial'] is True
    assert '25 Dateien' in result['message']
    assert result['columns'] == ['Id', 'LastSampled']
    assert result['preview'] == {'columns': ['Id', 'LastSampled'],
                                 'rows': [[f' 00{index:03d} ', ''] for index in range(5)]}
    assert [Path(event['path']).name for event in events if event['phase'] == 'xml_open'] == [
        f'A{index:03d}.xml' for index in range(XML_STRUCTURE_MAX_FILES)]
    assert all(event['max_files'] == XML_STRUCTURE_MAX_FILES and event['max_records'] is None for event in events)
    assert result['folders'] == 1
    assert result['max_files'] == XML_STRUCTURE_MAX_FILES and result['max_records'] is None
    assert request == before
    assert all(path.read_bytes() == data for path, data in originals.items())
    assert json.loads(json.dumps(result)) == result


@pytest.mark.parametrize('first_valid', [False, True])
def test_unreadable_documents_consume_the_xml_sample_budget(tmp_path, first_valid):
    for index in range(XML_STRUCTURE_MAX_FILES):
        payload = '<Root><Id>sampled</Id></Root>' if index == 0 and first_valid else '<Root><Id>broken'
        write(tmp_path, f'{index:02}.xml', payload)
    write(tmp_path, '25.xml', '<Root><Unseen>outside sample</Unseen></Root>')

    result = discover_xml_structure(snapshot(tmp_path))

    assert result['files'] == XML_STRUCTURE_MAX_FILES
    assert result['accepted_files'] == int(first_valid)
    assert result['rejected_files'] == XML_STRUCTURE_MAX_FILES - int(first_valid)
    assert result['xml_structure_checked'] is False
    if first_valid:
        assert result['status'] == 'ok' and result['xml_structure_partial'] is True
        assert result['columns'] == ['Id']
    else:
        assert result['status'] == 'error' and '25 XML-Dateien' in result['message']
        assert not result['columns']


def test_xml_worker_sends_throttled_partial_contracts_before_final_layout(tmp_path, monkeypatch):
    from app.core import xml_structure_discovery
    from app.core.csv_structure_process import structure_worker

    write(tmp_path, '01.xml', '<Root><Id>sample value</Id></Root>')
    write(tmp_path, '02.xml', '<Root><Id>2</Id><Quick>2</Quick></Root>')
    write(tmp_path, '03.xml', '<Root><Id>3</Id><Timed>3</Timed></Root>')
    write(tmp_path, '04.xml', '<Root><Id>4</Id><Last>4</Last></Root>')
    write(tmp_path, '05.xml', '<Root><Id>broken')
    ticks = iter([0.0, 0.2, 1.3, 1.4, 1.5])
    monkeypatch.setattr(xml_structure_discovery, 'monotonic', lambda: next(ticks))

    packets = []

    class Connection:
        send = packets.append

        def close(self):
            pass

    structure_worker(Connection(), snapshot(tmp_path))

    partials = [data for kind, data in packets if kind == 'partial']
    assert [data['files'] for data in partials] == [1, 3, 5]
    assert [data['accepted_files'] for data in partials] == [1, 3, 4]
    assert [data['records'] for data in partials] == [1, 3, 4]
    assert [data['rejected_files'] for data in partials] == [0, 0, 1]
    assert all(set(data) == {'xml_structure_contract', 'files', 'records', 'accepted_files', 'rejected_files'}
               for data in partials)
    assert [XmlStructure.from_contract(data['xml_structure_contract']).layout(prefix='Root')[0]
            for data in partials] == [['Id'], ['Id', 'Quick', 'Timed'], ['Id', 'Quick', 'Timed', 'Last']]
    layout_notice = next(index for index, (kind, data) in enumerate(packets)
                         if kind == 'progress' and data['phase'] == 'xml_layout')
    assert packets[layout_notice - 1] == ('partial', partials[-1])
    assert packets[-1][0] == 'result' and packets[-1][1]['status'] == 'ok'
    assert packets[-1][1]['xml_structure_checked'] is True
    assert not packets[-1][1].get('xml_structure_partial')
    assert packets[-1][1]['preview']['rows'][0][0] == 'sample value'


@pytest.mark.parametrize('strict,accepted,rejected', [('strict', 2, 3), ('flexible', 4, 1)])
def test_strict_and_flexible_rejections_use_existing_qualified_schema_rules(tmp_path, strict, accepted, rejected):
    for name, document in [
        ('1.xml', '<Root><Id>001</Id></Root>'),
        ('2.xml', '<Root><Id>002</Id><Extra>new</Extra></Root>'),
        ('3.xml', '<Other><Id>003</Id></Other>'),
        ('4.xml', '<Root><Unrelated>004</Unrelated></Root>'),
        ('5.xml', '<Root><Id>broken'),
    ]:
        write(tmp_path, name, document)
    result = discover_xml_structure(snapshot(tmp_path, structure_mode=strict))
    assert result['status'] == 'ok'
    assert result['files'] == 5
    assert result['records'] == result['accepted_files'] == accepted
    assert result['rejected_files'] == len(result['errors']) == rejected
    assert result['xml_structure_checked'] is True
    if strict == 'strict':
        assert result['columns'] == ['Id', 'Extra']
        assert any('Wurzelelement' in error for error in result['errors'])
        assert any('keine gemeinsamen Datenfelder' in error for error in result['errors'])


def test_attributes_join_separator_missing_and_payload_whitespace_are_literal(tmp_path):
    write(tmp_path, 'a.xml', '<Root flag="001"><Id> 001 </Id><Tag>A</Tag><Tag>B</Tag></Root>')
    write(tmp_path, 'b.xml', '<Root><Id>002</Id><Optional>yes</Optional></Root>')
    result = discover_xml_structure(snapshot(tmp_path, include_attributes=True, multiple_mode='join',
        separator_mode='custom', separator_custom=' | ', missing_value_mode='custom', missing_value_custom=' ? '))
    assert result['status'] == 'ok', result
    assert result['columns'] == ['@flag', 'Id', 'Tag', 'Optional']
    assert result['preview']['rows'] == [['001', ' 001 ', 'A | B', ' ? '], [' ? ', '002', ' ? ', 'yes']]


def test_optional_repeated_groups_keep_associations_in_join_mode(tmp_path):
    write(tmp_path, 'a.xml', '<Root><Row><Id>A</Id><Value>1</Value></Row><Row><Id>B</Id></Row></Root>')
    result = discover_xml_structure(snapshot(tmp_path, multiple_mode='join', missing_value_mode='unbekannt'))
    assert result['status'] == 'ok', result
    row = dict(zip(result['columns'], result['preview']['rows'][0]))
    assert row == {'Row[0].Id': 'A', 'Row[0].Value': '1', 'Row[1].Id': 'B', 'Row[1].Value': 'unbekannt'}


def test_saved_namespace_contract_survives_reordered_current_document(tmp_path):
    document = '<Root xmlns:a="urn:a" xmlns:b="urn:b"><a:Code>A</a:Code><b:Code>B</b:Code></Root>'
    file = write(tmp_path, 'source.xml', document)
    first = discover_xml_structure(snapshot(tmp_path))
    file.write_text('<Root xmlns:a="urn:a" xmlns:b="urn:b"><b:Code>B2</b:Code><a:Code>A2</a:Code></Root>', encoding='utf-8')
    second = discover_xml_structure(snapshot(tmp_path, xml_structure_contract=first['xml_structure_contract'],
                                             discovered_xml_paths=first['columns']))
    assert first['columns'] == second['columns'] == ['Code', 'Code_2']
    assert second['preview']['rows'] == [['A2', 'B2']]


@pytest.mark.parametrize('saved_baseline', [False, True])
def test_all_rejected_is_checked_diagnostic_and_preserves_saved_baseline(tmp_path, saved_baseline):
    write(tmp_path, 'broken.xml', '<Root><Id>broken')
    settings = {}
    if saved_baseline:
        root = ET.fromstring('<Root><Id>old</Id></Root>')
        structure = XmlStructure()
        values, repeats = flatten_xml(root)
        structure.add(root, values, repeats)
        settings = {'xml_structure_contract': structure.to_contract(), 'discovered_xml_paths': ['Id']}
    partials = []
    result = discover_xml_structure(snapshot(tmp_path, **settings), report_partial=partials.append)
    assert result['status'] == 'ok', result
    assert result['xml_structure_checked'] is True
    assert result['files'] == result['rejected_files'] == len(result['errors']) == 1
    assert result['records'] == result['accepted_files'] == 0
    assert result['columns'] == (['Id'] if saved_baseline else [])
    assert result['preview']['rows'] == []
    assert not partials


def test_empty_source_stays_uninspected_error(tmp_path):
    result = discover_xml_structure(snapshot(tmp_path))
    assert result['status'] == 'error'
    assert result['xml_structure_checked'] is False
    assert result['files'] == 0
    assert 'Keine passenden XML' in result['message']


def test_checkpoint_preserves_mixed_row_order_and_zip_identity_within_sample(tmp_path):
    disk = write(tmp_path, 'disk.xml', '<Root><Id>disk</Id></Root>')
    archive = tmp_path / 'source.zip'
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        with zipfile.ZipFile(archive, 'w') as handle:
            handle.writestr('same.xml', '<Root><Id>first member</Id></Root>')
            handle.writestr('same.xml', '<Root><Id>second member</Id></Root>')
            for index in range(101):
                handle.writestr(f'{index}.xml', f'<Root><Id>{index}</Id>'
                                + ('<Late>seen</Late>' if index == 100 else '') + '</Root>')
    with zipfile.ZipFile(archive) as handle:
        members = [reference for _info, reference in zip_member_references(handle)]
    rows = [[str(tmp_path / 'ignored.pdf'), '', ''], [str(disk), '', ''],
            *[['', str(archive), member] for member in members], [str(disk), '', '']]
    request = snapshot(tmp_path)
    request['selected_output'] = checkpoint(tmp_path, rows)
    events = []
    result = discover_xml_structure(request, events.append)
    assert result['status'] == 'ok', result
    assert result['xml_structure_partial'] is True
    assert result['files'] == result['records'] == XML_STRUCTURE_MAX_FILES
    assert result['columns'] == ['Id']
    assert result['preview']['rows'][:3] == [['disk'], ['first member'], ['second member']]
    assert max(event.get('checkpoint_rows', 0) for event in events) == XML_STRUCTURE_MAX_FILES + 1
    assert 'selected_output_checkpoint' not in result


def test_limited_checkpoint_regenerates_complete_upstream_without_running_edited_or_later_tasks(tmp_path):
    incoming = tmp_path / 'incoming'
    incoming.mkdir()
    for index in range(137):
        write(incoming, f'{index:03d}.xml', f'<Root><Id>{index}</Id></Root>')
    old_checkpoint = checkpoint(tmp_path, [[str(incoming / '000.xml'), '', '']])
    old_checkpoint['checkpoint_limited'] = True
    def task(kind, name, output, source='', **settings):
        return {'id': name, 'name': name, 'type': kind, 'output': output,
                'inputs': {'source': source} if source else {},
                'settings': {**copy.deepcopy(STEP_TEMPLATES[kind]), **settings}}
    target = tmp_path / 'must-not-exist.xlsx'
    scenario = {'id': 'xml_complete_worker', 'name': 'XML', 'options': {}, 'steps': [
        task('file_list', 'listing', 'files', source_directory=str(incoming), include_extensions=['.xml']),
        task('xml_read', 'edited', 'xml', 'files'),
        task('excel_export', 'later', 'export', 'xml', output_file_name=str(target))]}
    data = tmp_path / 'data'
    request = snapshot(tmp_path)
    request['selected_output'] = old_checkpoint
    request['upstream'] = {'scenario': scenario, 'reference': 'files', 'paths': {
        'app_dir': str(tmp_path), 'data_dir': str(data), 'scenarios_dir': str(data / 'scenarios'),
        'logs_dir': str(data / 'logs'), 'portable_mode': True}}
    partials = []
    result = discover_xml_structure(request, report_partial=partials.append)
    assert result['status'] == 'ok', result
    assert result['xml_structure_partial'] is True
    assert result['files'] == result['records'] == XML_STRUCTURE_MAX_FILES
    assert result['columns'] == ['Id']
    source_checkpoint = result['selected_output_checkpoint']
    assert source_checkpoint['checkpoint_limited'] is False
    references = checkpoint_file_references(source_checkpoint['checkpoint_database'],
                                           source_checkpoint['checkpoint_table'], {'.xml'})
    assert len(references) == 137
    assert partials[0]['selected_output_checkpoint'] == source_checkpoint
    assert partials[-1]['files'] == XML_STRUCTURE_MAX_FILES
    assert not target.exists()


@pytest.mark.parametrize('in_zip', [False, True])
def test_progress_reader_preserves_tree_and_reports_real_bytes_and_nodes(tmp_path, in_zip):
    document = '<Root>' + ''.join(f'<Id flag="{index}"> 00{index} </Id>' for index in range(600)) + '</Root>'
    if in_zip:
        path = tmp_path / 'source.zip'
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('source.xml', document)
        source = xml_source(path, archive=str(path), member='source.xml')
    else:
        source = xml_source(write(tmp_path, 'source.xml', document))
    plain = read_xml_source(source)
    events = []
    progress_tree = read_xml_source(source, report_progress=events.append)
    assert ET.tostring(plain) == ET.tostring(progress_tree)
    assert max(event.get('bytes_read', 0) for event in events) == len(document.encode())
    assert max(event.get('xml_nodes', 0) for event in events) == 601
    assert any(0 < event.get('xml_nodes', 0) < 601 for event in events)
    flatten_events = []
    assert flatten_xml(plain, attributes=True) == flatten_xml(progress_tree, attributes=True,
                                                            report_progress=flatten_events.append)
    assert flatten_events[-1]['work_units'] == 601


def test_invalid_prefix_falls_back_without_discarding_saved_contract(tmp_path):
    write(tmp_path, 'source.xml', '<Root><Id>001</Id></Root>')
    result = discover_xml_structure(snapshot(tmp_path, prefix_to_remove='Root.Id'))
    assert result['status'] == 'ok'
    assert result['prefix_to_remove'] == ''
    assert result['prefix_options'] == ['Root']
    assert result['columns'] == ['Root.Id']


def test_layout_resource_guard_is_error_instead_of_silent_column_truncation(tmp_path):
    write(tmp_path, 'wide.xml', '<Root>' + ''.join(f'<F{index}>x</F{index}>' for index in range(1901)) + '</Root>')
    result = discover_xml_structure(snapshot(tmp_path))
    assert result['status'] == 'error'
    assert 'Spalten' in result['message']
    assert result['xml_structure_checked'] is False
    assert result['columns'] == []


def test_recursive_and_hidden_settings_are_preserved(tmp_path):
    write(tmp_path, 'first.xml', '<Root><Id>root</Id></Root>')
    write(tmp_path, 'nested/second.xml', '<Root><Id>nested</Id><Nested>x</Nested></Root>')
    write(tmp_path, '.hidden/third.xml', '<Root><Id>hidden</Id><Hidden>x</Hidden></Root>')
    shallow = discover_xml_structure(snapshot(tmp_path, recursive=False))
    filtered = discover_xml_structure(snapshot(tmp_path, include_hidden_files=False))
    complete = discover_xml_structure(snapshot(tmp_path))
    assert (shallow['files'], filtered['files'], complete['files']) == (1, 2, 3)
    assert 'Nested' in filtered['columns'] and 'Hidden' not in filtered['columns']
    assert 'Hidden' in complete['columns']


@pytest.mark.parametrize('with_progress', [False, True])
def test_optional_progress_preserves_per_document_size_guard(tmp_path, monkeypatch, with_progress):
    from app import xml_sources
    path = write(tmp_path, 'large.xml', '<Root><Id>001</Id></Root>')
    monkeypatch.setattr(xml_sources, 'MAX_XML_BYTES', 10)
    events = []
    with pytest.raises(ValueError, match='größer'):
        read_xml_source(xml_source(path), report_progress=events.append if with_progress else None)
    assert not any(event.get('phase') == 'xml_open' for event in events)


def test_missing_zip_checkpoint_generates_all_members_and_keeps_duplicate_identity(tmp_path):
    incoming = tmp_path / 'archives'
    incoming.mkdir()
    originals = {}
    for index in range(29):
        archive = incoming / f'{index:02d}.zip'
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with zipfile.ZipFile(archive, 'w') as handle:
                if index == 0:
                    handle.writestr('same.xml', '<Root><Id>duplicate first</Id></Root>')
                    handle.writestr('same.xml', '<Root><Id>duplicate second</Id></Root>')
                for member in range(5):
                    late = '<Late>last archive</Late>' if (index, member) == (28, 4) else ''
                    handle.writestr(f'{member}.xml', f'<Root><Id>{index}-{member}</Id>{late}</Root>')
        originals[archive] = archive.read_bytes()
    def task(kind, name, output, source='', **settings):
        return {'id': name, 'name': name, 'type': kind, 'output': output,
                'inputs': {'source': source} if source else {},
                'settings': {**copy.deepcopy(STEP_TEMPLATES[kind]), **settings}}
    scenario = {'id': 'xml_zip_worker', 'name': 'XML ZIP', 'options': {}, 'steps': [
        task('file_list', 'listing', 'archives', source_directory=str(incoming), include_extensions=['.zip']),
        task('zip_content', 'members', 'files', 'archives', source_directory=str(incoming)),
        task('xml_read', 'edited', 'xml', 'files')]}
    data = tmp_path / 'data'
    request = snapshot(tmp_path)
    request['selected_output'] = {'value': 'files'}
    request['upstream'] = {'scenario': scenario, 'reference': 'files', 'paths': {
        'app_dir': str(tmp_path), 'data_dir': str(data), 'scenarios_dir': str(data / 'scenarios'),
        'logs_dir': str(data / 'logs'), 'portable_mode': True}}
    result = discover_xml_structure(request)
    assert result['status'] == 'ok', result
    assert result['xml_structure_partial'] is True
    assert result['files'] == result['records'] == result['accepted_files'] == XML_STRUCTURE_MAX_FILES, result
    assert result['rejected_files'] == 0
    assert result['columns'] == ['Id']
    assert result['preview']['rows'][:2] == [['duplicate first'], ['duplicate second']]
    source_checkpoint = result['selected_output_checkpoint']
    assert source_checkpoint['checkpoint_limited'] is False
    references = checkpoint_file_references(source_checkpoint['checkpoint_database'],
                                           source_checkpoint['checkpoint_table'], {'.xml'}, allow_zip=True)
    assert len(references) == 147
    assert references[-1]['archive_path'] == str(incoming / '28.zip')
    assert all(path.read_bytes() == content for path, content in originals.items())


def test_xml_structure_refreshes_complete_listing_when_zip_files_change(tmp_path):
    incoming = tmp_path / 'incoming'
    incoming.mkdir()
    old = incoming / 'removed.zip'
    with zipfile.ZipFile(old, 'w') as archive:
        archive.writestr('records.xml', '<Root><Id>old archive</Id></Root>')

    steps = [
        {'id': 'zip', 'name': 'ZIP', 'type': 'zip_content', 'output': 'members', 'inputs': {},
         'settings': {**copy.deepcopy(STEP_TEMPLATES['zip_content']), 'source_directory': str(incoming)}},
        {'id': 'filter', 'name': 'Filter', 'type': 'filter_rows', 'output': 'filtered', 'inputs': {'source': 'members'},
         'settings': {**copy.deepcopy(STEP_TEMPLATES['filter_rows']), 'conditions': [
             {'column': DATEIENDUNG, 'operator': 'equals', 'value': '.xml'},
         ]}},
    ]
    data = tmp_path / 'data'
    request = snapshot(tmp_path)
    request['selected_output'] = {'value': 'filtered'}
    request['upstream'] = {
        'scenario': {'id': 'xml_live_zip', 'name': 'XML ZIP', 'scenario_revision': 1, 'steps': steps},
        'reference': 'filtered',
        'paths': {'app_dir': str(tmp_path), 'data_dir': str(data), 'scenarios_dir': str(data / 'scenarios'),
                  'logs_dir': str(data / 'logs'), 'portable_mode': True},
    }
    original = discover_xml_structure(request)
    assert original['preview']['rows'] == [['old archive']]
    saved_checkpoint = original['selected_output_checkpoint']
    assert saved_checkpoint['checkpoint_limited'] is False
    request['selected_output'].update(saved_checkpoint)

    old.rename(tmp_path / old.name)
    current = incoming / 'current.zip'
    with zipfile.ZipFile(current, 'w') as archive:
        archive.writestr('records.xml', '<Root><Id>current archive</Id></Root>')
        archive.writestr('ignored.txt', 'not XML')

    result = discover_xml_structure(request)
    assert result['status'] == 'ok', result
    assert result['preview']['rows'] == [['current archive']]
    assert result['rejected_files'] == 0
    assert result['selected_output_checkpoint']['checkpoint_database'] != saved_checkpoint['checkpoint_database']


@pytest.mark.parametrize('extension', ['csv', 'xml'])
def test_checkpoint_virtual_duplicate_identity_matches_runtime_before_dedup(tmp_path, extension):
    from app.checkpoint_sources import checkpoint_file_references, iter_checkpoint_file_references
    archive = tmp_path / 'duplicates.zip'
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        with zipfile.ZipFile(archive, 'w') as handle:
            handle.writestr(f'same.{extension}', 'first')
            handle.writestr(f'same.{extension}', 'second')
            handle.writestr(f'plain.{extension}', 'legacy')
    with zipfile.ZipFile(archive) as handle:
        members = zip_member_references(handle)
    rows = [[virtual_zip_path(archive, reference), str(archive), info.filename]
            for info, reference in members]
    selected = checkpoint(tmp_path, [*rows, rows[0]])
    expected = [{'kind': 'zip', 'archive_path': str(archive), 'member_path': reference}
                for _info, reference in members]
    database = selected['checkpoint_database']
    assert checkpoint_file_references(database, 'sources', {f'.{extension}'}, allow_zip=True) == expected
    assert list(iter_checkpoint_file_references(database, 'sources', {f'.{extension}'}, allow_zip=True)) == expected
    assert list(iter_checkpoint_file_references(database, 'sources', {f'.{extension}'}, allow_zip=True, limit=2)) == expected[:2]
    assert expected[-1]['member_path'] == f'plain.{extension}'


def test_relative_checkpoint_database_resolves_against_snapshot_base(tmp_path):
    file = write(tmp_path, 'source.xml', '<Root><Id>relative checkpoint</Id></Root>')
    selected = checkpoint(tmp_path, [[str(file), '', '']])
    selected['checkpoint_database'] = Path(selected['checkpoint_database']).name
    request = snapshot(tmp_path)
    request['selected_output'] = selected
    result = discover_xml_structure(request)
    assert result['status'] == 'ok', result
    assert result['files'] == 1
    assert result['preview']['rows'] == [['relative checkpoint']]
