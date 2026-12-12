"""Owner reads use reusable processes with real deadlines and cancellation."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import file_owner
from app.file_owner import BoundedOwnerResolver, read_file_owner


def stalled_worker(connection):
    connection.send(("ready",))
    Path(connection.recv()).write_text('request started')
    time.sleep(30)


def silent_worker(connection):
    time.sleep(30)


def crashing_worker(connection):
    connection.send(("ready",))
    connection.recv()
    os._exit(7)


def slow_start_worker(connection):
    time.sleep(0.2)
    connection.send(("ready",))
    while connection.recv() is not None:
        connection.send(("DOMAIN\\Owner", 0.001))


def test_real_helper_reuses_process_and_releases_it(tmp_path):
    source = tmp_path/'datei.txt'
    source.write_text('content')
    resolver = BoundedOwnerResolver()
    assert resolver._process is None
    with resolver:
        first = resolver.lookup(source)
        process = resolver._process
        pid = process.pid
        second = resolver.lookup(source)
        assert first.value == second.value == read_file_owner(source)
        assert first.status == ('ok' if first.value else 'unavailable')
        assert resolver._process.pid == pid
        assert first.elapsed >= 0 and second.elapsed >= 0
        assert resolver.lookup(tmp_path/'missing').status == 'unavailable'
    assert resolver._process is None and resolver._connection is None
    assert process._closed
    resolver.close()
    assert resolver.lookup(source).status == 'error'


def test_pipe_close_error_is_logged_and_real_worker_is_released(monkeypatch, tmp_path):
    from app.core import diagnostics

    monkeypatch.setattr(diagnostics, 'application_log_directory', lambda: tmp_path/'logs')
    source = tmp_path/'owner.txt'
    source.write_text('owner fixture')
    resolver = BoundedOwnerResolver()
    try:
        resolver.lookup(source)
        process = resolver._process
        connection = resolver._connection
        assert process is not None and process.is_alive()

        class FailingClose:
            def close(self):
                connection.close()
                raise OSError('simulated owner pipe close failure')

        resolver._connection = FailingClose()
        resolver.close()
        assert resolver._process is None and resolver._connection is None
        assert process._closed
        content = diagnostics.diagnostic_log_path().read_text(encoding='utf-8')
        assert 'Besitzerermittlung' in content
        assert 'OSError: simulated owner pipe close failure' in content
        resolver.close()
        assert diagnostics.diagnostic_log_path().read_text(encoding='utf-8') == content
    finally:
        resolver.close()


def test_native_lookup_deadline_terminates_worker_and_next_call_restarts(monkeypatch, tmp_path):
    with monkeypatch.context() as patch:
        patch.setattr(file_owner, '_owner_worker', stalled_worker)
        with BoundedOwnerResolver(timeout_seconds=0.15) as resolver:
            resolver._start_worker()
            process = resolver._process
            result = resolver.lookup(tmp_path/'test')
            assert result.status == 'timeout'
            assert 0.1 <= result.elapsed < 1.0
            assert resolver._process is None
            assert process._closed
            patch.setattr(file_owner, '_owner_worker', file_owner_worker)
            source = tmp_path/'recovery.txt'
            source.write_text('available')
            assert resolver.lookup(source).value == read_file_owner(source)


# Capture the real module target before individual tests replace it.
file_owner_worker = file_owner._owner_worker


def test_startup_deadline_terminates_unresponsive_child(monkeypatch, tmp_path):
    monkeypatch.setattr(file_owner, '_owner_worker', silent_worker)
    with BoundedOwnerResolver(startup_timeout_seconds=0.1) as resolver:
        result = resolver.lookup(tmp_path/'test')
        assert result.status == 'timeout'
        assert result.elapsed == 0
        assert resolver._process is None


def test_startup_time_is_separate_from_native_query_budget(monkeypatch, tmp_path):
    monkeypatch.setattr(file_owner, '_owner_worker', slow_start_worker)
    with BoundedOwnerResolver(timeout_seconds=0.1, startup_timeout_seconds=5) as resolver:
        result = resolver.lookup(tmp_path/'test')
        assert result.status == 'ok'
        assert result.value == 'DOMAIN\\Owner'
        assert result.elapsed == pytest.approx(0.001)


def test_worker_crash_is_an_empty_error_and_can_be_retried(monkeypatch, tmp_path):
    monkeypatch.setattr(file_owner, '_owner_worker', crashing_worker)
    with BoundedOwnerResolver() as resolver:
        assert resolver.lookup(tmp_path/'test').status == 'error'
        assert resolver._process is None
        monkeypatch.setattr(file_owner, '_owner_worker', file_owner_worker)
        source = tmp_path/'available.txt'
        source.write_text('available')
        assert resolver.lookup(source).value == read_file_owner(source)


def test_cancellation_during_stalled_request_propagates_and_reaps_child(monkeypatch, tmp_path):
    monkeypatch.setattr(file_owner, '_owner_worker', stalled_worker)
    cancelled = threading.Event()

    class Cancelled(RuntimeError):
        pass

    def check():
        if cancelled.is_set():
            raise Cancelled('stop')

    with BoundedOwnerResolver(timeout_seconds=10, check_cancelled=check) as resolver:
        with ThreadPoolExecutor(max_workers=1) as executor:
            source = tmp_path/'test'
            future = executor.submit(resolver.lookup, source)
            deadline = time.monotonic() + 5
            while not source.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert source.exists()
            assert resolver._process is not None
            process = resolver._process
            cancelled.set()
            with pytest.raises(Cancelled, match='stop'):
                future.result(timeout=2)
            assert resolver._process is None
            assert process._closed


def test_cancellation_while_waiting_for_shared_reader_lock(tmp_path):
    cancelled = threading.Event()

    def check():
        if cancelled.is_set():
            raise RuntimeError('cancelled while queued')

    with BoundedOwnerResolver(check_cancelled=check) as resolver:
        resolver._lock.acquire()
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(resolver.lookup, tmp_path/'test')
                cancelled.set()
                with pytest.raises(RuntimeError, match='cancelled while queued'):
                    future.result(timeout=1)
                assert resolver._process is None
        finally:
            resolver._lock.release()


def test_parallel_callers_receive_their_own_values_and_close_cleanly(tmp_path):
    sources = []
    for index in range(12):
        source = tmp_path/f'{index}.txt'
        source.write_text('content')
        sources.append(source)
    with BoundedOwnerResolver() as resolver:
        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(resolver.lookup, sources))
        assert [result.value for result in results] == [read_file_owner(path) for path in sources]
        process = resolver._process
    assert process._closed


def _mock_windows_api(monkeypatch, *, unmapped=False, failed=False):
    from ctypes import wintypes

    calls = {'names': 0, 'freed': [], 'last_error': 0}
    strings = {'S-1-5-21-10': ctypes.create_unicode_buffer('S-1-5-21-10'),
               'S-1-5-21-20': ctypes.create_unicode_buffer('S-1-5-21-20')}

    def security(path, _object, _info, owner, _group, _dacl, _sacl, descriptor):
        sid = 20 if str(path).endswith('other.txt') else 10
        ctypes.cast(owner, ctypes.POINTER(ctypes.c_void_p))[0] = sid
        ctypes.cast(descriptor, ctypes.POINTER(ctypes.c_void_p))[0] = 500 + sid
        return 5 if failed else 0

    def sid_string(sid, text):
        buffer = strings[f'S-1-5-21-{sid.value}']
        ctypes.cast(text, ctypes.POINTER(ctypes.c_wchar_p))[0] = ctypes.cast(buffer, ctypes.c_wchar_p)
        return True

    def lookup(_system, sid, name, name_size, domain, domain_size, _kind):
        calls['names'] += 1
        if unmapped:
            calls['last_error'] = 1332
            return False
        if name is None:
            ctypes.cast(name_size, ctypes.POINTER(wintypes.DWORD))[0] = 20
            ctypes.cast(domain_size, ctypes.POINTER(wintypes.DWORD))[0] = 20
            calls['last_error'] = 122
            return False
        name.value = 'Alice' if sid.value == 10 else 'Bob'
        domain.value = 'DOMAIN'
        return True

    def free(value):
        calls['freed'].append(value.value)

    monkeypatch.setattr(file_owner, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(file_owner, '_windows_owner_api', lambda: (security, lookup, sid_string, free, wintypes))
    monkeypatch.setattr(ctypes, 'set_last_error', lambda code: calls.__setitem__('last_error', code), raising=False)
    monkeypatch.setattr(ctypes, 'get_last_error', lambda: calls['last_error'], raising=False)
    return calls


def test_sid_name_cache_avoids_domain_queries_but_preserves_different_file_owners(monkeypatch, tmp_path):
    calls = _mock_windows_api(monkeypatch)
    cache = {}
    assert read_file_owner(tmp_path/'one.txt', cache) == 'DOMAIN\\Alice'
    assert read_file_owner(tmp_path/'two.txt', cache) == 'DOMAIN\\Alice'
    assert calls['names'] == 2
    assert read_file_owner(tmp_path/'other.txt', cache) == 'DOMAIN\\Bob'
    assert calls['names'] == 4
    assert calls['freed'].count(510) == 2
    assert calls['freed'].count(520) == 1


def test_unmapped_sid_is_cached_and_security_descriptors_are_freed(monkeypatch, tmp_path):
    calls = _mock_windows_api(monkeypatch, unmapped=True)
    cache = {}
    assert read_file_owner(tmp_path/'one.txt', cache) == ''
    assert read_file_owner(tmp_path/'two.txt', cache) == ''
    assert calls['names'] == 1
    assert calls['freed'].count(510) == 2


def test_failed_security_call_still_frees_allocated_descriptor(monkeypatch, tmp_path):
    calls = _mock_windows_api(monkeypatch, failed=True)
    assert read_file_owner(tmp_path/'one.txt', {}) == ''
    assert calls['names'] == 0
    assert calls['freed'] == [510]
