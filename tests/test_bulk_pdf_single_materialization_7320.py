"""Bulk PDF I/O contracts: one extraction, bounded sessions and stable rows."""
from __future__ import annotations

from collections import Counter
from io import BytesIO
import json
import multiprocessing
from pathlib import Path
import tempfile
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.pdf_worker_scope import pdf_worker_zip_scope
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, LESESTATUS, PDF_TITEL, SEITENANZAHL, VOLLSTAENDIGER_PFAD, service_column_name
from app.tasks import pdf_runtime
from app.zip_archive_session import scoped_zip_session
from app.zip_member_identity import zip_member_references
from app.zip_pdf_source import PdfSource, materialized_pdf_source, pdf_source, virtual_zip_path


def _pdf(pages=1, title="Äкт 0005.0"):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    writer.add_metadata({"/Title": title})
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def _archive(tmp_path, count):
    archive = tmp_path / "Übergröße Данные.zip"
    variants = [_pdf(pages) for pages in (1, 2, 3)]
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        for number in range(count):
            handle.writestr(f"Unterordner/{number:05d}.pdf", variants[number % 3])
    with zipfile.ZipFile(archive) as handle:
        records = zip_member_references(handle)
    sources = [pdf_source("", archive=str(archive), member=reference) for _info, reference in records]
    return archive, sources


def _runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths,
        {"id": "bulk_pdf", "name": "Bulk PDF", "steps": [], "options": {}}, run_id="bulk_pdf")
    runner.parallel_workers = 1
    runner.chunk_size = 73
    return runner


def _read_counters(monkeypatch, archive):
    opens = []
    members = Counter()
    original_init = zipfile.ZipFile.__init__
    original_open = zipfile.ZipFile.open

    def init(self, file, mode="r", *args, **kwargs):
        if mode == "r" and Path(file) == archive:
            opens.append(str(file))
        return original_init(self, file, mode, *args, **kwargs)

    def member_open(self, name, mode="r", *args, **kwargs):
        if Path(self.filename) == archive and mode == "r":
            info = name if isinstance(name, zipfile.ZipInfo) else self.getinfo(name)
            members[info.header_offset] += 1
        return original_open(self, name, mode, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "__init__", init)
    monkeypatch.setattr(zipfile.ZipFile, "open", member_open)
    return opens, members


def test_1985_zip_pdfs_are_extracted_once_and_keep_order_types_and_unicode(tmp_path, monkeypatch):
    archive, sources = _archive(tmp_path, 1985)
    original = archive.read_bytes()
    opens, members = _read_counters(monkeypatch, archive)
    runner = _runner(tmp_path)
    runner._pdf_sources = lambda _step: sources
    try:
        result = runner._pdf_page_count({"type": "pdf_page_count", "output": "pdfs", "settings": {
            "pdf_analysis_depth": 2, "qpdf_mode": "manual", "qpdf_path": str(tmp_path / "not_installed"),
        }})
        frame = runner._store().head(result, 1986)
        assert result.row_count == 1985
        assert frame[DATEINAME].tolist() == [f"{number:05d}.pdf" for number in range(1985)]
        assert frame[VOLLSTAENDIGER_PFAD].tolist() == [source.path for source in sources]
        assert frame[SEITENANZAHL].tolist() == [number % 3 + 1 for number in range(1985)]
        assert frame[PDF_TITEL].tolist() == ["Äкт 0005.0"] * 1985
        assert result.logical_types[SEITENANZAHL] == "integer"
        assert str(frame[SEITENANZAHL].dtype) == "Int64"
        assert set(frame[LESESTATUS]) == {"Erfolgreich"}
        assert len(opens) == 1
        assert len(members) == 1985 and set(members.values()) == {1}
        assert archive.read_bytes() == original
    finally:
        runner.close()


