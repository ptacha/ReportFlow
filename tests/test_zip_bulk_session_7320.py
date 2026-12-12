"""Bulk ZIP consumers reuse bounded handles and preserve physical identities."""
from __future__ import annotations

from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
import copy
from pathlib import Path
import warnings
import zipfile

import pytest

from app.core.csv_network_reader import csv_network_worker
from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import PFAD_IM_ARCHIV, ZIP_CONTENT_SCHEMA
from app.task_catalog import STEP_TEMPLATES
from app.zip_archive_session import ZipArchiveSession, open_zip_archive, scoped_zip_session
from app.zip_member_identity import select_zip_member, zip_member_references


def write_zip(path, count=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for i in range(count):
            archive.writestr(f"docs/{i:05}.csv", f"ID;Value\n{i:06};5,0\n")
    return path


def observe_zip(monkeypatch):
    original = zipfile.ZipFile
    opens, indexes, handles = Counter(), Counter(), []

    class ObservedZip(original):
        def __init__(self, file, mode="r", *args, **kwargs):
            super().__init__(file, mode, *args, **kwargs)
            if mode == "r":
                opens[Path(file).name] += 1
                handles.append(self)

        def infolist(self):
            indexes[Path(self.filename).name] += 1
            return super().infolist()

    monkeypatch.setattr(zipfile, "ZipFile", ObservedZip)
    return opens, indexes, handles


def test_ten_thousand_members_open_archive_and_build_index_once(tmp_path, monkeypatch):
    path = write_zip(tmp_path / "bulk.zip", 10000)
    opens, indexes, handles = observe_zip(monkeypatch)
    with scoped_zip_session():
        for i in range(10000):
            with open_zip_archive(path) as archive:
                info = select_zip_member(archive, f"docs/{i:05}.csv")
                assert archive.read(info) == f"ID;Value\n{i:06};5,0\n".encode()
    assert opens == {"bulk.zip": 1}
    assert indexes == {"bulk.zip": 1}
    assert all(handle.fp is None for handle in handles)


def test_duplicate_and_selector_literal_members_keep_distinct_indexed_payloads(tmp_path, monkeypatch):
    path = tmp_path / "duplicate.zip"
    literal = "__ReportFlow_ZIP_Entry_0_00000000_0__/literal.xml"
    with warnings.catch_warnings(), zipfile.ZipFile(path, "w") as archive:
        warnings.simplefilter("ignore", UserWarning)
        archive.writestr("same.xml", "FIRST")
        archive.writestr("same.xml", "SECOND")
        archive.writestr(literal, "LITERAL")
    opens, indexes, _ = observe_zip(monkeypatch)
    with scoped_zip_session():
        with open_zip_archive(path) as archive:
            refs = zip_member_references(archive)
        actual = []
        for _info, reference in refs:
            with open_zip_archive(path) as archive:
                actual.append(archive.read(select_zip_member(archive, reference)))
        with open_zip_archive(path) as archive:
            with pytest.raises(ValueError, match="gleichnamige"):
                select_zip_member(archive, "same.xml")
            with pytest.raises(FileNotFoundError, match="geändert"):
                select_zip_member(archive, literal)
    assert actual == [b"FIRST", b"SECOND", b"LITERAL"]
    assert opens == {"duplicate.zip": 1} and indexes == {"duplicate.zip": 1}


def test_lru_bounds_handles_and_does_not_evict_active_borrow(tmp_path, monkeypatch):
    paths = [write_zip(tmp_path / f"{i}.zip") for i in range(12)]
    _opens, _indexes, handles = observe_zip(monkeypatch)
    with ZipArchiveSession(max_open=2) as session:
        with session.open(paths[0]) as first:
            for path in paths[1:]:
                with session.open(path) as second:
                    assert first.fp is not None and second.fp is not None
                    assert sum(handle.fp is not None for handle in handles) <= 2
            with session.open(paths[0]) as same:
                assert same is first
        with session.open(paths[1]):
            pass
    assert all(handle.fp is None for handle in handles)


def test_session_fails_if_all_bounded_handles_are_actively_borrowed(tmp_path):
    first, second = [write_zip(tmp_path / f"{i}.zip") for i in range(2)]
    with ZipArchiveSession(max_open=1) as session, session.open(first) as archive:
        with pytest.raises(RuntimeError, match="gleichzeitig"):
            with session.open(second):
                pytest.fail("An active archive cannot be evicted")
        assert archive.fp is not None
    assert archive.fp is None


def test_changed_archive_fails_even_after_lru_eviction(tmp_path):
    path = write_zip(tmp_path / "changed.zip")
    other = write_zip(tmp_path / "other.zip")
    with ZipArchiveSession(max_open=1) as session:
        with session.open(path):
            pass
        with session.open(other):
            pass
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr("new.csv", "NEW")
        with pytest.raises(RuntimeError, match="geändert"):
            with session.open(path):
                pytest.fail("Do not combine archive generations")


def test_fresh_supervised_fingerprint_avoids_duplicate_stat(tmp_path, monkeypatch):
    path = write_zip(tmp_path / "fresh.zip")
    info = path.stat()
    fingerprint = (info.st_size, info.st_mtime_ns)
    monkeypatch.setattr(Path, "stat", lambda *_a, **_k: pytest.fail("The supervised reader already stat'ed the source"))
    with ZipArchiveSession() as session:
        for _ in range(2):
            with session.open(path, fingerprint=fingerprint) as archive:
                assert archive.read(select_zip_member(archive, "docs/00000.csv")) == b"ID;Value\n000000;5,0\n"
        with pytest.raises(RuntimeError, match="geändert"):
            with session.open(path, fingerprint=(fingerprint[0] + 1, fingerprint[1])):
                pytest.fail("An inconsistent fresh fingerprint must fail")


def test_close_releases_other_archives_even_if_one_close_reports_failure(tmp_path, monkeypatch):
    paths = [write_zip(tmp_path / f"close{i}.zip") for i in range(2)]
    session = ZipArchiveSession()
    handles = []
    for path in paths:
        with session.open(path) as archive:
            handles.append(archive)
    original = handles[0].close

    def fail_close():
        original()
        raise OSError("simulated close error")

    monkeypatch.setattr(handles[0], "close", fail_close)
    with pytest.raises(OSError, match="close error"):
        session.close()
    assert all(handle.fp is None for handle in handles)
    monkeypatch.setattr(handles[0], "close", original)


def test_member_index_invalidates_when_writable_archive_gains_duplicate(tmp_path):
    path = tmp_path / "append.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("same.xml", "FIRST")
        assert select_zip_member(archive, "same.xml").filename == "same.xml"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr("same.xml", "SECOND")
        with pytest.raises(ValueError, match="gleichnamige"):
            select_zip_member(archive, "same.xml")
        assert len(set(ref for _info, ref in zip_member_references(archive))) == 2


def test_nested_scope_and_exception_close_exact_owner(tmp_path):
    path = write_zip(tmp_path / "nested.zip")
    with pytest.raises(ScenarioCancelled), scoped_zip_session() as outer:
        with open_zip_archive(path) as archive:
            with scoped_zip_session() as nested:
                assert outer is nested
            assert archive.fp is not None
        raise ScenarioCancelled("cancel")
    assert archive.fp is None
    with open_zip_archive(path) as standalone:
        assert standalone is not archive
    assert standalone.fp is None


def test_thread_scopes_have_independent_handles(tmp_path):
    path = write_zip(tmp_path / "thread.zip")
    handles = []

    def read():
        with scoped_zip_session(), open_zip_archive(path) as archive:
            handles.append(archive)
            return archive.read(select_zip_member(archive, "docs/00000.csv"))

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(lambda _i: read(), range(2))) == [b"ID;Value\n000000;5,0\n"] * 2
    assert len({id(handle) for handle in handles}) == 2
    assert all(handle.fp is None for handle in handles)


