from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path


_RUN_ID = re.compile(r"run_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}")
_PREVIEW_ID = re.compile(r"preview_[0-9]{8}_[0-9]{6}_[0-9a-f]{6}")
_FINISHED_STATUSES = {"success", "warning", "error", "cancelled"}
_PIPELINE_NAME = "pipeline.sqlite"
_SIDECARS = tuple(f"{_PIPELINE_NAME}-{suffix}" for suffix in ("wal", "shm", "journal"))


@dataclass(frozen=True)
class StorageUsage:
    tables: int = 0
    results: int = 0
    other: int = 0
    reclaimable: int = 0
    preview_reclaimable: int = 0

    @property
    def total(self) -> int:
        return self.tables + self.results + self.other


@dataclass(frozen=True)
class CleanupResult:
    removed_bytes: int
    removed_count: int
    failed: tuple[str, ...] = ()


def _is_redirect(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def validate_storage_root(root: Path) -> Path:
    """Keep maintenance local and reject directory aliases before traversal."""
    root = Path(os.path.abspath(root))
    if str(root).startswith(("\\\\", "//")):
        raise OSError("Der Datenordner liegt auf einem Netzlaufwerk")
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) == 4:  # DRIVE_REMOTE
            raise OSError("Der Datenordner liegt auf einem Netzlaufwerk")
    for directory in (*reversed(root.parents), root):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or _is_redirect(info):
            raise OSError(f"Der Datenordner ist kein lokales Verzeichnis: {directory}")
    return root


def _is_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISDIR(info.st_mode) and not _is_redirect(info)


def iter_storage_files(
    root: Path,
    *,
    excluded_dirs: Callable[[Path], bool] | None = None,
    check_cancel: Callable[[], None] | None = None,
) -> Iterator[tuple[Path, os.stat_result]]:
    """Yield regular local files without following links or junctions."""
    root = validate_storage_root(root)
    pending = [root]
    while pending:
        directory = pending.pop()
        if not _is_directory(directory):
            continue
        with os.scandir(directory) as entries:
            for entry in entries:
                if check_cancel is not None:
                    check_cancel()
                info = entry.stat(follow_symlinks=False)
                if _is_redirect(info):
                    continue
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    if excluded_dirs is None or not excluded_dirs(path):
                        pending.append(path)
                elif stat.S_ISREG(info.st_mode):
                    yield path, info


def storage_category(relative_path: Path) -> str:
    parts = relative_path.parts
    if len(parts) >= 4 and parts[0] == "scenarios":
        if parts[2] == "cache":
            return "tables"
        if parts[2] == "results":
            return "results"
    return "other"


def _run_records(directory: Path) -> dict[str, Path]:
    records: dict[str, Path] = {}
    for path in directory.iterdir():
        if path.name.endswith(".json.bak"):
            run_id = path.name[:-9]
        elif path.suffix == ".json":
            run_id = path.stem
        else:
            continue
        if not _RUN_ID.fullmatch(run_id):
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and not _is_redirect(info):
            if path.suffix == ".json" or run_id not in records:
                records[run_id] = path
    return records


def _finished_run(path: Path, scenario_id: str) -> bool:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or _is_redirect(info):
            return False
        with path.open(encoding="utf-8-sig") as handle:
            record = json.load(handle)
    except (FileNotFoundError, ValueError):
        return False
    if not isinstance(record, dict):
        return False
    status, finished_at = record.get("status"), record.get("finished_at")
    return (record.get("id") == path.name.split(".", 1)[0]
            and record.get("scenario_id") == scenario_id
            and isinstance(status, str) and status in _FINISHED_STATUSES
            and isinstance(finished_at, str) and bool(finished_at))