def test_all_deep_checks_use_the_same_extracted_pdf_and_keep_attachment_origins(tmp_path, monkeypatch):
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.add_attachment("Äкт.xml", b"<root>0005.0</root>")
    stream = BytesIO()
    writer.write(stream)
    archive = tmp_path / "deep.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("inside.pdf", stream.getvalue())
    source = pdf_source("", archive=str(archive), member="inside.pdf")
    opens, members = _read_counters(monkeypatch, archive)
    inspected = []

    def external(path, settings):
        assert path.exists()
        assert len(PdfReader(path).pages) == 1
        inspected.append(path)
        return {service_column_name("QPDF-Prüfstatus"): "OK"}

    monkeypatch.setattr(pdf_runtime, "examine_pdf_externally", external)
    row, ok, warning, attachments = pdf_runtime._pdf_analysis_worker((source, {
        "pdf_analysis_depth": 5, "_resolved_tools": {},
    }))
    assert ok and not warning
    assert row[VOLLSTAENDIGER_PFAD] == source.path
    assert attachments[0][service_column_name("Vollständiger Pfad Hauptdokument")] == source.path
    assert len(opens) == 1 and sum(members.values()) == 1
    assert len(inspected) == 1 and not inspected[0].exists()


def test_duplicate_zip_member_names_keep_distinct_pdf_identities(tmp_path):
    archive = tmp_path / "duplicates.zip"
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("same.pdf", _pdf(1, "first"))
            handle.writestr("same.pdf", _pdf(3, "second"))
    with zipfile.ZipFile(archive) as handle:
        references = zip_member_references(handle)
    with scoped_zip_session():
        results = [pdf_runtime._pdf_analysis_worker((pdf_source("", archive=str(archive), member=reference), {}))
                   for _info, reference in reversed(references)]
    assert [result[0][SEITENANZAHL] for result in results] == [3, 1]
    assert [result[0][PDF_TITEL] for result in results] == ["second", "first"]
    assert all(result[1] for result in results)
    assert results[0][0][VOLLSTAENDIGER_PFAD] != results[1][0][VOLLSTAENDIGER_PFAD]


def test_network_pdf_extended_checks_read_original_once(tmp_path, monkeypatch):
    import app.zip_pdf_source as sources
    original = tmp_path / "network.pdf"
    original.write_bytes(_pdf(2))
    monkeypatch.setattr(sources, "_network_pdf_path", lambda _path: True)
    original_open = Path.open
    reads = []
    inspected = []

    def opened(self, mode="r", *args, **kwargs):
        if self == original and mode == "rb":
            reads.append(self)
        return original_open(self, mode, *args, **kwargs)

    def external(path, _settings):
        assert path != original and len(PdfReader(path).pages) == 2
        inspected.append(path)
        return {}

    monkeypatch.setattr(Path, "open", opened)
    monkeypatch.setattr(pdf_runtime, "examine_pdf_externally", external)
    row, ok, warning, _children = pdf_runtime._pdf_analysis_worker((str(original), {
        "pdf_analysis_depth": 3, "_resolved_tools": {},
    }))
    assert ok and not warning and row[VOLLSTAENDIGER_PFAD] == str(original)
    assert len(reads) == 1 and len(inspected) == 1
    assert not inspected[0].exists()


@pytest.mark.parametrize("network", [False, True])
def test_cancelled_materialization_rethrows_and_removes_temporary_files(tmp_path, monkeypatch, network):
    import app.zip_pdf_source as sources
    archive, references = _archive(tmp_path, 1)
    original = tmp_path / "network.pdf"
    original.write_bytes(_pdf())
    source = pdf_source(str(original)) if network else references[0]
    monkeypatch.setattr(sources, "_network_pdf_path", lambda _path: network)
    original_directory = tempfile.TemporaryDirectory
    directories = []

    def directory(*, prefix):
        result = original_directory(prefix=prefix, dir=tmp_path)
        directories.append(Path(result.name))
        return result

    monkeypatch.setattr(sources, "TemporaryDirectory", directory)
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        if checks >= 3:
            raise ScenarioCancelled("cancel extraction")

    with pytest.raises(ScenarioCancelled, match="cancel extraction"):
        with materialized_pdf_source(source, snapshot_network=True, check_cancelled=cancelled):
            pytest.fail("Cancelled source must not be published")
    assert directories and all(not directory.exists() for directory in directories)


def test_cancelled_pdf_task_drops_partial_output_table(tmp_path):
    _archive_path, sources = _archive(tmp_path, 5)
    runner = _runner(tmp_path)
    runner.chunk_size = 1
    runner._pdf_sources = lambda _step: sources
    store = runner._store()
    cancelled = False
    append = store.append_frame

    def recorded(*args, **kwargs):
        nonlocal cancelled
        append(*args, **kwargs)
        cancelled = True

    store.append_frame = recorded
    runner.cancel_check = lambda: cancelled
    try:
        with pytest.raises(ScenarioCancelled):
            runner._pdf_page_count({"type": "pdf_page_count", "output": "partial", "settings": {}})
        with store.connect() as db:
            assert not db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%partial%'").fetchall()
    finally:
        runner.close()


