"""Bounded CSV writes preserve content, provenance and failure atomicity."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.tasks.csv_stream_buffer import CsvStreamBuffer
from test_csv_single_pass_merge import runner, task, data_tables


def test_buffer_first_result_is_immediate_then_rows_are_bounded_and_ordered():
    batches = []
    buffer = CsvStreamBuffer(lambda frame: batches.append(frame.copy()), max_rows=5,
                             check_cancelled=lambda: None)
    for start in range(0, 12, 2):
        buffer.append(pd.DataFrame({'Text': [f'{i:04d}' for i in range(start, start + 2)]}))
        if start == 0:
            assert [len(frame) for frame in batches] == [2]
    buffer.flush()
    assert [len(frame) for frame in batches] == [2, 4, 4, 2]
    assert pd.concat(batches)['Text'].tolist() == [f'{i:04d}' for i in range(12)]
    assert buffer.saved_rows == 12 and buffer.buffered_rows == 0
    assert buffer.peak_rows <= 5


@pytest.mark.parametrize('limit', ['bytes', 'frames'])
def test_buffer_caps_bytes_and_frame_count_before_concatenating(limit):
    frame = pd.DataFrame({'Text': ['Ä' * 200]})
    size = CsvStreamBuffer.frame_bytes(frame)
    batches = []
    limits = {'max_bytes': size * 2 + 1} if limit == 'bytes' else {'max_frames': 2}
    buffer = CsvStreamBuffer(lambda block: batches.append(len(block)), max_rows=5000,
                             check_cancelled=lambda: None, **limits)
    for _ in range(8):
        buffer.append(frame.copy())
    buffer.flush()
    assert sum(batches) == 8 and max(batches) <= 2
    assert buffer.peak_bytes <= buffer.max_bytes
    assert buffer.peak_frames <= buffer.max_frames


def test_oversized_frame_is_not_concatenated_or_retained(monkeypatch):
    small = pd.DataFrame({'Text': ['short']})
    oversized = pd.DataFrame({'Text': ['x' * 10000]})
    seen = []
    buffer = CsvStreamBuffer(lambda frame: seen.append(frame), max_rows=100,
                             max_bytes=1000, check_cancelled=lambda: None)
    buffer.append(small)
    buffer.append(small.copy())
    monkeypatch.setattr(pd, 'concat', lambda *a, **kw: pytest.fail('No concat for a single pending/oversized frame'))
    buffer.append(oversized)
    assert seen[-1] is oversized and [len(frame) for frame in seen] == [1, 1, 1]
    assert buffer.buffered_rows == buffer.buffered_bytes == 0
    assert buffer.peak_bytes <= 1000


def test_complete_parser_blocks_bypass_buffer_memory_measurement(monkeypatch):
    seen = []
    buffer = CsvStreamBuffer(lambda frame: seen.append(frame), max_rows=3,
                             check_cancelled=lambda: None)
    first = pd.DataFrame({'ID': ['0001']})
    whole = pd.DataFrame({'ID': ['0002', '0003', '0004']})
    monkeypatch.setattr(buffer, 'frame_bytes', lambda frame: pytest.fail('A direct parser block needs no budget scan'))
    buffer.append(first)
    buffer.append(whole)
    assert seen[0] is first and seen[1] is whole and buffer.saved_rows == 4


def test_time_budget_flushes_pending_rows_before_next_source():
    now = [0.0]
    batches = []
    buffer = CsvStreamBuffer(lambda frame: batches.append(len(frame)), max_rows=5000,
                             check_cancelled=lambda: None, max_seconds=5, clock=lambda: now[0])
    buffer.append(pd.DataFrame({'ID': ['0001']}))
    buffer.append(pd.DataFrame({'ID': ['0002']}))
    now[0] = 4.9
    buffer.flush_due()
    assert batches == [1] and buffer.buffered_rows == 1
    now[0] = 5.0
    buffer.flush_due()
    assert batches == [1, 1] and buffer.buffered_rows == 0


def test_failed_write_is_not_counted_as_saved_and_buffer_can_be_discarded():
    calls = 0

    def write(frame):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('disk write failed')

    buffer = CsvStreamBuffer(write, max_rows=5000, check_cancelled=lambda: None)
    buffer.append(pd.DataFrame({'ID': ['0001']}))
    buffer.append(pd.DataFrame({'ID': ['0002']}))
    with pytest.raises(OSError, match='disk write failed'):
        buffer.flush()
    assert buffer.saved_rows == 1 and buffer.write_count == 1
    buffer.clear()
    assert buffer.buffered_rows == buffer.buffered_bytes == 0 and not buffer._frames


def test_many_small_frames_use_few_blocks_and_keep_text_and_physical_rows(runner, tmp_path, monkeypatch):
    folder = tmp_path / 'files'
    folder.mkdir()
    for i in range(251):
        (folder / f'{i:04}.csv').write_text(f'ID;Value\n{i:06};5,0\n', encoding='utf-8')
    runner.chunk_size = 100
    calls = []
    store = runner._store()
    append = store.append_frame

    def observed(*args, **kwargs):
        calls.append(len(args[1]))
        return append(*args, **kwargs)

    monkeypatch.setattr(store, 'append_frame', observed)
    result = runner._csv_merge(task(folder))
    frame = result.head(300)
    assert frame['ID'].tolist() == [f'{i:06}' for i in range(251)]
    assert frame['Value'].tolist() == ['5,0'] * 251
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2] * 251
    assert result.logical_types['ID'] == result.logical_types['Value'] == 'text'
    assert result.logical_types[PROVENANCE_SOURCE_ROW] == 'integer'
    assert calls[0] == 1 and sum(calls) == 251
    assert max(calls) <= 100 and len(calls) < 10
    assert data_tables(store) == [result.table_name]


def test_batch_union_and_late_disk_columns_use_custom_missing_value(runner, tmp_path):
    folder = tmp_path / 'files'
    folder.mkdir()
    for name, text in {
        'a.csv': 'ID;Value\n0000;a\n', 'b.csv': 'ID;Value\n0001;b\n',
        'c.csv': 'ID;Extra\n0002;c\n', 'd.csv': 'ID;Value\n0003;d\n',
    }.items():
        (folder / name).write_text(text, encoding='utf-8')
    result = runner._csv_merge(task(folder, missing_value_mode='custom', missing_value_custom='FEHLT'))
    frame = drop_internal_provenance(result.head(10))
    assert frame[['ID', 'Value', 'Extra']].values.tolist() == [
        ['0000', 'a', 'FEHLT'], ['0001', 'b', 'FEHLT'],
        ['0002', 'FEHLT', 'c'], ['0003', 'd', 'FEHLT'],
    ]
    assert not frame.isna().any().any()
    assert all(result.logical_types[column] == 'text' for column in ['ID', 'Value', 'Extra'])


def test_selected_skip_policy_keeps_actual_shapes_when_chunks_are_batched(runner, tmp_path):
    folder = tmp_path / 'files'
    folder.mkdir()
    runner.chunk_size = 100
    (folder / 'a.csv').write_text('ID\n' + 'bad\n' * 100
                                  + ''.join(f'{i:04};v{i:04}\n' for i in range(50)), encoding='utf-8')
    result = runner._csv_merge(task(folder, selected_columns=['Spalte_2'], discovered_columns=['Spalte_2'],
                                    missing_column_action='skip_file', include_new_columns=False))
    frame = drop_internal_provenance(result.head(100))
    assert frame.columns.tolist() == ['Spalte_2']
    assert frame['Spalte_2'].tolist() == [f'v{i:04}' for i in range(50)]
    assert result.row_count == 50


@pytest.mark.parametrize('failure', ['cancel_buffered', 'flush_io'])
def test_buffered_failures_remove_every_partial_task_table(runner, tmp_path, monkeypatch, failure):
    folder = tmp_path / 'files'
    folder.mkdir()
    for i in range(3):
        (folder / f'{i}.csv').write_text(f'ID\n{i:04}\n', encoding='utf-8')
    if failure == 'cancel_buffered':
        original = runner._open_csv_reference_binary

        @contextmanager
        def cancelled(reference):
            if Path(reference['path']).name == '2.csv':
                raise ScenarioCancelled('cancel pending buffer')
            with original(reference) as value:
                yield value

        monkeypatch.setattr(runner, '_open_csv_reference_binary', cancelled)
        expected, message = ScenarioCancelled, 'cancel pending'
    else:
        store = runner._store()
        original = store.append_frame
        calls = 0

        def failed(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 1:
                raise OSError('flush storage failure')
            return original(*args, **kwargs)

        monkeypatch.setattr(store, 'append_frame', failed)
        expected, message = OSError, 'flush storage'
    with pytest.raises(expected, match=message):
        runner._csv_merge(task(folder))
    assert data_tables(runner._store()) == []


def test_progress_distinguishes_read_saved_and_still_buffered_rows(runner, tmp_path):
    folder = tmp_path / 'files'
    folder.mkdir()
    for i in range(4):
        (folder / f'{i}.csv').write_text(f'ID\n{i:04}\n', encoding='utf-8')
    labels = []
    runner.task_progress = lambda _step, _current, _total, label: labels.append(label)
    result = runner._csv_merge(task(folder))
    counts = [tuple(map(int, match.groups())) for label in labels
              if (match := re.search(r'Datensätze gelesen: (\d+); gespeichert: (\d+); im Schreibpuffer: (\d+)', label))]
    assert counts and all(saved + buffered == read for read, saved, buffered in counts)
    assert any(buffered > 0 for _, _, buffered in counts)
    assert any('Datensätze gespeichert: 1' in label for label in labels)
    assert result.row_count == 4


def test_network_wait_persists_previous_buffer_without_reopening_sources(runner, tmp_path, monkeypatch):
    from app.core import csv_network_reader

    folder = tmp_path / 'files'
    folder.mkdir()
    for i in range(3):
        (folder / f'{i}.csv').write_text(f'ID\n{i:04}\n', encoding='utf-8')
    sessions = []

    class Session:
        def __init__(self, *args, on_wait, **kwargs):
            self.on_wait = on_wait
            sessions.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def handles(self, reference):
            return False

        def verify_sources(self):
            pass

    original = runner._open_csv_reference_binary
    opens = []

    @contextmanager
    def observed(reference):
        name = Path(reference['path']).name
        opens.append(name)
        if name == '2.csv':
            store = runner._store()
            assert sum(store.count(table) for table in data_tables(store)) == 1
            sessions[0].on_wait('open', reference['path'], 5.0)
            assert sum(store.count(table) for table in data_tables(store)) == 2
        with original(reference) as value:
            yield value

    monkeypatch.setattr(csv_network_reader, 'CsvNetworkReaderSession', Session)
    monkeypatch.setattr(runner, '_open_csv_reference_binary', observed)
    result = runner._csv_merge(task(folder))
    assert opens == ['0.csv', '1.csv', '2.csv']
    assert result.head(10)['ID'].tolist() == ['0000', '0001', '0002']
