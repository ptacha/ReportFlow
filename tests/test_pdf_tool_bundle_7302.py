"""Windows release tools are reproducible and cannot escape their output folder."""
from __future__ import annotations

import hashlib
from pathlib import Path
from zipfile import ZipFile

import pytest

from tools.prepare_pdf_tools import ARCHIVES, ToolArchive, prepare_pdf_tools
from tools.verify_windows_bundle import verify_bundle


ROOT = Path(__file__).resolve().parents[1]


def _fixture_archive(folder: Path, *, malicious: bool = False) -> ToolArchive:
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / "mini.zip"
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("demo/bin/qpdf.exe", b"portable")
        zipped.writestr("demo/share/doc/qpdf/manual-html/license.html", b"license")
        if malicious:
            zipped.writestr("demo/bin/../../../escape.txt", b"should not escape")
    return ToolArchive(
        name="qpdf", archive=archive.name, url="https://example.invalid/archive.zip",
        sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        prefix="demo/",
        mandatory_files=("bin/qpdf.exe", "share/doc/qpdf/manual-html/license.html"),
    )


def test_configured_upstream_zip_checksums_and_paths_are_complete():
    assert tuple(archive.name for archive in ARCHIVES) == ("qpdf", "poppler")
    assert all(len(archive.sha256) == 64 for archive in ARCHIVES)
    assert all(archive.url.startswith("https://github.com/") for archive in ARCHIVES)
    assert all(archive.mandatory_files for archive in ARCHIVES)


def test_tools_extraction_creates_exact_external_folder_without_download(tmp_path):
    spec = _fixture_archive(tmp_path / "vendor")
    tools = tmp_path / "release" / "Tools"
    prepare_pdf_tools(tmp_path / "vendor", tools, download=False, specs=(spec,))
    assert (tools / "qpdf" / "bin" / "qpdf.exe").read_bytes() == b"portable"
    assert (tools / "qpdf" / "share" / "doc" / "qpdf" / "manual-html" / "license.html").is_file()
    assert not any(item.name.startswith('.pdf-tools-') for item in tools.parent.iterdir())
    with pytest.raises(FileExistsError):
        prepare_pdf_tools(tmp_path / "vendor", tools, download=False, specs=(spec,))


def test_zip_entry_cannot_escape_tools_directory(tmp_path):
    spec = _fixture_archive(tmp_path / "vendor", malicious=True)
    output = tmp_path / "release" / "Tools"
    with pytest.raises(ValueError, match="Unerlaubter Archivpfad"):
        prepare_pdf_tools(tmp_path / "vendor", output, download=False, specs=(spec,))
    assert not output.exists()
    assert not (tmp_path / "escape.txt").exists()


def test_archive_checksum_fail_closed(tmp_path):
    spec = _fixture_archive(tmp_path / "vendor")
    altered = ToolArchive(spec.name, spec.archive, spec.url, "0" * 64, spec.prefix, spec.mandatory_files)
    with pytest.raises(ValueError, match="Prüfsumme"):
        prepare_pdf_tools(tmp_path / "vendor", tmp_path / "release" / "Tools", download=False, specs=(altered,))


def test_windows_build_places_tools_beside_exe_and_verifier_rejects_missing_pdf_tools(tmp_path):
    # Resolve build_windows.bat from this test file, not the pytest current folder.
    source = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert r'tools\prepare_pdf_tools.py --archive-dir "vendor\pdf_tools" --output "dist\ReportFlow\Tools"' in source
    assert source.index(r'tools\prepare_pdf_tools.py') < source.index(r'tools\verify_windows_bundle.py')

    # Never check Path(".") here: the caller may already have a Tools folder.
    release = tmp_path / "dist" / "ReportFlow"
    release.mkdir(parents=True)
    assert "Der Ordner Tools fehlt." in verify_bundle(release)

    # A Tools folder without the required PDF executables must be rejected too.
    (release / "Tools").mkdir()
    errors = verify_bundle(release)
    assert "Der Ordner Tools fehlt." not in errors
    assert "PDF-Werkzeug fehlt in Tools: qpdf/bin/qpdf.exe" in errors
    assert "PDF-Werkzeug fehlt in Tools: poppler/Library/bin/pdfinfo.exe" in errors
