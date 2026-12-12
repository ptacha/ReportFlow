"""CSV structure candidates stream before further tree/checkpoint enumeration."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from types import MethodType, SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pandas as pd
import pytest
from PySide6.QtWidgets import QApplication, QCheckBox

from app.checkpoint_sources import checkpoint_file_references, iter_checkpoint_file_references
from app.core.source_preview import SourcePreviewPending
from app.csv_structure_candidates import iter_csv_structure_paths
from app.disk_table import RunTableStore
from app.source_exclusions import SourceExclusionMatcher
from app.system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import SettingsPage


def matcher(rules=()):
    return SourceExclusionMatcher({'excluded_paths': list(rules)}, lambda value: Path(value))


def candidates(folder, **kwargs):
    settings = dict(recursive=True, include_hidden=True, is_hidden_or_dot_path=lambda path: path.name.startswith('.'),
                    exclusions=matcher(), limit=25)
    settings.update(kwargs)
    return iter_csv_structure_paths(folder, **settings)


class ClosingEntries:
    def __init__(self, entries):
        self.entries = iter(entries)
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.entries)

    def close(self):
        self.closed = True
        close = getattr(self.entries, 'close', None)
        if close:
            close()


def file_entry(path):
    return SimpleNamespace(name=path.name, path=str(path), is_dir=lambda: False,
                           is_file=lambda: True, is_symlink=lambda: False)


def test_first_file_is_yielded_before_next_directory_entry_and_close_releases_handle(tmp_path, monkeypatch):
    events = []
    def entries():
        events.append('first')
        yield file_entry(tmp_path / 'first.csv')
        pytest.fail('Must read the first CSV before requesting another directory entry')
    handle = ClosingEntries(entries())
    monkeypatch.setattr('app.csv_structure_candidates.os.scandir', lambda path: handle)
    stream = candidates(tmp_path)
    assert events == []
    assert next(stream) == tmp_path / 'first.csv'
    assert events == ['first']
    stream.close()
    assert handle.closed


def test_limit25_never_requests_candidate26(tmp_path, monkeypatch):
    seen = []
    def entries():
        for index in range(25):
            seen.append(index)
            yield file_entry(tmp_path / f'{index}.csv')
        pytest.fail('Candidate26 was requested after the hard cap')
    handle = ClosingEntries(entries())
    monkeypatch.setattr('app.csv_structure_candidates.os.scandir', lambda path: handle)
    assert len(list(candidates(tmp_path))) == 25
    assert seen == list(range(25)) and handle.closed


def test_thousand_real_subfolders_remain_unenumerated_when_first_file_fills_budget(tmp_path, monkeypatch):
    first = tmp_path / 'first.csv'
    first.write_text('A\n1\n', encoding='utf-8')
    for index in range(1000):
        (tmp_path / f'dir{index:04d}').mkdir()
    original_scandir = os.scandir
    visited = []
    requested_tail = []
    def entries():
        # The encounter order is controlled; filesystem order is not a contract.
        yield file_entry(first)
        requested_tail.append(True)
        with original_scandir(tmp_path) as real:
            for entry in real:
                if entry.name != first.name:
                    yield entry
    handle = ClosingEntries(entries())
    def scan(path):
        visited.append(Path(path))
        assert Path(path) == tmp_path, 'A child directory was opened after the first accepted CSV'
        return handle
    monkeypatch.setattr('app.csv_structure_candidates.os.scandir', scan)
    assert list(candidates(tmp_path, limit=1)) == [first]
    assert visited == [tmp_path] and requested_tail == [] and handle.closed


def test_nested_early_stop_closes_child_and_parent_before_thousand_subfolders(tmp_path, monkeypatch):
    branch = tmp_path / 'branch'
    branch.mkdir()
    first = branch / 'first.csv'
    first.write_text('A\n1\n', encoding='utf-8')
    for index in range(1000):
        (branch / f'unvisited{index:04d}').mkdir()
    def root_entries():
        yield SimpleNamespace(name='branch', path=str(branch), is_dir=lambda: True, is_symlink=lambda: False)
        pytest.fail('Parent directory continued after the consumer exhausted its row budget')
    def child_entries():
        yield file_entry(first)
        pytest.fail('The1000 remaining subfolders were enumerated after the first CSV')
    order = []
    class TrackedEntries(ClosingEntries):
        def __init__(self, name, entries):
            super().__init__(entries)
            self.name = name
        def close(self):
            order.append(self.name)
            super().close()
    handles = {tmp_path: TrackedEntries('root', root_entries()), branch: TrackedEntries('branch', child_entries())}
    monkeypatch.setattr('app.csv_structure_candidates.os.scandir', lambda path: handles[Path(path)])
    stream = candidates(tmp_path)
    assert next(stream) == first
    stream.close()
    assert order == ['branch', 'root']
    assert all(handle.closed for handle in handles.values())


@pytest.mark.parametrize('recursive,include_hidden,expected', [
    (False, False, {'keep_ok.csv'}),
    (True, False, {'keep_ok.csv', 'nested/child_ok.csv'}),
    (True, True, {'keep_ok.csv', '.hidden_ok.csv', 'nested/child_ok.csv', '.hidden_dir/also_ok.csv'}),
])
def test_recursive_hidden_masks_and_exclusions_preserved(tmp_path, recursive, include_hidden, expected):
    names = ['keep_ok.csv', 'drop_ok.csv', 'different.csv', '.hidden_ok.csv', 'wrong_ok.txt',
             'nested/child_ok.csv', 'excluded/never_ok.csv', '.hidden_dir/also_ok.csv']
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('A\n', encoding='utf-8')
    exclusions = matcher([{'type': 'file', 'path': str(tmp_path / 'drop_ok.csv')},
                          {'type': 'folder', 'path': str(tmp_path / 'excluded')}])
    actual = candidates(tmp_path, recursive=recursive, include_hidden=include_hidden,
                        exclusions=exclusions, mask='*_ok.csv')
    assert {path.relative_to(tmp_path).as_posix() for path in actual} == expected


@pytest.mark.parametrize('limit,exclude_root', [(0, False), (25, True)])
def test_zero_limit_or_excluded_root_never_opens_directory(tmp_path, monkeypatch, limit, exclude_root):
    def no_scan(path):
        pytest.fail('The directory must not be opened')
    monkeypatch.setattr('app.csv_structure_candidates.os.scandir', no_scan)
    exclusions = matcher([{'type': 'folder', 'path': str(tmp_path)}] if exclude_root else [])
    assert list(candidates(tmp_path, limit=limit, exclusions=exclusions)) == []


def checkpoint_page(refs, exclusions=None):
    page = SimpleNamespace(_selected_source_output_option=lambda: {'value': 'files'},
        _csv_structure_exclusions=lambda: exclusions or matcher(),
        _iter_checkpoint_input_file_references=lambda *_args, **_kwargs: refs)
    page._iter_candidate_csv_structure_references = MethodType(SettingsPage._iter_candidate_csv_structure_references, page)
    return page


@pytest.mark.parametrize('complete,limit,expected', [(False, None, 25), (True, None, 25),
                                                   (True, 1000, 25), (False, 3, 3), (True, 0, 0)])
def test_GUI_candidate_list_wrapper_is_bounded_even_for_legacy_complete(complete, limit, expected):
    seen = []
    closed = []
    def refs():
        try:
            for index in range(expected):
                seen.append(index)
                yield {'kind': 'file', 'path': f'{index}.csv'}
            pytest.fail('Candidate source was advanced beyond the requested cap')
        finally:
            closed.append(True)
    page = checkpoint_page(refs())
    actual = SettingsPage._candidate_csv_structure_references(page, complete=complete, limit=limit)
    assert isinstance(actual, list) and len(actual) == expected
    assert len(seen) == expected
    assert bool(closed) == bool(expected)  # A zero-limit generator is never opened.


def test_checkpoint_exclusions_do_not_consume_the_accepted_file_budget(tmp_path):
    seen = []
    closed = []
    def refs():
        try:
            for index in range(40):
                seen.append('excluded')
                yield {'kind': 'file', 'path': str(tmp_path / 'excluded' / f'{index}.csv')}
            for index in range(25):
                seen.append('accepted')
                yield {'kind': 'file', 'path': str(tmp_path / f'{index}.csv')}
            pytest.fail('Checkpoint iteration went beyond25 accepted references')
        finally:
            closed.append(True)
    page = checkpoint_page(refs(), matcher([{'type': 'folder', 'path': str(tmp_path / 'excluded')}]))
    assert len(list(page._iter_candidate_csv_structure_references())) == 25
    assert seen == ['excluded'] * 40 + ['accepted'] * 25 and closed == [True]


def test_pending_checkpoint_request_is_deferred_until_first_pull():
    calls = []
    page = checkpoint_page(iter(()))
    def pending(*args, **kwargs):
        calls.append(True)
        raise SourcePreviewPending('pending')
    page._iter_checkpoint_input_file_references = pending
    stream = page._iter_candidate_csv_structure_references()
    assert calls == []
    with pytest.raises(SourcePreviewPending):
        next(stream)
    assert calls == [True]


def make_checkpoint(tmp_path, frame):
    database = tmp_path / 'checkpoint.sqlite'
    store = RunTableStore(database)
    try:
        ref = store.from_frame(frame, 'files')
        return database, ref.table_name
    finally:
        store.close()


def test_checkpoint_iterator_pulls_only25_single_row_batches_and_closes(tmp_path, monkeypatch):
    database, table = make_checkpoint(tmp_path, pd.DataFrame({VOLLSTAENDIGER_PFAD: [f'{index}.csv' for index in range(1000)]}))
    original = RunTableStore.iter_chunks
    original_close = RunTableStore.close
    batches, chunks, closed = [], [], []
    def tracked(self, ref, **kwargs):
        batches.append(kwargs.get('chunk_size'))
        for chunk in original(self, ref, **kwargs):
            chunks.append(len(chunk))
            yield chunk
    def close(self):
        closed.append(True)
        return original_close(self)
    monkeypatch.setattr(RunTableStore, 'iter_chunks', tracked)
    monkeypatch.setattr(RunTableStore, 'close', close)
    stream = iter_checkpoint_file_references(database, table, {'.csv'}, limit=25)
    assert batches == []
    actual = list(stream)
    assert len(actual) == 25 and batches == [1] and chunks == [1] * 25 and closed == [True]


def test_checkpoint_early_close_releases_live_SQL_reader(tmp_path, monkeypatch):
    database, table = make_checkpoint(tmp_path, pd.DataFrame({VOLLSTAENDIGER_PFAD: ['first.csv', 'second.csv']}))
    original = RunTableStore.iter_chunks
    events = []
    def tracked(self, ref, **kwargs):
        try:
            for chunk in original(self, ref, **kwargs):
                events.append('fetch')
                yield chunk
        finally:
            events.append('closed')
    monkeypatch.setattr(RunTableStore, 'iter_chunks', tracked)
    stream = iter_checkpoint_file_references(database, table, {'.csv'})
    assert next(stream) == {'kind': 'file', 'path': 'first.csv'}
    stream.close()
    assert events == ['fetch', 'closed']


def test_checkpoint_mixed_zip_dedup_order_and_legacy_list_semantics(tmp_path):
    frame = pd.DataFrame({VOLLSTAENDIGER_PFAD: ['', '', 'one.csv', 'one.csv', 'skip.txt', 'two.csv'],
        ARCHIVPFAD: ['archive.zip', 'archive.zip', '', '', '', ''],
        PFAD_IM_ARCHIV: ['a.csv', 'a.csv', '', '', '', '']})
    database, table = make_checkpoint(tmp_path, frame)
    expected = [{'kind': 'zip', 'archive_path': 'archive.zip', 'member_path': 'a.csv'},
                {'kind': 'file', 'path': 'one.csv'}, {'kind': 'file', 'path': 'two.csv'}]
    assert list(iter_checkpoint_file_references(database, table, {'.csv'}, allow_zip=True, limit=2)) == expected[:2]
    assert checkpoint_file_references(database, table, {'.csv'}, allow_zip=True) == expected
    assert checkpoint_file_references(database, table, {'.csv'}, allow_zip=True, limit=0) == expected[:1]
    assert list(iter_checkpoint_file_references(tmp_path / 'absent.sqlite', 'absent', {'.csv'}, limit=0)) == []


def test_actual_SettingsPage_hidden_false_uses_correct_static_callback(tmp_path):
    application = QApplication.instance() or QApplication(['candidate-hidden-offscreen-test'])
    for name in ['visible.csv', '.hidden.csv']:
        (tmp_path / name).write_text('A\n1\n', encoding='utf-8')
    settings = copy.deepcopy(STEP_TEMPLATES['csv_merge'])
    page = SettingsPage('csv_merge', settings)
    try:
        page.widgets['source_directory'].edit.setText(str(tmp_path))
        hidden = QCheckBox(page)
        hidden.setChecked(False)
        page.widgets['include_hidden_files'] = hidden
        actual = page._candidate_csv_structure_references()
        assert actual == [{'kind': 'file', 'path': str(tmp_path / 'visible.csv')}]
        assert page._path_is_hidden_or_dot(tmp_path / '.hidden.csv') is True
    finally:
        page.close()
