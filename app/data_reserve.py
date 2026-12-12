"""Create a standalone ZIP snapshot of ReportFlow's local data directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .core.diagnostics import log_ignored_exception
from .storage_maintenance import iter_storage_files, validate_storage_root


RESERVE_FILENAME = "ReportFlow_Data_Reserve.zip"
RESERVE_SETTINGS_FILENAME = ".reportflow-reserve.json"
_RESERVE_STEM = Path(RESERVE_FILENAME).stem
_DATED_RESERVE = re.compile(
    rf"{re.escape(_RESERVE_STEM)}_(\d{{4}}-\d{{2}}-\d{{2}}_\d{{2}}-\d{{2}}-\d{{2}})(?:_([1-9]\d*))?\.zip",
    re.IGNORECASE,
)
_BLOCK_SIZE = 1024 * 1024
_COMPRESSION_LEVEL = 3
_RESERVE_FORMAT = "ReportFlow Data Reserve 1"
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_EXCEL_TEMP = re.compile(r"^\..+\.[0-9a-f]{32}\.tmp\.xlsx$")


def default_reserve_directory() -> Path:
    if os.name != "nt":
        return Path(tempfile.gettempdir())
    windows = os.environ.get("SystemRoot") or os.environ.get("WINDIR", "")
    drive = Path(windows).drive or os.environ.get("SystemDrive", "")
    if re.fullmatch(r"[A-Za-z]:", drive) is None:
        raise OSError("Windows-Systemlaufwerk konnte nicht ermittelt werden")
    return Path(f"{drive}/Temp")


class ReserveCancelled(RuntimeError):
    """The staged backup was cancelled before publishing it."""


@dataclass(frozen=True)
class DataReserve:
    path: Path
    file_count: int
    archive_bytes: int
    source_bytes: int
    updated: bool = True


def _is_link(metadata: os.stat_result) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & _REPARSE_POINT
    )


def _file_stamp(metadata: os.stat_result) -> tuple[int, int, int]:
    return metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns


def _scenario_section(relative: Path) -> str:
    parts = relative.parts
    return parts[2].casefold() if len(parts) >= 3 and parts[0].casefold() == "scenarios" else ""


def _selected_files(
    root: Path, *, include_results: bool, include_tables: bool, check_cancel: Callable[[], None],
) -> dict[Path, tuple[int, int, int]]:
    def exclude_directory(directory: Path) -> bool:
        relative = directory.relative_to(root)
        section = _scenario_section(relative)
        if section == "results":
            return not include_results or directory.name.startswith(".rf_csv_export_")
        if section == "cache":
            if not include_tables:
                return True
            return len(relative.parts) == 4 and directory.name.startswith("preview_")
        return False

    files = {}
    for path, metadata in iter_storage_files(root, excluded_dirs=exclude_directory, check_cancel=check_cancel):
        relative = path.relative_to(root)
        name = relative.name.casefold()
        if len(relative.parts) == 1 and name in {RESERVE_SETTINGS_FILENAME, RESERVE_SETTINGS_FILENAME + ".bak"}:
            continue
        if name == ".write_test" or name.startswith(".write_test_"):
            continue
        if name.endswith((".tmp", ".lock")) or _EXCEL_TEMP.fullmatch(name):
            continue
        if _scenario_section(relative) == "cache":
            if name in {"pipeline.sqlite-wal", "pipeline.sqlite-journal", "pipeline.sqlite-shm"}:
                raise OSError(f"Zwischentabellen werden noch verwendet oder sind nicht geschlossen: {relative.parent}")
            if name != "pipeline.sqlite":
                continue
        files[relative] = _file_stamp(metadata)
    return dict(sorted(files.items()))


def _checked_stat(root: Path, relative: Path) -> os.stat_result:
    # Revalidate parents before opening a file from the inventory. An entry can
    # be replaced between enumeration and reading, including by a junction.
    directory = root
    for part in ("", *relative.parts[:-1]):
        directory = directory / part
        metadata = directory.lstat()
        if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise OSError(f"Datenordner hat sich während der Sicherung geändert: {relative.parent}")
    metadata = (root / relative).lstat()
    if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode):
        raise OSError(f"Datei hat sich während der Sicherung geändert: {relative}")
    return metadata


def _archive_name(relative: Path) -> str:
    return (Path("data") / relative).as_posix()


def _zip_member(relative: Path, metadata: os.stat_result) -> zipfile.ZipInfo:
    # The ZIP date field only represents years 1980 through 2107.
    date = time.localtime(min(max(0, metadata.st_mtime), 4354819199))[:6]
    if date[0] < 1980:
        date = (1980, 1, 1, 0, 0, 0)
    if date[0] > 2107:
        date = (2107, 12, 31, 23, 59, 58)
    member = zipfile.ZipInfo(_archive_name(relative), date)
    member.compress_type = zipfile.ZIP_DEFLATED
    member.compress_level = _COMPRESSION_LEVEL
    member.file_size = metadata.st_size
    member.external_attr = (metadata.st_mode & 0xFFFF) << 16
    return member


def _copy_member(
    archive: zipfile.ZipFile, root: Path, relative: Path, stamp: tuple[int, int, int],
    check_cancel: Callable[[], None],
) -> None:
    path = root / relative
    before = _checked_stat(root, relative)
    if _file_stamp(before) != stamp:
        raise OSError(f"Datei hat sich während der Sicherung geändert: {relative}")
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        # Windows fstat can report a different ctime than the path stat for
        # the same file. Check identity plus size/mtime on the open handle.
        if not os.path.samestat(before, opened) or _file_stamp(opened)[:2] != stamp[:2]:
            raise OSError(f"Datei hat sich während der Sicherung geändert: {relative}")
        member = _zip_member(relative, before)
        with archive.open(member, "w", force_zip64=stamp[0] >= zipfile.ZIP64_LIMIT) as target:
            for block in iter(lambda: source.read(_BLOCK_SIZE), b""):
                check_cancel()
                target.write(block)
        if _file_stamp(os.fstat(source.fileno()))[:2] != stamp[:2]:
            raise OSError(f"Datei hat sich während der Sicherung geändert: {relative}")


def _verify_archive(
    archive: zipfile.ZipFile, files: dict[Path, tuple[int, int, int]], check_cancel: Callable[[], None],
) -> None:
    expected = [(_archive_name(relative), stamp[0]) for relative, stamp in files.items()]
    if [(entry.filename, entry.file_size) for entry in archive.infolist()] != expected:
        raise zipfile.BadZipFile("Inhaltsprüfung der Datensicherung fehlgeschlagen")
    _verify_zip_entries(archive, check_cancel)


def _verify_zip_entries(archive: zipfile.ZipFile, check_cancel: Callable[[], None]) -> None:
    for entry in archive.infolist():
        check_cancel()
        with archive.open(entry) as member:
            # Reading each entry to EOF also validates the ZIP CRC.
            while member.read(_BLOCK_SIZE):
                check_cancel()


def _reserve_header(
    root: Path, files: dict[Path, tuple[int, int, int]], *, include_results: bool, include_tables: bool,
) -> dict[str, object]:
    inventory = hashlib.sha256()
    for path, stamp in files.items():
        inventory.update(json.dumps((path.as_posix(), stamp)).encode("ascii") + b"\n")
    return {
        "format": _RESERVE_FORMAT,
        "source": hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest(),
        "include_results": include_results,
        "include_tables": include_tables,
        "inventory": inventory.hexdigest(),
    }


def _reserve_is_unchanged(
    target: Path, header: dict[str, object], files: dict[Path, tuple[int, int, int]],
    check_cancel: Callable[[], None],
) -> bool:
    try:
        with zipfile.ZipFile(target) as previous:
            try:
                saved = json.loads(previous.comment)
            except (UnicodeDecodeError, json.JSONDecodeError):
                saved = None
            if (
                not isinstance(saved, dict)
                or saved.get("format") != _RESERVE_FORMAT
                or saved.get("source") != header["source"]
            ):
                raise ValueError("Das vorhandene ZIP-Archiv gehört nicht zu diesem Datenordner")
            if any(saved.get(key) != header[key] for key in ("include_results", "include_tables")):
                raise ValueError("Das vorhandene ZIP-Archiv wurde mit einer anderen Datenauswahl erstellt")
            if saved != header:
                return False
            try:
                _verify_archive(previous, files, check_cancel)
            except (zipfile.BadZipFile, EOFError, zlib.error):
                # The source is known. Recover the defective ZIP only when
                # the newly created archive has passed the full validation.
                return False
    except zipfile.BadZipFile as exc:
        raise ValueError("Das vorhandene ZIP-Archiv kann nicht als Datensicherung erkannt werden") from exc
    return True


def _require_same_archive(target: Path, previous: os.stat_result) -> None:
    current = target.lstat()
    if not os.path.samestat(previous, current) or _file_stamp(previous) != _file_stamp(current):
        raise OSError("Die vorhandene Datensicherung hat sich während der Sicherung geändert")


def _publish_reserve(
    staged: Path, target: Path, previous: os.stat_result | None, *, protect_target: bool,
) -> None:
    if not protect_target:
        os.replace(staged, target)
        return
    if previous is None:
        # An archive created by another workspace since the initial check
        # must not be replaced, even if both backups started with no target.
        if os.name == "nt":
            os.rename(staged, target)
        else:
            os.link(staged, target)
        return
    _require_same_archive(target, previous)
    os.replace(staged, target)


@contextmanager
def _staged_archive(
    target: Path, root: Path, files: dict[Path, tuple[int, int, int]], header: dict[str, object],
    check_cancel: Callable[[], None],
) -> Iterator[tuple[Path, int]]:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    staged = Path(name)
    try:
        with os.fdopen(descriptor, "w+b") as stream:
            with zipfile.ZipFile(stream, "w") as archive:
                archive.comment = json.dumps(header).encode("ascii")
                for relative, stamp in files.items():
                    check_cancel()
                    _copy_member(archive, root, relative, stamp, check_cancel)
            stream.flush()
            os.fsync(stream.fileno())
            with zipfile.ZipFile(stream) as archive:
                _verify_archive(archive, files, check_cancel)
            archive_bytes = os.fstat(stream.fileno()).st_size
        yield staged, archive_bytes
    finally:
        try:
            staged.unlink(missing_ok=True)
        except OSError as exc:
            log_ignored_exception(f"Temporäre Datensicherung konnte nicht gelöscht werden: {staged}", exc)


def create_data_reserve(
    data_dir: Path,
    destination: Path,
    *,
    include_results: bool = True,
    include_tables: bool = False,
    cancelled: Callable[[], bool] | None = None,
    skip_unchanged: bool = False,
) -> DataReserve:
    """Write a verified data/ snapshot and replace the target only on success."""
    def check_cancel() -> None:
        if cancelled is not None and cancelled():
            raise ReserveCancelled("Datensicherung abgebrochen")

    check_cancel()
    root = validate_storage_root(data_dir)
    target = Path(destination).absolute()
    if target.suffix.casefold() != ".zip":
        raise ValueError("Die Datensicherung benötigt eine ZIP-Datei als Ziel")
    # Resolve parent aliases so a path through a link into data cannot evade
    # this check. Keep the selected filename rather than following a file link.
    target = target.parent.resolve() / target.name
    if target.is_relative_to(root):
        raise ValueError("Die Datensicherung außerhalb des Datenordners speichern")
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        target_stat = None
    else:
        if _is_link(target_stat) or not stat.S_ISREG(target_stat.st_mode):
            raise ValueError("Das Ziel der Datensicherung muss eine normale Datei sein")

    selection = dict(include_results=include_results, include_tables=include_tables, check_cancel=check_cancel)
    files = _selected_files(root, **selection)
    if not files:
        if skip_unchanged:
            return DataReserve(target, 0, 0, 0, updated=False)
        raise ValueError("Keine Daten für die Sicherung vorhanden")
    source_bytes = sum(stamp[0] for stamp in files.values())
    header = _reserve_header(root, files, include_results=include_results, include_tables=include_tables)
    if skip_unchanged and target_stat is not None and _reserve_is_unchanged(target, header, files, check_cancel):
        if files != _selected_files(root, **selection):
            raise OSError("Daten haben sich während der Sicherung geändert")
        check_cancel()
        _require_same_archive(target, target_stat)
        return DataReserve(target, len(files), target_stat.st_size, source_bytes, updated=False)

    with _staged_archive(target, root, files, header, check_cancel) as (staged, archive_bytes):
        if files != _selected_files(root, **selection):
            raise OSError("Daten haben sich während der Sicherung geändert")
        check_cancel()
        _publish_reserve(staged, target, target_stat, protect_target=skip_unchanged)
    return DataReserve(target, len(files), archive_bytes, source_bytes)


def _dated_candidates(
    directory: Path, check_cancel: Callable[[], None],
) -> Iterator[tuple[Path, os.stat_result]]:
    try:
        entries = directory.iterdir()
        candidates = []
        for path in entries:
            check_cancel()
            match = _DATED_RESERVE.fullmatch(path.name)
            if match is None:
                continue
            try:
                metadata = path.lstat()
            except OSError:
                continue
            if not _is_link(metadata) and stat.S_ISREG(metadata.st_mode):
                candidates.append((metadata.st_mtime_ns, match[1], int(match[2] or "0"), path, metadata))
    except FileNotFoundError:
        return
    # Use modification time to disambiguate copies during a repeated local hour.
    for _, _, _, path, metadata in sorted(candidates, reverse=True):
        yield path, metadata


def _inspect_dated_reserve(
    path: Path, metadata: os.stat_result, header: dict[str, object],
    files: dict[Path, tuple[int, int, int]], check_cancel: Callable[[], None],
) -> bool | None:
    """Return unchanged/changed for a valid matching archive, or None to ignore it."""
    try:
        with path.open("rb") as stream:
            if not os.path.samestat(metadata, os.fstat(stream.fileno())):
                return None
            with zipfile.ZipFile(stream) as archive:
                saved = json.loads(archive.comment)
                if not isinstance(saved, dict) or saved.keys() != header.keys():
                    return None
                if any(saved[key] != header[key] for key in header if key != "inventory"):
                    return None
                if not isinstance(saved["inventory"], str) or re.fullmatch(r"[0-9a-f]{64}", saved["inventory"]) is None:
                    return None
                unchanged = saved["inventory"] == header["inventory"]
                if unchanged:
                    _verify_archive(archive, files, check_cancel)
                else:
                    names = archive.namelist()
                    if not names or len(set(names)) != len(names) or any(
                        not name.startswith("data/") or any(part in {"", ".", ".."} for part in name.split("/"))
                        for name in names
                    ):
                        return None
                    _verify_zip_entries(archive, check_cancel)
        _require_same_archive(path, metadata)
    except ReserveCancelled:
        raise
    except (OSError, ValueError, zipfile.BadZipFile, EOFError, zlib.error, RuntimeError):
        return None
    return unchanged


def create_dated_data_reserve(
    data_dir: Path,
    directory: Path | None = None,
    *,
    include_results: bool = True,
    include_tables: bool = False,
    cancelled: Callable[[], bool] | None = None,
    skip_unchanged: bool = False,
) -> DataReserve:
    """Create a dated snapshot without overwriting any previous copies."""
    def check_cancel() -> None:
        if cancelled is not None and cancelled():
            raise ReserveCancelled("Datensicherung abgebrochen")

    check_cancel()
    root = validate_storage_root(data_dir)
    directory = (default_reserve_directory() if directory is None else Path(directory)).resolve()
    if directory.is_relative_to(root):
        raise ValueError("Die Datensicherung außerhalb des Datenordners speichern")
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    target = directory / f"{_RESERVE_STEM}_{stamp}.zip"
    selection = dict(include_results=include_results, include_tables=include_tables, check_cancel=check_cancel)
    files = _selected_files(root, **selection)
    if not files:
        if skip_unchanged:
            return DataReserve(target, 0, 0, 0, updated=False)
        raise ValueError("Keine Daten für die Sicherung vorhanden")
    source_bytes = sum(stamp[0] for stamp in files.values())
    header = _reserve_header(root, files, include_results=include_results, include_tables=include_tables)
    if skip_unchanged:
        for candidate, metadata in _dated_candidates(directory, check_cancel):
            unchanged = _inspect_dated_reserve(candidate, metadata, header, files, check_cancel)
            if unchanged is None:
                continue
            if not unchanged:
                break
            if files != _selected_files(root, **selection):
                raise OSError("Daten haben sich während der Sicherung geändert")
            check_cancel()
            return DataReserve(candidate, len(files), metadata.st_size, source_bytes, updated=False)

    with _staged_archive(target, root, files, header, check_cancel) as (staged, archive_bytes):
        if files != _selected_files(root, **selection):
            raise OSError("Daten haben sich während der Sicherung geändert")
        suffix = 0
        while True:
            check_cancel()
            try:
                _publish_reserve(staged, target, None, protect_target=True)
            except FileExistsError:
                suffix += 1
                target = directory / f"{_RESERVE_STEM}_{stamp}_{suffix}.zip"
            else:
                break
    return DataReserve(target, len(files), archive_bytes, source_bytes)


def create_automatic_data_reserve(
    data_dir: Path, directory: Path | None = None, *, cancelled: Callable[[], bool] | None = None,
) -> DataReserve:
    """Keep successive dated copies of changed local scenario data."""
    return create_dated_data_reserve(
        data_dir, directory, include_results=False, cancelled=cancelled, skip_unchanged=True,
    )
