"""File-list owner modes preserve rows and bound optional network work."""
from __future__ import annotations

from collections import deque
from pathlib import Path

import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import BESITZER, DATEINAME, FILE_LIST_SCHEMA
from app.tasks import file_runtime


class ResolverFactory:
    """Replace only the OS boundary; retain the actual file-list pipeline."""

    def __init__(self, scripts=(), on_lookup=None):
        self.scripts = deque(scripts)
        self.on_lookup = on_lookup
        self.instances = []

    def __call__(self, **options):
        factory = self
        script = deque(self.scripts.popleft() if self.scripts else [])

        class Resolver:
            def __init__(self):
                self.options = options
                self.calls = []
                self.closed = False

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                self.close()

            def lookup(self, path):
                from app.file_owner import OwnerLookupResult

                assert not self.closed
                self.calls.append(Path(path))
                if factory.on_lookup is not None:
                    factory.on_lookup(self, Path(path))
                options['check_cancelled']()
                status, elapsed = script.popleft() if script else ('ok', 0.001)
                value = 'DOMAIN\\' + Path(path).stem if status == 'ok' else ''
                return OwnerLookupResult(value=value, status=status, elapsed=elapsed)

            def close(self):
                self.closed = True

        resolver = Resolver()
        self.instances.append(resolver)
        return resolver


@pytest.fixture
def listing(tmp_path, monkeypatch):
    source = tmp_path / 'files'
    source.mkdir()
    for index in range(8):
        (source / f'f_{index:02d}.txt').write_text(f'fixture {index}', encoding='utf-8')
    (source / 'not_selected.csv').write_text('excluded by extension', encoding='utf-8')
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'logs', True)
    repo = ScenarioRepository(paths)
    runner = ScenarioRunner(repo, paths, {
        'id': 'owner_modes', 'name': 'Owner modes', 'steps': [], 'options': {},
    }, run_id='owner_mode_run')
    # Keep candidate order deterministic without limiting this real listing.
    runner.preview_mode = True
    runner.full_file_references = True
    network = {'value': True}
    monkeypatch.setattr(runner, '_is_network_path', lambda _path: network['value'])
    monkeypatch.setattr(runner, '_file_owner', lambda _path: pytest.fail('Unbounded owner call'), raising=False)
    settings = {'source_directory': str(source), 'recursive': False, 'include_extensions': ['.txt']}

    def read(mode='auto', *, missing=False):
        configured = dict(settings)
        if not missing:
            configured['owner_mode'] = mode
        ref = runner._file_list({'output': 'files', 'settings': configured})
        return ref.head(100)

    yield runner, network, settings, read
    runner.close()


def assert_intact(frame):
    assert list(frame.columns) == list(FILE_LIST_SCHEMA)
    assert len(frame) == 8
    assert set(frame[DATEINAME]) == {f'f_{index:02d}.txt' for index in range(8)}


@pytest.mark.parametrize('network', [False, True])
@pytest.mark.parametrize('mode', ['never', 'invalid', '', None, 'missing'])
def test_disabled_or_missing_mode_does_no_owner_work(listing, monkeypatch, network, mode):
    runner, network_state, _settings, read = listing
    network_state['value'] = network
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', lambda **_kw: pytest.fail('Owner helper created'))
    frame = read(mode, missing=mode == 'missing')
    assert_intact(frame)
    assert frame[BESITZER].tolist() == [''] * 8
    assert any('Besitzer' in line for line in runner.log_messages)


@pytest.mark.parametrize('mode', ['auto', 'always'])
def test_fast_network_reads_owners_without_changing_matches(listing, monkeypatch, mode):
    factory = ResolverFactory()
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3](mode)
    assert_intact(frame)
    assert frame[BESITZER].tolist() == ['DOMAIN\\' + Path(name).stem for name in frame[DATEINAME]]
    assert len(factory.instances) == 1
    assert len(factory.instances[0].calls) == 8
    assert factory.instances[0].closed


def test_auto_network_stops_repeated_slow_reads_and_keeps_completed_values(listing, monkeypatch):
    factory = ResolverFactory([[('ok', 0.001), ('ok', 0.2), ('ok', 0.2)]])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('auto')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 3
    assert sum(bool(value) for value in frame[BESITZER]) == 3
    assert frame[BESITZER].tolist()[3:] == [''] * 5
    assert factory.instances[0].closed