def test_preview_stops_before_extracting_unused_zip_pdfs(tmp_path, monkeypatch):
    archive, sources = _archive(tmp_path, 300)
    opens, members = _read_counters(monkeypatch, archive)
    runner = _runner(tmp_path)
    runner.preview_mode = True
    runner.preview_row_limit = 3
    runner._pdf_sources = lambda _step: sources
    try:
        result = runner._pdf_page_count({"type": "pdf_page_count", "output": "preview", "settings": {}})
        assert result.row_count == 3
        assert len(opens) == 1 and len(members) == 3 and set(members.values()) == {1}
        assert runner._store().head(result, 4)[SEITENANZAHL].tolist() == [1, 2, 3]
    finally:
        runner.close()


def test_network_snapshot_rejects_changed_source_and_cleans_up(tmp_path, monkeypatch):
    import app.zip_pdf_source as sources
    original = tmp_path / "network.pdf"
    original.write_bytes(_pdf())
    monkeypatch.setattr(sources, "_network_pdf_path", lambda _path: True)
    directories = []
    original_directory = tempfile.TemporaryDirectory

    def directory(*, prefix):
        result = original_directory(prefix=prefix, dir=tmp_path)
        directories.append(Path(result.name))
        return result

    monkeypatch.setattr(sources, "TemporaryDirectory", directory)
    checks = 0

    def changed():
        nonlocal checks
        checks += 1
        if checks == 3:
            with original.open("ab") as handle:
                handle.write(b"changed during read")

    with pytest.raises(RuntimeError, match="während des Lesens geändert"):
        with materialized_pdf_source(pdf_source(str(original)), snapshot_network=True, check_cancelled=changed):
            pytest.fail("Changed source must not be used by PDF tools")
    assert directories and all(not directory.exists() for directory in directories)


@pytest.mark.parametrize("action", ["delete", "replace"])
def test_completed_network_pdf_copy_never_stats_or_reopens_original(tmp_path, monkeypatch, action):
    import app.zip_pdf_source as sources
    original = tmp_path / "network.pdf"
    original.write_bytes(_pdf(2))
    monkeypatch.setattr(sources, "_network_pdf_path", lambda _path: True)
    source_stat, source_open = Path.stat, Path.open
    checks = 0
    completed = False
    reads = []

    def changed_after_copy():
        nonlocal checks, completed
        checks += 1
        if checks == 4:  # Initial check, first block, EOF, then completed copy.
            if action == "delete":
                original.unlink()
            else:
                original.write_bytes(_pdf(3))
            completed = True

    def stat(path, *args, **kwargs):
        if path == original and completed:
            pytest.fail("Completed network copy must not stat its original again")
        return source_stat(path, *args, **kwargs)

    def opened(path, mode="r", *args, **kwargs):
        if path == original and mode == "rb":
            assert not completed, "Completed network copy must not reopen its original"
            reads.append(path)
        return source_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", opened)
    with materialized_pdf_source(pdf_source(str(original)), snapshot_network=True,
                                 check_cancelled=changed_after_copy) as snapshot:
        assert completed and len(PdfReader(snapshot).pages) == 2
        assert snapshot != original
    assert len(reads) == 1 and not snapshot.exists()


def test_network_pdf_copy_still_rejects_truncated_read_and_cleans_snapshot(tmp_path, monkeypatch):
    import app.zip_pdf_source as sources
    original = tmp_path / "network.pdf"
    original.write_bytes(_pdf(2))
    monkeypatch.setattr(sources, "_network_pdf_path", lambda _path: True)
    checks = 0

    def truncate_before_read():
        nonlocal checks
        checks += 1
        if checks == 2:
            original.write_bytes(b"%PDF-truncated")

    with pytest.raises(RuntimeError, match="während des Lesens geändert"):
        with materialized_pdf_source(pdf_source(str(original)), snapshot_network=True,
                                     check_cancelled=truncate_before_read):
            pytest.fail("Incomplete source bytes must not become a snapshot")


