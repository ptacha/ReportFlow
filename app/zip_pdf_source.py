"""ZIP-member references for PDF tasks (not ordinary Windows filesystem paths).

A virtual path has the form ``C:\\folder\\archive.zip\\dir\\file.pdf``.  Keep
that spelling for table interchange but always open archive and member separately.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from typing import BinaryIO, Callable, Iterator
import zipfile
from .zip_member_identity import select_zip_member, split_zip_member_reference
from .zip_archive_session import open_zip_archive
from .core.execution import ScenarioCancelled

# ZIP members are extracted in small blocks to a temporary *disk* file.  There
# is no arbitrary 512 MiB PDF ceiling: extraction is instead constrained by
# free local temporary space and a defensive ZIP-expansion-ratio check.
ZIP_PDF_CHUNK_BYTES = 4 * 1024 * 1024
ZIP_PDF_SPACE_CHECK_BYTES = 64 * 1024 * 1024
ZIP_PDF_MIN_FREE_BYTES = 64 * 1024 * 1024
ZIP_PDF_MAX_EXPANSION_RATIO = 1000
ZIP_PDF_RATIO_CHECK_MIN_BYTES = 64 * 1024 * 1024
_ARCHIVE_END = re.compile(r"\.zip(?=[/\\])", re.IGNORECASE)


@dataclass(frozen=True)
class PdfSource:
    path: str
    archive: str = ""
    member: str = ""
    member_reference: str = ""

    @property
    def name(self) -> str:
        return self.member.rsplit("/", 1)[-1] if self.member else Path(self.path).name

    @property
    def physical_source(self) -> str:
        return self.archive or self.path


def virtual_zip_path(archive: str | Path, member: str) -> str:
    # Keep precisely one Windows separator on Windows; ZIP members always use
    # forward slashes internally even when the virtual path uses backslashes.
    prefix = str(archive).rstrip("/\\")
    divider = "\\" if os.name == "nt" else "/"
    return prefix + divider + member.replace("\\", "/").replace("/", divider).lstrip("/\\")


def _validate_member(member: str) -> str:
    value = member.replace("\\", "/")
    parts = value.split("/")
    if not value or value.startswith("/") or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Ungültiger Pfad innerhalb des ZIP-Archivs")
    if ":" in parts[0]:
        raise ValueError("Ungültiger ZIP-Pfad: Laufwerksbezeichnung im Archiv")
    return value


def pdf_source(value: str, *, archive: str = "", member: str = "") -> PdfSource:
    """Resolve a disk PDF, a known ZIP member or a virtual ZIP-member path.

    For virtual paths, prefer the longest *existing* .zip prefix, not the first
    occurrence (directory names can themselves end in .zip).
    """
    # A path is an identity; leading spaces may belong to its first component.
    text = str(value)
    if archive or member:
        if not archive or not member:
            raise ValueError("Archivpfad und Pfad im Archiv müssen beide vorhanden sein")
        reference = _validate_member(member)
        original, offset, _crc = split_zip_member_reference(reference)
        member = _validate_member(original)
        path = virtual_zip_path(archive, reference)
        return PdfSource(path, str(archive), member, reference if offset is not None else "")
    for match in reversed(list(_ARCHIVE_END.finditer(text))):
        prefix, tail = text[:match.end()], text[match.end() + 1:]
        if Path(prefix).is_file():
            return pdf_source('', archive=prefix, member=tail)
    return PdfSource(text)


def pdf_source_suffix(value: str) -> str:
    return Path(value.replace("\\", "/")).suffix.lower()


def _zip_pdf_origin(source: PdfSource) -> str:
    return f"{source.archive} -> {source.member}" if source.archive else source.path


def _temporary_reserve(free_bytes: int) -> int:
    # Do not fill the disk completely even when an archive reports a valid size.
    return max(ZIP_PDF_MIN_FREE_BYTES, free_bytes // 20)


def _check_zip_pdf_space(expected_bytes: int, temp_directory: Path, source: PdfSource) -> None:
    available = shutil.disk_usage(temp_directory).free
    if expected_bytes > max(0, available - _temporary_reserve(available)):
        raise ValueError(
            f"Nicht genügend freier temporärer Speicherplatz für ZIP-PDF "
            f"({_zip_pdf_origin(source)}): benötigt {expected_bytes} Byte, verfügbar {available} Byte"
        )


def _check_zip_pdf_ratio(info: zipfile.ZipInfo, source: PdfSource) -> None:
    # A very highly compressed *large* member is the common ZIP-bomb signal.
    # Smaller, innocuous documents are not subject to this heuristic.
    if (
        info.file_size >= ZIP_PDF_RATIO_CHECK_MIN_BYTES
        and info.file_size > ZIP_PDF_MAX_EXPANSION_RATIO * max(1, info.compress_size)
    ):
        raise ValueError(
            f"ZIP-PDF mit verdächtigem Kompressionsverhältnis (mögliche ZIP-Bombe): "
            f"{_zip_pdf_origin(source)}"
        )


def _network_pdf_path(path: Path) -> bool:
    """Recognize UNC and mapped network drives without probing file contents."""
    text = str(path)
    if text.startswith(("\\\\", "//")):
        return True
    if os.name == "nt" and path.drive:
        try:
            import ctypes
            return ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4
        except (AttributeError, OSError):
            return False
    return False


@contextmanager
def _network_pdf_snapshot(source: PdfSource, check_cancelled: Callable[[], None]) -> Iterator[Path]:
    original = Path(source.path)
    before = original.stat()
    with TemporaryDirectory(prefix="ReportFlow_PDF_Snapshot_") as directory:
        folder = Path(directory)
        _check_zip_pdf_space(before.st_size, folder, source)
        snapshot = folder / "document.pdf"
        written = 0
        with original.open("rb") as handle, snapshot.open("wb") as output:
            while True:
                check_cancelled()
                block = handle.read(ZIP_PDF_CHUNK_BYTES)
                if not block:
                    break
                output.write(block)
                written += len(block)
                if written > before.st_size:
                    raise RuntimeError(f"PDF-Quelldatei wurde während des Lesens geändert: {source.path}")
        check_cancelled()
        if written != before.st_size:
            raise RuntimeError(f"PDF-Quelldatei wurde während des Lesens geändert: {source.path}")
        yield snapshot


@contextmanager
def _pdf_archive(source: PdfSource):
    try:
        with open_zip_archive(source.archive) as archive:
            yield archive
    except zipfile.BadZipFile as exc:
        raise ValueError(f"ZIP-Archiv beschädigt: {_zip_pdf_origin(source)}: {exc}") from exc


@contextmanager
def materialized_pdf_source(source: PdfSource, *, snapshot_network: bool = False,
                            check_cancelled: Callable[[], None] | None = None) -> Iterator[Path]:
    """Yield a readable local PDF path; ZIP members use a cleaned-up disk file.

    No ZIP bytes are copied into a single in-memory ``bytes`` object. Using a
    closed temporary file is necessary for PyMuPDF on Windows. The archive and
    its original member are never modified. Cleanup also runs on failures.
    """
    check = check_cancelled or (lambda: None)
    check()
    if not source.archive:
        if snapshot_network and _network_pdf_path(Path(source.path)):
            with _network_pdf_snapshot(source, check) as snapshot:
                yield snapshot
        else:
            yield Path(source.path)
        return
    if source.member.endswith(("/", "\\")):
        raise ValueError(f"ZIP-Eintrag ist ein Verzeichnis: {_zip_pdf_origin(source)}")
    member_name = _validate_member(source.member)
    with _pdf_archive(source) as archive:
        check()
        try:
            info = select_zip_member(archive, source.member_reference or member_name)
        except KeyError as exc:
            raise FileNotFoundError(
                f"PDF-Datei im ZIP-Archiv nicht gefunden: {_zip_pdf_origin(source)}"
            ) from exc
        if info.is_dir():
            raise ValueError(f"ZIP-Eintrag ist ein Verzeichnis: {_zip_pdf_origin(source)}")
        _check_zip_pdf_ratio(info, source)
        with TemporaryDirectory(prefix="ReportFlow_ZIP_PDF_") as directory:
            directory_path = Path(directory)
            _check_zip_pdf_space(info.file_size, directory_path, source)
            temporary_pdf = directory_path / "document.pdf"
            try:
                with archive.open(info, "r") as member, temporary_pdf.open("wb") as output:
                    written = 0
                    next_space_check = ZIP_PDF_SPACE_CHECK_BYTES
                    while True:
                        check()
                        block = member.read(ZIP_PDF_CHUNK_BYTES)
                        if not block:
                            break
                        written += len(block)
                        if written > info.file_size:
                            raise ValueError(
                                f"ZIP-PDF enthält mehr Daten als angegeben: {_zip_pdf_origin(source)}"
                            )
                        output.write(block)
                        if written >= next_space_check:
                            _check_zip_pdf_space(max(0, info.file_size - written), directory_path, source)
                            next_space_check = written + ZIP_PDF_SPACE_CHECK_BYTES
            except ScenarioCancelled:
                raise
            except zipfile.BadZipFile as exc:
                raise ValueError(
                    f"ZIP-Archiv oder PDF-Eintrag beschädigt: {_zip_pdf_origin(source)}: {exc}"
                ) from exc
            except RuntimeError as exc:
                # E.g. a password-protected ZIP member; do not intercept
                # unrelated RuntimeErrors raised by the *consumer* below.
                raise ValueError(
                    f"ZIP-PDF konnte nicht gelesen werden: {_zip_pdf_origin(source)}: {exc}"
                ) from exc
            except OSError as exc:
                raise OSError(
                    f"Fehler beim Lesen oder temporären Speichern des ZIP-PDF "
                    f"({_zip_pdf_origin(source)}): {exc}"
                ) from exc
            if written != info.file_size:
                raise ValueError(f"ZIP-PDF unvollständig gelesen: {_zip_pdf_origin(source)}")
            check()
            yield temporary_pdf


@contextmanager
def open_pdf_source(source: PdfSource) -> Iterator[BinaryIO]:
    """Provide a seekable binary PDF stream; ZIP data is backed by a disk file."""
    with materialized_pdf_source(source) as local_path:
        with local_path.open("rb") as handle:
            yield handle
