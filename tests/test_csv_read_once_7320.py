"""Completed CSV imports retain their data without later source filesystem I/O."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import multiprocessing
import os
from pathlib import Path
import zipfile

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV
from test_csv_single_pass_merge import runner, task, data_tables


def lexical(path):
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def forbid_late_source_io(monkeypatch, sources, state):
    keys = {lexical(path) for path in sources}
    for method in ("stat", "resolve", "exists", "is_file", "open"):
        original = getattr(Path, method)
        def guarded(path, *args, _method=method, _original=original, **kwargs):
            if state["finished"] and lexical(path) in keys:
                pytest.fail(f"Post-read source access: Path.{_method}({path})")
            return _original(path, *args, **kwargs)
        monkeypatch.setattr(Path, method, guarded)


@pytest.mark.parametrize("kind", ["local", "network", "zip", "network_zip"])
@pytest.mark.parametrize("change", ["modify", "delete"])
@pytest.mark.parametrize("preview", [False, True])
def test_completed_import_keeps_values_types_rows_and_overwrite_guard_without_late_io(
        runner, tmp_path, monkeypatch, kind, change, preview):
    from app import zip_archive_session
    folder = tmp_path / "incoming"
    folder.mkdir()
    rows = [("0001", "5,0", "München"), ("0002", "5.0", "三"), ("0003", "0005", "😀")]
    zipped = "zip" in kind
    sources = []
    if zipped:
        archive = folder / "source.zip"
        with zipfile.ZipFile(archive, "w") as output:
            for index, row in enumerate(rows):
                output.writestr(f"{index}.csv", "ID;Value;Text\n" + ";".join(row) + "\n")
        sources = [archive]
        runner.values["members"] = pd.DataFrame({ARCHIVPFAD: [str(archive)] * 3,
                                                  PFAD_IM_ARCHIV: [f"{index}.csv" for index in range(3)]})
    else:
        for index, row in enumerate(rows):
            path = folder / f"{index}.csv"
            path.write_text("ID;Value;Text\n" + ";".join(row) + "\n", encoding="utf-8")
            sources.append(path)
    monkeypatch.setattr(runner, "_is_network_path", lambda _path: kind.startswith("network"))
    runner.chunk_size = 5
    if preview:
        runner.preview_mode = True
        runner.preview_row_limit = 2
        runner.preview_file_limit = 25
    state = {"finished": False}
    forbid_late_source_io(monkeypatch, sources, state)
    original_scope = zip_archive_session.scoped_zip_session

    @contextmanager
    def source_snapshot_finished(*args, **kwargs):
        with original_scope(*args, **kwargs) as session:
            yield session
        # All handles, including the cached archive owner, are now closed.
        for path in sources:
            if change == "delete":
                path.unlink()
            else:
                path.write_bytes(b"changed after completed import")
        state["finished"] = True

    monkeypatch.setattr(zip_archive_session, "scoped_zip_session", source_snapshot_finished)
    progress = []
    runner.task_progress = lambda _step, current, total, label: progress.append((current, total, label))
    step = task(folder, discovered_columns=["ID", "Value", "Text"])
    if zipped:
        step["inputs"] = {"source": "members"}
    reference = runner._csv_merge(step)
    count = 2 if preview else 3
    frame = reference.head(10)
    assert state["finished"]
    assert drop_internal_provenance(frame).values.tolist() == [list(row) for row in rows[:count]]
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2] * count
    assert all(reference.logical_types[column] == "text" for column in ("ID", "Value", "Text"))
    assert all(not any(word in label for word in ("Quelldateien geprüft", "Prüfen der CSV-Quelldateien", "Quellschutz"))
               for _current, _total, label in progress)
    ending = [event for event in progress if event[2].startswith("Abschluss der CSV-Zusammenführung")]
    assert len(ending) == 1 and ending[0][:2] == (0, 0)
    with pytest.raises(PermissionError):
        runner._assert_output_is_not_source(sources[0])


def test_1985_nested_csv_files_are_read_once_then_finalized_without_any_source_access(
        runner, tmp_path, monkeypatch):
    folder = tmp_path / "incoming"
    folder.mkdir()
    sources = []
    for number in range(1985):
        parent = folder / f"{number // 2:04}"
        parent.mkdir(exist_ok=True)
        path = parent / f"{number:04}.csv"
        path.write_text(f"ID;Value\n{number:06};5,0\n", encoding="utf-8")
        sources.append(path)
    state = {"finished": False}
    forbid_late_source_io(monkeypatch, sources, state)
    opened = Counter()
    original_open = runner._open_csv_reference_binary
    original_stream = runner._stream_csv_reference_chunks
    completed = 0

    @contextmanager
    def observed_open(reference):
        opened[lexical(reference["path"])] += 1
        with original_open(reference) as value:
            yield value

    @contextmanager
    def observed_stream(*args, **kwargs):
        nonlocal completed
        with original_stream(*args, **kwargs) as value:
            yield value
        completed += 1
        if completed == len(sources):
            # This is before the last buffered write and SQLite finalization.
            state["finished"] = True

    writes = []
    store = runner._store()
    original_append = store.append_frame
    def observed_append(*args, **kwargs):
        writes.append(len(args[1]))
        return original_append(*args, **kwargs)
    monkeypatch.setattr(runner, "_open_csv_reference_binary", observed_open)
    monkeypatch.setattr(runner, "_stream_csv_reference_chunks", observed_stream)
    monkeypatch.setattr(store, "append_frame", observed_append)
    reference = runner._csv_merge(task(folder, recursive=True))
    frame = reference.head(2000)
    assert completed == 1985 and state["finished"]
    assert len(opened) == 1985 and set(opened.values()) == {1}
    assert frame["ID"].tolist() == [f"{number:06}" for number in range(1985)]
    assert frame["Value"].tolist() == ["5,0"] * 1985
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2] * 1985
    assert reference.logical_types["ID"] == reference.logical_types["Value"] == "text"
    # Metadata guards and 993 folders may legitimately trigger the production
    # age deadline. Verify row bounds without assuming a wall-clock batch count.
    assert writes[0] == 1 and sum(writes) == 1985 and max(writes) <= runner.chunk_size
    assert data_tables(store) == [reference.table_name]


def test_actual_default_network_reader_cancel_cleans_child_and_unpublished_rows(runner, tmp_path, monkeypatch):
    folder = tmp_path / "incoming"
    folder.mkdir()
    (folder / "source.csv").write_text("ID\n" + "".join(f"{number:06}\n" for number in range(1000)), encoding="utf-8")
    monkeypatch.setattr(runner, "_is_network_path", lambda _path: True)
    runner.chunk_size = 100
    stopped = [False]
    runner.cancel_check = lambda: stopped[0]
    children = set()
    store = runner._store()
    original = store.append_frame
    def cancel_after_first_write(*args, **kwargs):
        children.update(child.pid for child in multiprocessing.active_children() if child.is_alive())
        value = original(*args, **kwargs)
        stopped[0] = True
        return value
    monkeypatch.setattr(store, "append_frame", cancel_after_first_write)
    with pytest.raises(ScenarioCancelled):
        runner._csv_merge(task(folder))
    assert children and not children.intersection(child.pid for child in multiprocessing.active_children())
    assert data_tables(store) == []