def test_csv_network_worker_reuses_one_zip_for_1985_sequential_members(tmp_path, monkeypatch):
    path = write_zip(tmp_path / "network.zip", 1985)
    opens, indexes, handles = observe_zip(monkeypatch)

    class Connection:
        closed = False

        def __init__(self):
            self.commands = deque()
            self.responses = []
            for i in range(1985):
                self.commands.extend([
                    ("open", {"kind": "zip", "archive_path": str(path), "member_path": f"docs/{i:05}.csv"}),
                    ("read", 100), ("close", None),
                ])

        def recv(self):
            if not self.commands:
                raise EOFError
            return self.commands.popleft()

        def send(self, response):
            self.responses.append(response)

        def close(self):
            self.closed = True

    connection = Connection()
    csv_network_worker(connection, {})
    actual = [payload for kind, payload in connection.responses if kind == "ok" and isinstance(payload, bytes)]
    assert actual == [f"ID;Value\n{i:06};5,0\n".encode() for i in range(1985)]
    assert not any(kind == "io_error" for kind, _payload in connection.responses)
    assert opens == {"network.zip": 1} and indexes == {"network.zip": 1}
    assert connection.closed and all(handle.fp is None for handle in handles)


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario("ZIP bulk"), run_id="zip_bulk")
    value.parallel_workers = 1
    try:
        yield value
    finally:
        value.close()


