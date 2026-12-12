"""Mass XML imports must consume each source once and publish exact text."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.provenance import PROVENANCE_SOURCE_PATH
from app.tasks import xml_runtime
from app.tasks.xml_staging import XmlStage


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    instance = ScenarioRunner(ScenarioRepository(paths), paths,
        {'id': 'xml_bulk', 'name': 'XML bulk', 'steps': [], 'options': {}}, run_id='xml_bulk')
    yield instance
    instance.close()


def step(folder, **settings):
    return {'id': 'xml', 'type': 'xml_read', 'name': 'XML', 'output': 'xml_data', 'inputs': {},
            'settings': {'source_directory': str(folder), 'recursive': False,
                         'structure_mode': 'strict', 'multiple_mode': 'separate',
                         'prefix_to_remove': 'Root', 'rejected_output': 'xml_rejected', **settings}}


def write(folder, name, document):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / name
    file.write_text(document, encoding='utf-8')
    return file


def tables(runner):
    with runner._store().connect() as db:
        return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def observe_reads(monkeypatch, *, before_read=None):
    original = xml_runtime.read_xml_source
    calls = Counter()

    def read(source, **kwargs):
        if before_read is not None:
            before_read(source, calls)
        calls[source.label] += 1
        return original(source, **kwargs)

    monkeypatch.setattr(xml_runtime, 'read_xml_source', read)
    return calls


def test_1985_documents_once_written_before_next_open_exact_order_and_text(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    count = 1985
    for index in range(count):
        late = '<Value>second</Value><Late>последний</Late><Quelldatei>source field</Quelldatei>' if index == count - 1 else ''
        write(source, f'{index:05}.xml',
              f'<Root><Id>{index:07}</Id><Value> 5,0 </Value><Date>01.10.2026</Date>{late}</Root>')
    staged_before_second = []

    def before_read(_source, calls):
        if sum(calls.values()) == 1:
            with runner._store().connect() as db:
                private = [row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'xml_qualified_stage%'")]
                assert len(private) == 1
                staged_before_second.append(db.execute(f'SELECT COUNT(*) FROM "{private[0]}"').fetchone()[0])

    calls = observe_reads(monkeypatch, before_read=before_read)
    result = runner._xml_read(step(source, add_source_file_column=True))
    frame = result.value.head(count + 1)
    assert staged_before_second == [1]
    assert len(calls) == count and set(calls.values()) == {1}
    assert result.value.row_count == count
    assert frame['Id'].tolist() == [f'{index:07}' for index in range(count)]
    assert frame['Value[0]'].tolist() == [' 5,0 '] * count
    assert frame['Date'].tolist() == ['01.10.2026'] * count
    assert frame['Value[1]'].tolist() == [''] * (count - 1) + ['second']
    assert frame['Late'].tolist() == [''] * (count - 1) + ['последний']
    assert frame['Quelldatei'].tolist() == [''] * (count - 1) + ['source field']
    assert frame['_Service.Quelldatei'].tolist() == [f'{index:05}.xml' for index in range(count)]
    assert frame[PROVENANCE_SOURCE_PATH].tolist() == [str(source / f'{index:05}.xml') for index in range(count)]
    assert set(result.value.logical_types.values()) == {'text'}
    assert result.extras['xml_rejected'].row_count == 0
    assert not any(name.startswith('xml_qualified_stage') for name in tables(runner))


def test_single_pass_preserves_namespace_attributes_mixed_text_and_join(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    write(source, 'a.xml', '<Root xmlns:a="urn:a" xmlns:b="urn:b">before'
          '<a:Code code="001">A</a:Code>after<b:Code>B</b:Code>'
          '<Item><Id>01</Id><V> one </V><V>two</V></Item></Root>')
    write(source, 'b.xml', '<Root xmlns:a="urn:a"><a:Code code="002">C</a:Code>'
          '<Item><Id>02</Id></Item><Item><Id>03</Id><Extra>late</Extra></Item></Root>')
    calls = observe_reads(monkeypatch)
    result = runner._xml_read(step(source, include_attributes=True, multiple_mode='join', separator_mode=' | ', missing_value='missing'))
    frame = result.value.head(3)
    assert set(calls.values()) == {1}
    assert frame['Item[0].V'].tolist() == [' one  | two', 'missing']
    assert frame['Item[1].Id'].tolist() == ['missing', '03']
    assert frame['Item[0].Extra'].tolist() == ['missing', 'missing']
    assert frame['Item[1].Extra'].tolist() == ['missing', 'late']
    first = frame.iloc[0].tolist()
    assert all(value in first for value in ('A', 'B', '001', 'before', 'after'))
    assert set(result.value.logical_types.values()) == {'text'}


def test_strict_and_corrupt_documents_rejected_once_without_losing_valid_rows(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    for index in range(30):
        write(source, f'{index:03}.xml', f'<Root><Id>{index:04}</Id></Root>')
    write(source, 'wrong.xml', '<Other><Id>x</Id></Other>')
    write(source, 'broken.xml', '<Root><Id></Root>')
    calls = observe_reads(monkeypatch)
    result = runner._xml_read(step(source))
    assert len(calls) == 32 and set(calls.values()) == {1}
    assert result.value.head(31)['Id'].tolist() == [f'{index:04}' for index in range(30)]
    rejected = result.extras['xml_rejected'].head(4)
    assert set(rejected['_Service.Dateiname']) == {'wrong.xml', 'broken.xml'}
    assert rejected['_Service.Grund'].str.len().gt(0).all()


def test_preview_uses_late_structure_without_rereading_sources(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    for index in range(10):
        late = '<Value>second</Value>' if index == 6 else ''
        write(source, f'{index:03}.xml', f'<Root><Id>{index:03}</Id><Value>first</Value>{late}</Root>')
    runner.preview_mode = True
    runner.preview_file_limit = 7
    runner.preview_row_limit = 3
    calls = observe_reads(monkeypatch)
    result = runner._xml_read(step(source))
    assert len(calls) == 7 and set(calls.values()) == {1}
    assert result.value.head(4)[['Id', 'Value[0]', 'Value[1]']].values.tolist() == [
        [f'{index:03}', 'first', ''] for index in range(3)]


def test_cancellation_inside_xml_parse_propagates_and_removes_spool(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    for index in range(3):
        write(source, f'{index}.xml', f'<Root><Id>{index}</Id></Root>')
    before = tables(runner)
    stop = [False]
    runner.cancel_check = lambda: stop[0]

    def before_read(_source, calls):
        if sum(calls.values()) == 1:
            stop[0] = True

    calls = observe_reads(monkeypatch, before_read=before_read)
    with pytest.raises(ScenarioCancelled):
        runner._xml_read(step(source))
    assert sum(calls.values()) == 2
    assert runner.warnings == []
    assert tables(runner) == before


def test_cancellation_after_result_write_removes_partial_output(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    for index in range(8):
        write(source, f'{index}.xml', f'<Root><Id>{index}</Id></Root>')
    runner.chunk_size = 2
    before = tables(runner)
    stop = [False]
    runner.cancel_check = lambda: stop[0]
    original = runner._store().append_frame

    def append(*args, **kwargs):
        original(*args, **kwargs)
        stop[0] = True

    monkeypatch.setattr(runner._store(), 'append_frame', append)
    with pytest.raises(ScenarioCancelled):
        runner._xml_read(step(source))
    assert tables(runner) == before


@pytest.mark.parametrize('failure_phase', ['stage', 'output'])
def test_storage_failure_aborts_instead_of_rejecting_source_and_rolls_back(tmp_path, runner, monkeypatch, failure_phase):
    source = tmp_path / 'xml'
    write(source, 'a.xml', '<Root><Id>001</Id></Root>')
    before = tables(runner)
    if failure_phase == 'stage':
        original = XmlStage.append

        def append(self, *args, **kwargs):
            original(self, *args, **kwargs)
            raise OSError('controlled stage write failure')

        monkeypatch.setattr(XmlStage, 'append', append)
    else:
        original = runner._store().append_frame

        def append(*args, **kwargs):
            original(*args, **kwargs)
            raise OSError('controlled output write failure')

        monkeypatch.setattr(runner._store(), 'append_frame', append)
    with pytest.raises(OSError, match='controlled'):
        runner._xml_read(step(source))
    assert runner.warnings == []
    assert tables(runner) == before


@pytest.mark.parametrize('action', ['change', 'delete'])
def test_read_xml_snapshot_survives_source_change_after_final_write(tmp_path, runner, monkeypatch, action):
    source = tmp_path / 'xml'
    file = write(source, 'a.xml', '<Root><Id>001</Id></Root>')
    original = runner._store().append_frame
    changed = []

    def append(*args, **kwargs):
        original(*args, **kwargs)
        if not changed:
            if action == 'delete':
                file.unlink()
            else:
                file.write_text('<Root><Id>999</Id></Root>', encoding='utf-8')
            changed.append(True)

    monkeypatch.setattr(runner._store(), 'append_frame', append)
    result = runner._xml_read(step(source))
    assert changed == [True]
    assert result.value.head(2)['Id'].tolist() == ['001']
    assert result.extras['xml_rejected'].row_count == 0
    assert not any(name.startswith('xml_qualified_stage') for name in tables(runner))


def test_local_row_rejection_after_written_batch_keeps_outputs_and_cleans_spool(tmp_path, runner, monkeypatch):
    source = tmp_path / 'xml'
    for index in range(5):
        write(source, f'{index}.xml', f'<Root><Id>{index:03}</Id></Root>')
    runner.chunk_size = 2
    original = xml_runtime.flattened_row
    calls = [0]

    def render(*args, **kwargs):
        calls[0] += 1
        if calls[0] == 3:
            raise ValueError('controlled per-document projection error')
        return original(*args, **kwargs)

    monkeypatch.setattr(xml_runtime, 'flattened_row', render)
    result = runner._xml_read(step(source))
    assert result.value.head(6)['Id'].tolist() == ['000', '001', '003', '004']
    rejected = result.extras['xml_rejected'].head(2)
    assert rejected['_Service.Dateiname'].tolist() == ['2.xml']
    assert rejected['_Service.Grund'].tolist() == ['controlled per-document projection error']
    assert not any(name.startswith('xml_qualified_stage') for name in tables(runner))


@pytest.mark.parametrize('closing_failure', ['error', 'cancel'])
def test_zip_scope_close_failure_cannot_publish_partial_outputs(tmp_path, runner, monkeypatch, closing_failure):
    source = tmp_path / 'xml'
    write(source, 'a.xml', '<Root><Id>001</Id></Root>')
    before = tables(runner)
    stop = [False]
    runner.cancel_check = lambda: stop[0]

    @contextmanager
    def scope():
        yield
        if closing_failure == 'error':
            raise OSError('controlled archive close failure')
        stop[0] = True

    monkeypatch.setattr(xml_runtime, 'scoped_zip_session', scope)
    expected = OSError if closing_failure == 'error' else ScenarioCancelled
    with pytest.raises(expected):
        runner._xml_read(step(source))
    assert tables(runner) == before