def _spawn_pdf_session(connection, sources, token, marker):
    """Run the real workers in a fresh spawned process and record finalization."""
    import app.pdf_worker_scope as scope
    original_close = scope._close_worker_scope
    original_init = zipfile.ZipFile.__init__
    handles = []

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        handles.append(self)

    def close():
        original_close()
        Path(marker).write_text(json.dumps({"all_closed": all(handle.fp is None for handle in handles),
                                          "archive_opens": len(handles)}), encoding="utf-8")

    scope._close_worker_scope = close
    zipfile.ZipFile.__init__ = init
    try:
        results = [pdf_runtime._pdf_analysis_worker((source, {"_zip_operation": token})) for source in sources]
        connection.send({"count": len(results), "pages": [item[0][SEITENANZAHL] for item in results],
                         "all_ok": all(item[1] for item in results), "archive_opens": len(handles),
                         "open_before_exit": sum(handle.fp is not None for handle in handles)})
    finally:
        connection.close()


def test_actual_spawn_reuses_one_archive_for_120_pdfs_and_closes_at_worker_exit(tmp_path):
    _archive_path, sources = _archive(tmp_path, 120)
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    marker = tmp_path / "worker_closed.json"
    process = context.Process(target=_spawn_pdf_session, args=(child, sources, "bulk-operation", str(marker)))
    process.start()
    child.close()
    try:
        assert parent.poll(45), "Spawned PDF process did not report results"
        result = parent.recv()
        process.join(15)
        assert process.exitcode == 0
        assert result == {"count": 120, "pages": [number % 3 + 1 for number in range(120)],
                          "all_ok": True, "archive_opens": 1, "open_before_exit": 1}
        assert json.loads(marker.read_text(encoding="utf-8")) == {"all_closed": True, "archive_opens": 1}
    finally:
        parent.close()
        if process.is_alive():
            process.terminate()
            process.join(10)


@pytest.mark.parametrize("task_kind", ["analysis", "analysis_attachments", "barcode"])
@pytest.mark.parametrize("late_failure", ["cancel", "source_change", "source_delete"])
def test_final_pdf_write_honors_cancel_and_keeps_read_snapshot(tmp_path, task_kind, late_failure):
    """Exercise final short batches, including the last attachment-table write."""
    source = tmp_path / "source.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    if task_kind == "analysis_attachments":
        writer.add_attachment("source.xml", b"<Root><Id>0005.0</Id></Root>")
    with source.open("wb") as handle:
        writer.write(handle)
    runner = _runner(tmp_path)
    store = runner._store()
    with store.connect() as db:
        before = set(db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    original_append = store.append_frame
    writes = []
    cancelled = [False]
    last_write = 2 if task_kind == "analysis_attachments" else 1

    def append(*args, **kwargs):
        original_append(*args, **kwargs)
        writes.append(args[0])
        if len(writes) == last_write:
            if late_failure == "cancel":
                cancelled[0] = True
            elif late_failure == "source_delete":
                source.unlink()
            else:
                with source.open("ab") as handle:
                    handle.write(b"\n% changed after final result write\n")

    store.append_frame = append
    runner.cancel_check = lambda: cancelled[0]
    settings = {"source_directory": str(tmp_path), "recursive": False}
    if task_kind == "barcode":
        settings.update(barcode_code128=True, barcode_code39=False, barcode_qr=False)
        execute = runner._pdf_barcode_scan
        task_type = "pdf_barcode_scan"
    else:
        settings["pdf_analysis_depth"] = 5 if task_kind == "analysis_attachments" else 1
        execute = runner._pdf_page_count
        task_type = "pdf_page_count"
    try:
        if late_failure == "cancel":
            with pytest.raises(ScenarioCancelled):
                execute({"type": task_type, "output": "late_pdf", "settings": settings})
        else:
            outcome = execute({"type": task_type, "output": "late_pdf", "settings": settings})
            primary = outcome.value if hasattr(outcome, "value") else outcome
            assert primary.row_count >= 1
            if task_kind != "barcode":
                assert primary.head(1)[SEITENANZAHL].tolist() == [1]
            if task_kind == "analysis_attachments":
                assert sum(ref.row_count for ref in outcome.extras.values()) == 1
        assert len(writes) == last_write
        assert source.resolve() in runner.source_fingerprints
        with store.connect() as db:
            current = set(db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
            assert (current == before) if late_failure == "cancel" else (current > before)
    finally:
        runner.close()
