from __future__ import annotations

import os
import shutil
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .diagnostics import log_ignored_exception


class ResourceConflictError(RuntimeError):
    def __init__(self, path: str, existing_owner: str, existing_label: str = "") -> None:
        self.path = str(path)
        self.existing_owner = str(existing_owner)
        self.existing_label = str(existing_label or existing_owner)
        super().__init__(f'Resource already reserved by "{self.existing_label}": {self.path}')


def normalize_resource_path(value: str | Path) -> str:
    raw = os.path.expandvars(os.path.expanduser(str(value)))
    absolute = os.path.abspath(raw)
    normalized = os.path.normpath(absolute)
    return os.path.normcase(normalized)


class OutputResourceRegistry:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._owners_by_path: dict[str, str] = {}
        self._paths_by_owner: dict[str, set[str]] = {}
        self._labels_by_owner: dict[str, str] = {}
        self._directory_paths: set[str] = set()

    def reserve(
        self,
        owner_id: str,
        paths: Iterable[str | Path],
        *,
        owner_label: str = "",
        directory_paths: Iterable[str | Path] = (),
    ) -> tuple[str, ...]:
        owner = str(owner_id).strip()
        if not owner:
            raise ValueError("owner_id is required")
        normalized = tuple(dict.fromkeys(normalize_resource_path(path) for path in paths if str(path).strip()))
        directories = {normalize_resource_path(path) for path in directory_paths}
        if not directories.issubset(set(normalized)):
            raise ValueError("directory_paths must be included in paths")
        with self._lock:
            for path in normalized:
                conflict = self.conflict_for(path, is_directory=path in directories, ignore_owner=owner)
                if conflict is not None:
                    other_path, existing_owner, label = conflict
                    raise ResourceConflictError(other_path, existing_owner, label)
            owned = self._paths_by_owner.setdefault(owner, set())
            self._labels_by_owner[owner] = str(owner_label or owner)
            for path in normalized:
                self._owners_by_path[path] = owner
                owned.add(path)
            self._directory_paths.update(directories)
        return normalized

    def conflict_for(
        self, path: str | Path, *, is_directory: bool = False, ignore_owner: str = "",
    ) -> tuple[str, str, str] | None:
        """Каталог защищает всё своё поддерево, а не только точное имя."""
        candidate = normalize_resource_path(path)
        key = candidate.casefold()
        with self._lock:
            for existing, owner in self._owners_by_path.items():
                if owner == ignore_owner:
                    continue
                other = existing.casefold()
                equal = key == other
                inside_existing = existing in self._directory_paths and key.startswith(other.rstrip(os.sep) + os.sep)
                contains_existing = is_directory and other.startswith(key.rstrip(os.sep) + os.sep)
                if equal or inside_existing or contains_existing:
                    return existing, owner, self._labels_by_owner.get(owner, owner)
        return None

    def release_owner(self, owner_id: str) -> None:
        owner = str(owner_id).strip()
        with self._lock:
            for path in self._paths_by_owner.pop(owner, set()):
                if self._owners_by_path.get(path) == owner:
                    self._owners_by_path.pop(path, None)
                    self._directory_paths.discard(path)
            self._labels_by_owner.pop(owner, None)

    def owner_of(self, path: str | Path) -> str:
        with self._lock:
            return self._owners_by_path.get(normalize_resource_path(path), "")

    def owner_label_of(self, path: str | Path) -> str:
        with self._lock:
            owner = self._owners_by_path.get(normalize_resource_path(path), "")
            return self._labels_by_owner.get(owner, owner)

    def paths_for_owner(self, owner_id: str) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._paths_by_owner.get(str(owner_id).strip(), set())))

    @contextmanager
    def claim(
        self,
        owner_id: str,
        paths: Iterable[str | Path],
        *,
        owner_label: str = "",
    ) -> Iterator[tuple[str, ...]]:
        reserved = self.reserve(owner_id, paths, owner_label=owner_label)
        try:
            yield reserved
        finally:
            self.release_owner(owner_id)


GLOBAL_OUTPUT_RESOURCE_REGISTRY = OutputResourceRegistry()


@dataclass
class RunResourceScope:

    owner_id: str
    closers: list[Callable[[], None]] = field(default_factory=list)
    temporary_paths: list[Path] = field(default_factory=list)
    _closed: bool = False

    def add_closer(self, closer: Callable[[], None]) -> None:
        if self._closed:
            raise RuntimeError("resource scope is already closed")
        self.closers.append(closer)

    def add_temporary_path(self, path: str | Path) -> None:
        if self._closed:
            raise RuntimeError("resource scope is already closed")
        candidate = Path(path)
        if candidate not in self.temporary_paths:
            self.temporary_paths.append(candidate)

    def close(self, *, delete_temporary: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        for closer in reversed(self.closers):
            try:
                closer()
            except Exception as exc:
                log_ignored_exception("Ressource konnte nicht geschlossen werden", exc)
        if delete_temporary:
            for path in reversed(self.temporary_paths):
                try:
                    if path.is_dir():
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        path.unlink(missing_ok=True)
                except OSError as exc:
                    log_ignored_exception(f"Temporäre Ressource konnte nicht gelöscht werden: {path}", exc)

    def __enter__(self) -> "RunResourceScope":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
