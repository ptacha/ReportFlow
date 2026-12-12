"""XML editor checkpoints and execution use the same mixed source rows."""
from __future__ import annotations

import zipfile

import pandas as pd
import pytest

from app.checkpoint_sources import checkpoint_file_references
from app.disk_table import RunTableStore
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD
from app.xml_sources import as_xml_source, read_xml_source
from app.xml_structure import XmlStructure, flatten_xml


def checkpoint_for(tmp_path, rows):
    database = tmp_path / 'checkpoint.sqlite3'
    store = RunTableStore(database)
    try:
        store.append_frame('sources', pd.DataFrame(rows, columns=[VOLLSTAENDIGER_PFAD, ARCHIVPFAD, PFAD_IM_ARCHIV]),
                           create=True)
    finally:
        store.close()
    return database


@pytest.mark.parametrize('extension', ['xml', 'csv'])
def test_mixed_checkpoint_preserves_rows_zip_priority_dedup_and_limit(tmp_path, extension):
    first = str(tmp_path / f'first.{extension}')
    alternate = str(tmp_path / f'alternate.{extension}')
    fallback = str(tmp_path / f'fallback.{extension}')
    archive = str(tmp_path / 'archive.zip')
    member = f'folder/second.{extension}'
    database = checkpoint_for(tmp_path, [
        [first, None, None],
        [alternate, archive, member],  # The explicit member wins on this row.
        [fallback, archive, 'not-an-input.txt'],
        [first, '', ''],
        ['', archive, member],
    ])
    expected = [
        {'kind': 'file', 'path': first},
        {'kind': 'zip', 'archive_path': archive, 'member_path': member},
        {'kind': 'file', 'path': fallback},
    ]
    assert checkpoint_file_references(database, 'sources', {f'.{extension}'}, allow_zip=True) == expected
    assert checkpoint_file_references(database, 'sources', {f'.{extension}'}, allow_zip=True, limit=2) == expected[:2]
    # Physical-only consumers still ignore ZIP columns and keep their paths.
    assert checkpoint_file_references(database, 'sources', {f'.{extension}'}) == [
        {'kind': 'file', 'path': path} for path in (first, alternate, fallback)
    ]


def test_empty_zip_columns_do_not_hide_physical_xml(tmp_path):
    path = str(tmp_path / 'source.xml')
    database = checkpoint_for(tmp_path, [[path, '', None]])
    assert checkpoint_file_references(database, 'sources', {'.xml'}, allow_zip=True) == [
        {'kind': 'file', 'path': path}
    ]


def test_xml_checkpoint_uses_runtime_order_for_strict_reference(tmp_path):
    physical = tmp_path / 'first.xml'
    physical.write_text('<Physical><Id>disk</Id></Physical>', encoding='utf-8')
    archive = tmp_path / 'source.zip'
    with zipfile.ZipFile(archive, 'w') as handle:
        handle.writestr('second.xml', '<Archive><Id>zip</Id></Archive>')
    database = checkpoint_for(tmp_path, [[str(physical), '', ''], ['', str(archive), 'second.xml']])
    references = checkpoint_file_references(database, 'sources', {'.xml'}, allow_zip=True)
    assert references[0] == {'kind': 'file', 'path': str(physical)}
    structure = XmlStructure()
    for reference in references:
        root = read_xml_source(as_xml_source(reference))
        fields, repeats = flatten_xml(root)
        if not structure.accepts(root, fields, strict=True):
            structure.add(root, fields, repeats)

    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths,
                            {'id': 'mixed_xml', 'name': 'XML', 'steps': [], 'options': {}})
    source_store = RunTableStore(database)
    try:
        runner.values['sources'] = runner._persist_tabular_value(source_store.head(source_store.ref('sources'), 10), 'sources')
        step = {'id': 'xml', 'name': 'XML', 'type': 'xml_read', 'output': 'data',
                'inputs': {'source': 'sources'}, 'settings': {
                    'structure_mode': 'strict', 'multiple_mode': 'separate',
                    'discovered_xml_paths': structure.path_labels(),
                    'xml_structure_contract': structure.to_contract(), 'rejected_output': 'rejected',
                }}
        assert runner._xml_sources(step) == [as_xml_source(reference) for reference in references]
        result = runner._xml_read(step)
        assert result.value.head(5)['Physical.Id'].tolist() == ['disk']
        assert result.extras['rejected'].head(5)['_Service.Dateiname'].tolist() == ['second.xml']
    finally:
        runner.close()
        source_store.close()
