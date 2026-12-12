"""Bounded read-only ZIP handles owned by one operation or worker lifetime."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Iterator
import zipfile


@dataclass
class _Archive:
    path: Path
    fingerprint: tuple[int, int]
    handle: zipfile.ZipFile
    borrowers: int = 0


class ZipArchiveSession:
    """Cache directory metadata, never member payloads; do not share across threads.

    A handle remains open until eviction or operation exit. Every borrow checks
    the original file identity: changing an archive must stop the operation,
    rather than silently combine entries from old and new archive versions.
    """

    def __init__(self, max_open: int = 4) -> None:
        self.max_open = max(1, int(max_open))
        self._archives: OrderedDict[str, _Archive] = OrderedDict()
        self._fingerprints: dict[str, tuple[int, int]] = {}
        self._closed = False

    @staticmethod
    def _identity(path: str | Path, fingerprint: tuple[int, int] | None = None) -> tuple[str, Path, tuple[int, int]]:
        file = Path(os.path.abspath(os.fspath(path)))
        if fingerprint is None:
            info = file.stat()
            fingerprint = (info.st_size, info.st_mtime_ns)
        return os.path.normcase(str(file)), file, fingerprint

    @contextmanager
    def open(self, path: str | Path, *, fingerprint: tuple[int, int] | None = None) -> Iterator[zipfile.ZipFile]:
        if self._closed:
            raise RuntimeError("ZIP-Sitzung wurde bereits geschlossen")
        # A supervised reader may already have just stat'ed the source while
        # registering it. Reuse that fresh result instead of a second SMB stat.
        key, file, fingerprint = self._identity(path, fingerprint)
        original = self._fingerprints.get(key)
        if original is not None and original != fingerprint:
            raise RuntimeError(f"ZIP-Archiv wurde während der Verarbeitung geändert: {file}")
        entry = self._archives.get(key)
        if entry is None:
            while len(self._archives) >= self.max_open:
                evictable = next((key for key, item in self._archives.items() if not item.borrowers), None)
                if evictable is None:
                    raise RuntimeError("Zu viele gleichzeitig geöffnete ZIP-Datenströme")
                self._archives.pop(evictable).handle.close()
            handle = zipfile.ZipFile(file, "r")
            entry = _Archive(file, fingerprint, handle)
            self._archives[key] = entry
            self._fingerprints.setdefault(key, fingerprint)
        self._archives.move_to_end(key)
        entry.borrowers += 1
        try:
            yield entry.handle
        finally:
            entry.borrowers -= 1

    def close(self) -> None:
        self._closed = True
        failure: BaseException | None = None
        try:
            while self._archives:
                _key, entry = self._archives.popitem(last=False)
                try:
                    entry.handle.close()
                except BaseException as exc:
                    if failure is None:
                        failure = exc
        finally:
            self._fingerprints.clear()
        if failure is not None:
            raise failure

    def __enter__(self) -> "ZipArchiveSession":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


_CURRENT: ContextVar[ZipArchiveSession | None] = ContextVar("reportflow_zip_session", default=None)


@contextmanager
def scoped_zip_session(max_open: int = 4) -> Iterator[ZipArchiveSession]:
    """Reuse a nested operation's session, and close only the owning scope."""
    current = _CURRENT.get()
    if current is not None:
        yield current
        return
    with ZipArchiveSession(max_open) as session:
        token = _CURRENT.set(session)
        try:
            yield session
        finally:
            _CURRENT.reset(token)


@contextmanager
def open_zip_archive(path: str | Path) -> Iterator[zipfile.ZipFile]:
    """Borrow the operation's archive, or own a short standalone session."""
    current = _CURRENT.get()
    if current is not None:
        with current.open(path) as archive:
            yield archive
    else:
        with ZipArchiveSession(1) as session, session.open(path) as archive:
            yield archive