def test_auto_network_continues_monitoring_after_initial_fast_reads(listing, monkeypatch):
    script = [('ok', 0.001)] * 4 + [('ok', 0.2)] * 2
    factory = ResolverFactory([script])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('auto')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 6
    assert sum(bool(value) for value in frame[BESITZER]) == 6
    assert factory.instances[0].closed


def test_parallel_metadata_workers_honor_one_shared_auto_decision(listing, monkeypatch):
    listing[0].preview_mode = False
    factory = ResolverFactory([[('ok', 0.001), ('ok', 0.2), ('ok', 0.2)]])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('auto')
    assert_intact(frame)
    assert len(factory.instances) == 1
    assert len(factory.instances[0].calls) == 3
    assert len(set(factory.instances[0].calls)) == 3
    assert sum(bool(value) for value in frame[BESITZER]) == 3
    assert factory.instances[0].closed


def test_a_fast_read_resets_the_slow_streak(listing, monkeypatch):
    script = [('ok', 0.2), ('ok', 0.001)] * 4
    factory = ResolverFactory([script])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('auto')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 8
    assert all(frame[BESITZER])


@pytest.mark.parametrize('status', ['timeout', 'error'])
def test_auto_failure_stops_additional_owner_requests_but_not_listing(listing, monkeypatch, status):
    runner, _network, _settings, read = listing
    factory = ResolverFactory([[('ok', 0.001), (status, 2.0)]])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = read('auto')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 2
    assert sum(bool(value) for value in frame[BESITZER]) == 1
    assert factory.instances[0].closed
    assert any('Besitzer' in line for line in runner.log_messages)


def test_unavailable_owner_does_not_disable_other_files(listing, monkeypatch):
    factory = ResolverFactory([[('unavailable', 0.001), ('ok', 0.001)] * 4])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('auto')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 8
    assert sum(bool(value) for value in frame[BESITZER]) == 4
    assert factory.instances[0].closed


def test_always_attempts_every_file_despite_slow_or_failed_requests(listing, monkeypatch):
    factory = ResolverFactory([[('timeout', 2.0), ('error', 0.001)] + [('ok', 0.5)] * 6])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('always')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 8
    assert sum(bool(value) for value in frame[BESITZER]) == 6
    assert factory.instances[0].closed


def test_auto_local_reads_are_not_disabled_by_network_speed_policy(listing, monkeypatch):
    listing[1]['value'] = False
    factory = ResolverFactory([[('ok', 0.5)] * 8])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    frame = listing[3]('auto')
    assert_intact(frame)
    assert len(factory.instances[0].calls) == 8
    assert all(frame[BESITZER])


def test_auto_decision_is_reset_for_the_next_listing(listing, monkeypatch):
    factory = ResolverFactory([[('timeout', 2.0)], [('ok', 0.001)] * 8])
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    first = listing[3]('auto')
    second = listing[3]('auto')
    assert_intact(first)
    assert_intact(second)
    assert first[BESITZER].tolist() == [''] * 8
    assert all(second[BESITZER])
    assert [len(instance.calls) for instance in factory.instances] == [1, 8]
    assert all(instance.closed for instance in factory.instances)


def test_cancellation_closes_the_active_owner_session(listing, monkeypatch):
    runner = listing[0]
    cancelled = {'value': False}
    runner.cancel_check = lambda: cancelled['value']
    factory = ResolverFactory(on_lookup=lambda _resolver, _path: cancelled.update(value=True))
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)
    with pytest.raises(ScenarioCancelled):
        listing[3]('always')
    assert len(factory.instances) == 1
    assert factory.instances[0].closed


def test_table_write_failure_closes_the_active_owner_session(listing, monkeypatch):
    runner = listing[0]
    store = runner._store()
    factory = ResolverFactory()
    monkeypatch.setattr(file_runtime, 'BoundedOwnerResolver', factory)

    def fail_write(*_args, **_kwargs):
        raise OSError('simulated full output disk')

    monkeypatch.setattr(store, 'append_frame', fail_write)
    with pytest.raises(OSError, match='full output disk'):
        listing[3]('always')
    assert len(factory.instances) == 1
    assert factory.instances[0].closed
