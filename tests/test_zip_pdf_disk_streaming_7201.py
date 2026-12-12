"""Large ZIP PDFs use local temporary files, not a fixed 512-MiB memory cap."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter

from app.tasks.pdf_runtime import _pdf_analysis_worker, _pdf_barcode_worker
from app.barcode_pdf import BarcodePageResult, BarcodeScanResult
from app.system_columns import service_column_name
from app.zip_pdf_source import (
    PdfSource, ZIP_PDF_CHUNK_BYTES, _check_zip_pdf_ratio, _check_zip_pdf_space,
    materialized_pdf_source, open_pdf_source, pdf_source,
)


def _create_archive(tmp_path, member="belege/seite.pdf"):
    document = PdfWriter()
    document.add_blank_page(width=300, height=200)
    buffer = BytesIO()
    document.write(buffer)
    data = buffer.getvalue()
    archive = tmp_path / "Ausgang.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(member, data)
    return archive, member, data


def _track_tempdirs(monkeypatch, tmp_path):
    import app.zip_pdf_source as module

    original = tempfile.TemporaryDirectory
    temporary_directories = []

    def _directory(*, prefix):
        context = original(prefix=prefix, dir=tmp_path)
        temporary_directories.append(context.name)
        return context

    monkeypatch.setattr(module, "TemporaryDirectory", _directory)
    return temporary_directories


def test_zip_pdf_is_a_disk_file_and_cleanup_occurs_after_success(tmp_path, monkeypatch):
    archive, member, data = _create_archive(tmp_path)
    temporary = _track_tempdirs(monkeypatch, tmp_path)
    source = pdf_source("", archive=str(archive), member=member)
    with materialized_pdf_source(source) as path:
        assert isinstance(path, Path)
        assert path.name == "document.pdf"
        assert path.read_bytes() == data
        assert PdfReader(str(path)).get_num_pages() == 1
    assert temporary and all(not Path(directory).exists() for directory in temporary)
    assert archive.is_file()
    with open_pdf_source(source) as stream:
        assert stream.seekable()
        assert stream.read(10) == data[:10]
        stream.seek(0)
        assert PdfReader(stream).get_num_pages() == 1
    assert all(not Path(directory).exists() for directory in temporary)


def test_streaming_never_reads_member_in_one_unbounded_allocation(tmp_path, monkeypatch):
    archive, member, data = _create_archive(tmp_path)
    original = zipfile.ZipExtFile.read
    sizes = []

    def tracked_read(self, n=-1):
        sizes.append(n)
        assert 0 < n <= ZIP_PDF_CHUNK_BYTES
        return original(self, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", tracked_read)
    with open_pdf_source(pdf_source("", archive=str(archive), member=member)) as document:
        assert document.read() == data
    assert sizes and -1 not in sizes


def test_barcode_worker_opens_local_file_not_bytes_and_cleans_up(tmp_path, monkeypatch):
    archive, member, data = _create_archive(tmp_path)
    temporary = _track_tempdirs(monkeypatch, tmp_path)
    source = pdf_source("", archive=str(archive), member=member)
    seen = []

    def fake_scan(path, _settings):
        assert isinstance(path, Path) and path.is_file()
        assert path.read_bytes() == data
        seen.append(path)
        return BarcodeScanResult(1, [BarcodePageResult(1, [{"type": "QR Code", "value": "A"}])])

    with patch("app.tasks.pdf_runtime.scan_pdf_barcodes", side_effect=fake_scan):
        rows, success, has_barcodes, warning = _pdf_barcode_worker(
            (source.path, {"barcode_code39": False, "barcode_code128": False, "barcode_qr": True})
        )
    assert (success, has_barcodes, warning) == (True, True, "")
    assert rows[0][service_column_name("Vollständiger Pfad")] == source.path
    assert rows[0][service_column_name("Anzahl Barcodes")] == 1
    assert all(not p.exists() for p in seen)
    assert temporary and all(not Path(p).exists() for p in temporary)


def test_pdf_analysis_works_from_archive_without_changing_reference(tmp_path, monkeypatch):
    archive, member, _ = _create_archive(tmp_path)
    temporary = _track_tempdirs(monkeypatch, tmp_path)
    reference = pdf_source("", archive=str(archive), member=member)
    row, success, warning = _pdf_analysis_worker(reference.path)
    assert success and not warning
    assert row[service_column_name("Seitenanzahl")] == 1
    assert row[service_column_name("Vollständiger Pfad")] == reference.path
    assert temporary and all(not Path(p).exists() for p in temporary)


def test_no_512_mib_limit_when_disk_has_space(tmp_path, monkeypatch):
    import app.zip_pdf_source as module
    # Avoid allocating a 600-MiB fixture: test the actual member preflight
    # against a reported PDF that is larger than the removed legacy threshold.
    info = zipfile.ZipInfo("large.pdf")
    info.file_size = 600 * 1024 * 1024
    info.compress_size = 300 * 1024 * 1024
    src = PdfSource(str(tmp_path / "A.zip/large.pdf"), str(tmp_path / "A.zip"), "large.pdf")
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _path: SimpleNamespace(free=4 * 1024**3))
    _check_zip_pdf_ratio(info, src)
    _check_zip_pdf_space(info.file_size, tmp_path, src)


def test_zip_bomb_guard_and_disk_space_guard_are_separate(tmp_path, monkeypatch):
    import app.zip_pdf_source as module
    src = PdfSource("archive.zip/file.pdf", "archive.zip", "file.pdf")
    bomb = zipfile.ZipInfo("file.pdf")
    bomb.file_size = 2 * 1024**3
    bomb.compress_size = 4096
    with pytest.raises(ValueError, match="ZIP-Bombe.*archive.zip -> file.pdf"):
        _check_zip_pdf_ratio(bomb, src)
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _path: SimpleNamespace(free=100 * 1024**2))
    with pytest.raises(ValueError, match="Nicht genügend freier temporärer Speicherplatz.*archive.zip -> file.pdf"):
        _check_zip_pdf_space(150 * 1024**2, tmp_path, src)


def test_archive_errors_are_specific_and_cleanup_on_failure(tmp_path, monkeypatch):
    archive, member, _ = _create_archive(tmp_path)
    temporary = _track_tempdirs(monkeypatch, tmp_path)
    source = pdf_source("", archive=str(archive), member=member)
    with pytest.raises(FileNotFoundError, match="nicht gefunden.*Ausgang.zip -> missing.pdf"):
        with open_pdf_source(PdfSource("virtual", str(archive), "missing.pdf")):
            pass
    with pytest.raises(ValueError, match="ist ein Verzeichnis.*Ausgang.zip -> Ordner/"):
        with open_pdf_source(PdfSource("virtual", str(archive), "Ordner/")):
            pass
    monkeypatch.setattr("app.zip_pdf_source._check_zip_pdf_space", lambda *args: (_ for _ in ()).throw(ValueError("simuliert: kein Speicherplatz")))
    with pytest.raises(ValueError, match="kein Speicherplatz"):
        with open_pdf_source(source):
            pass
    assert temporary and all(not Path(p).exists() for p in temporary)


def test_broken_zip_message_identifies_member(tmp_path):
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    source = PdfSource("virtual", str(broken), "page.pdf")
    with pytest.raises(ValueError, match="beschädigt.*broken.zip -> page.pdf"):
        with open_pdf_source(source):
            pass


def test_temporary_pdf_is_removed_if_downstream_consumer_fails(tmp_path, monkeypatch):
    archive, member, _ = _create_archive(tmp_path)
    temporary = _track_tempdirs(monkeypatch, tmp_path)
    with pytest.raises(RuntimeError, match="unterbrochen"):
        with materialized_pdf_source(pdf_source("", archive=str(archive), member=member)) as path:
            assert path.exists()
            raise RuntimeError("unterbrochen")
    assert temporary and all(not Path(p).exists() for p in temporary)