def _pipeline_info(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or _is_redirect(info) or info.st_nlink != 1:
        return None
    for name in _SIDECARS:
        try:
            (path.parent / name).lstat()
        except FileNotFoundError:
            continue
        return None
    return info


def _scenario_caches(
    root: Path, check_cancel: Callable[[], None] | None,
) -> Iterator[tuple[Path, Path]]:
    scenarios = root / "scenarios"
    if not _is_directory(scenarios):
        return
    for scenario in scenarios.iterdir():
        if check_cancel is not None:
            check_cancel()
        cache = scenario / "cache"
        if _is_directory(scenario) and _is_directory(cache):
            yield scenario, cache


def _unprotected_pipeline(directory: Path, protected: set[Path]) -> tuple[Path, os.stat_result] | None:
    database = directory / _PIPELINE_NAME
    if not _is_directory(directory) or any(
        database.is_relative_to(path) or path.is_relative_to(directory) for path in protected
    ):
        return None
    info = _pipeline_info(database)
    return (database, info) if info is not None else None


def _obsolete_pipelines(
    root: Path, protected: set[Path], check_cancel: Callable[[], None] | None,
) -> Iterator[tuple[Path, os.stat_result, Path]]:
    for scenario, cache in _scenario_caches(root, check_cancel):
        runs = scenario / "runs"
        if not _is_directory(runs):
            continue
        records = _run_records(runs)
        if len(records) < 2:
            continue
        # Random suffixes have no chronological meaning. Retain all caches
        # tied for the newest timestamp, and defer when that run isn't closed.
        newest_stamp = max(run_id[:19] for run_id in records)
        newest = tuple(path for run_id, path in records.items() if run_id[:19] == newest_stamp)
        if not all(_finished_run(path, scenario.name) for path in newest):
            continue
        for directory in cache.iterdir():
            if check_cancel is not None:
                check_cancel()
            run_id = directory.name
            if run_id not in records or run_id[:19] >= newest_stamp:
                continue
            pipeline = _unprotected_pipeline(directory, protected)
            if pipeline is not None and _finished_run(records[run_id], scenario.name):
                database, info = pipeline
                yield database, info, newest[0]


def _unused_preview_pipelines(
    root: Path, protected: set[Path], check_cancel: Callable[[], None] | None,
) -> Iterator[tuple[Path, os.stat_result, None]]:
    for _, cache in _scenario_caches(root, check_cancel):
        for directory in cache.iterdir():
            if check_cancel is not None:
                check_cancel()
            if _PREVIEW_ID.fullmatch(directory.name):
                pipeline = _unprotected_pipeline(directory, protected)
                if pipeline is not None:
                    database, info = pipeline
                    yield database, info, None


def scan_storage(
    data_dir: Path, *, protected_caches: Iterable[Path] = (),
    check_cancel: Callable[[], None] | None = None,
) -> StorageUsage:
    root = validate_storage_root(data_dir)
    counts = {"tables": 0, "results": 0, "other": 0}
    for path, info in iter_storage_files(root, check_cancel=check_cancel):
        counts[storage_category(path.relative_to(root))] += info.st_size
    protected = {Path(os.path.abspath(path)) for path in protected_caches}
    return StorageUsage(
        **counts,
        reclaimable=sum(info.st_size for _, info, _ in _obsolete_pipelines(root, protected, check_cancel)),
        preview_reclaimable=sum(info.st_size for _, info, _ in _unused_preview_pipelines(root, protected, check_cancel)),
    )


def _clean_pipelines(
    candidates: Iterable[tuple[Path, os.stat_result, Path | None]],
    check_cancel: Callable[[], None] | None,
) -> CleanupResult:
    plan = list(candidates)
    removed_bytes = removed_count = 0
    failed = []
    for database, before, newer_record in plan:
        if check_cancel is not None:
            check_cancel()
        try:
            validate_storage_root(database.parent)
            if newer_record is not None:
                validate_storage_root(newer_record.parent)
                if not _finished_run(newer_record, database.parents[2].name):
                    continue
            if _pipeline_info(database) != before:
                continue
            database.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            failed.append(str(exc))
        else:
            removed_bytes += before.st_size
            removed_count += 1
    return CleanupResult(removed_bytes, removed_count, tuple(failed))


def clean_storage(
    data_dir: Path, *, protected_caches: Iterable[Path] = (),
    check_cancel: Callable[[], None] | None = None,
) -> CleanupResult:
    root = validate_storage_root(data_dir)
    protected = {Path(os.path.abspath(path)) for path in protected_caches}
    return _clean_pipelines(_obsolete_pipelines(root, protected, check_cancel), check_cancel)


def clean_preview_cache(
    data_dir: Path, *, protected_caches: Iterable[Path] = (),
    check_cancel: Callable[[], None] | None = None,
) -> CleanupResult:
    root = validate_storage_root(data_dir)
    protected = {Path(os.path.abspath(path)) for path in protected_caches}
    return _clean_pipelines(_unused_preview_pipelines(root, protected, check_cancel), check_cancel)
