# Copyright © 2025-2026 Andrey Shpak
# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

"""Prepare portable PDF executables beside the Windows EXE at build time only."""

import argparse
import hashlib
import os
import shutil
import stat
import tempfile
import urllib.request
import urllib.error
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_EXPANDED_BYTES = 180 * 1024 * 1024


@dataclass(frozen=True)
class ToolArchive:
    name: str
    archive: str
    url: str
    sha256: str
    prefix: str
    mandatory_files: tuple[str, ...]


ARCHIVES = (
    ToolArchive(
        'qpdf', 'qpdf-12.3.1-msvc64.zip',
        'https://github.com/qpdf/qpdf/releases/download/v12.3.1/qpdf-12.3.1-msvc64.zip',
        '6d00ff0e75faf3fb28ff3796997d9c96fa7da6d6bb15ec764e5d3180c1a16ab5',
        'qpdf-12.3.1-msvc64/',
        ('bin/qpdf.exe', 'bin/qpdf30.dll',
         'share/doc/qpdf/manual-html/license.html'),
    ),
    ToolArchive(
        'poppler', 'Release-25.12.0-0.zip',
        'https://github.com/oschwartz10612/poppler-windows/releases/download/v25.12.0-0/Release-25.12.0-0.zip',
        '9499c7474e4deb41c80ef5ea4a18cc1f3843695fbfa3c247db5c46c6eab2e26f',
        'poppler-25.12.0/',
        ('Library/bin/pdfinfo.exe', 'Library/bin/pdffonts.exe',
         'Library/bin/pdfimages.exe', 'share/poppler/COPYING.gpl2'),
    ),
)


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            hasher.update(block)
    return hasher.hexdigest()


def _ensure_archive(spec: ToolArchive, directory: Path, *, download: bool) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / spec.archive
    if path.is_file():
        if path.stat().st_size > MAX_ARCHIVE_BYTES or _digest(path) != spec.sha256:
            raise ValueError(f'Archiv-Prüfsumme stimmt nicht: {path}')
        print(f'Nutze lokal bereitgestelltes Archiv: {spec.archive}', flush=True)
        return path

    if not download:
        raise FileNotFoundError(f'Archiv fehlt: {path}')

    print(f'Lade offizielles Werkzeug herunter: {spec.url}', flush=True)
    fd, temporary = tempfile.mkstemp(prefix='.download-', suffix='.zip', dir=directory)
    try:
        with os.fdopen(fd, 'wb') as dest, urllib.request.urlopen(spec.url, timeout=60) as response:
            while block := response.read(1024 * 1024):
                dest.write(block)
                if dest.tell() > MAX_ARCHIVE_BYTES:
                    raise ValueError(f'Archiv zu groß: {spec.name}')
        if _digest(Path(temporary)) != spec.sha256:
            raise ValueError(f'Heruntergeladenes Archiv hat eine andere Prüfsumme: {spec.name}')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def _include(spec: ToolArchive, relpath: PurePosixPath) -> bool:
    parts = relpath.parts
    if not parts:
        return False
    if spec.name == 'qpdf':
        return parts[0] == 'bin' or relpath.as_posix() in {
            'share/doc/qpdf/manual-html/license.html',
            'share/doc/qpdf/manual-html/_sources/license.rst.txt',
        }
    # Keep the bundled CMaps and config files: Poppler tools may need them.
    return parts[:2] in (('Library', 'bin'), ('Library', 'share'), ('share', 'poppler'))


def _unpack(spec: ToolArchive, archive_path: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    count, size = 0, 0
    extracted: set[str] = set()
    with zipfile.ZipFile(archive_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace('\\', '/')
            if not name.startswith(spec.prefix):
                raise ValueError(f'Fremder Archivpfad: {info.filename}')
            relative = PurePosixPath(name[len(spec.prefix):])
            if (relative.is_absolute() or '..' in relative.parts
                    or not relative.parts or ':' in relative.as_posix()):
                raise ValueError(f'Unerlaubter Archivpfad: {info.filename}')
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError(f'Symbolischer Link im Archiv: {info.filename}')
            if not _include(spec, relative):
                continue
            size += info.file_size
            count += 1
            if size > MAX_EXPANDED_BYTES or count > 1000:
                raise ValueError(f'Archiv enthaelt zu viele Dateien: {spec.name}')
            output = dest.joinpath(*relative.parts)
            output.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, output.open('wb') as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            extracted.add(relative.as_posix())

    missing = set(spec.mandatory_files) - extracted
    if missing:
        raise ValueError(f'Wichtige Dateien fehlen in {spec.archive}: {sorted(missing)}')
    if spec.name == 'qpdf':
        # The upstream ZIP links to Apache 2.0 but does not contain its full text.
        license_file = ROOT / 'vendor' / 'pdf_tools' / 'licenses' / 'Apache-2.0.txt'
        if not license_file.is_file():
            raise FileNotFoundError(f'Fehlender vollständiger Apache-Lizenztext: {license_file}')
        shutil.copyfile(license_file, dest / 'LICENSE-APACHE-2.0.txt')
    print(f'{spec.name}: {count} Dateien im Tools-Verzeichnis vorbereitet.', flush=True)


def prepare_pdf_tools(
    archives_dir: Path,
    output_dir: Path,
    *,
    download: bool = True,
    specs: tuple[ToolArchive, ...] = ARCHIVES,
) -> None:
    """Verify downloaded ZIPs and atomically replace only the generated Tools folder."""
    output_dir = Path(output_dir)
    parent = output_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    if output_dir.exists():
        raise FileExistsError(f'Tools-Ausgabe existiert bereits: {output_dir}')
    temp = Path(tempfile.mkdtemp(prefix='.pdf-tools-', dir=parent))
    try:
        for spec in specs:
            archive = _ensure_archive(spec, Path(archives_dir), download=download)
            _unpack(spec, archive, temp / spec.name)
        temp.rename(output_dir)
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def main() -> int:
    parser = argparse.ArgumentParser(description='qpdf und Poppler für den Windows-Build vorbereiten')
    parser.add_argument('--archive-dir', type=Path, default=ROOT / 'vendor' / 'pdf_tools')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist' / 'ReportFlow' / 'Tools')
    parser.add_argument('--no-download', action='store_true')
    args = parser.parse_args()
    try:
        prepare_pdf_tools(args.archive_dir, args.output, download=not args.no_download)
    except (OSError, ValueError, zipfile.BadZipFile, urllib.error.URLError) as exc:
        parser.exit(1, f'PDF-Werkzeuge konnten nicht vorbereitet werden: {exc}\n')
    print('Tools-Verzeichnis vollständig vorbereitet.', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