@pytest.mark.parametrize("preview,expected", [(False, 10000), (True, 100)])
def test_zip_listing_ten_thousand_entries_and_preview_stops_row_building(runner, tmp_path, monkeypatch, preview, expected):
    from app.tasks import file_runtime
    folder = tmp_path / "incoming"
    path = write_zip(folder / "listing.zip", 10000)
    yielded = []
    original = file_runtime.iter_zip_member_references

    def observed(archive):
        for pair in original(archive):
            yielded.append(pair[1])
            yield pair

    monkeypatch.setattr(file_runtime, "iter_zip_member_references", observed)
    runner.preview_mode = preview
    runner.preview_row_limit = 100
    result = runner._zip_content({"output": "members", "inputs": {}, "settings": {"source_directory": str(folder), "recursive": False}})
    result = result.value if hasattr(result, "value") else result
    assert result.row_count == expected
    assert list(result.columns) == list(ZIP_CONTENT_SCHEMA)
    assert result.head(expected)[PFAD_IM_ARCHIV].tolist() == [f"docs/{i:05}.csv" for i in range(expected)]
    assert len(yielded) == expected
    assert path.is_file()


def test_zip_listing_cancel_drops_partial_output_table(runner, tmp_path, monkeypatch):
    folder = tmp_path / "incoming"
    write_zip(folder / "cancel.zip", 1000)
    runner.chunk_size = 5
    original = runner._store().append_frame

    def append(*args, **kwargs):
        original(*args, **kwargs)
        raise ScenarioCancelled("after a staged write")

    monkeypatch.setattr(runner._store(), "append_frame", append)
    with pytest.raises(ScenarioCancelled):
        runner._zip_content({"output": "members", "inputs": {}, "settings": {"source_directory": str(folder), "recursive": False}})
    with runner._store().connect() as connection:
        assert not [name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'") if not name.startswith("__reportflow_")]


def test_local_csv_merge_1985_zip_members_reuses_archive_and_keeps_text(runner, tmp_path, monkeypatch):
    folder = tmp_path / "incoming"
    write_zip(folder / "csv.zip", 1985)
    listing = runner._zip_content({"output": "members", "inputs": {}, "settings": {"source_directory": str(folder), "recursive": False}})
    runner.values["members"] = listing.value if hasattr(listing, "value") else listing
    opens, indexes, handles = observe_zip(monkeypatch)
    settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
    settings.update(csv_format_mode="manual", encoding="utf-8", delimiter=";", header_mode="each_file")
    result = runner._csv_merge({"type": "csv_merge", "output": "data", "inputs": {"source": "members"}, "settings": settings})
    result = result.value if hasattr(result, "value") else result
    assert result.row_count == 1985
    frame = result.head(2000)
    assert frame["ID"].tolist() == [f"{i:06}" for i in range(1985)]
    assert frame["Value"].tolist() == ["5,0"] * 1985
    assert result.logical_types["ID"] == result.logical_types["Value"] == "text"
    assert opens == {"csv.zip": 1} and indexes == {"csv.zip": 1}
    assert all(handle.fp is None for handle in handles)
