"""Non-destructive checks before removing a ReportFlow scenario on Windows.

Unlike opening an Excel workbook for reading, requesting DELETE access detects
Windows sharing locks without modifying the workbook or taking its ownership.
No user files are modified during this check.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable


class ScenarioDeletionBlocked(OSError):
    """An open or inaccessible file prevents *starting* scenario deletion."""

    def __init__(self, path: Path, reason: OSError):
        self.path = Path(path)
        self.reason = reason
        super().__init__(f"Datei kann momentan nicht gelöscht werden: {self.path}: {reason}")


def _require_delete_access(path: Path, *, directory: bool) -> None:
    """Open a temporary Windows handle with DELETE rights, changing nothing."""
    if os.name != "nt":
        return  # Actual filesystem errors are still caught at deletion time.

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    # DELETE is incompatible with an Excel/other handle that denied FILE_SHARE_DELETE.
    # FILE_SHARE_READ/WRITE/DELETE here only control sharing on *our* temporary handle.
    delete_access = 0x00010000
    read_attributes = 0x00000080
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    backup_semantics = 0x02000000  # Valid for files; required for directories.
    open_reparse_point = 0x00200000
    flags = backup_semantics | open_reparse_point
    handle = create_file(str(path), delete_access | read_attributes, share_all,
                         None, open_existing, flags, None)
    invalid_handle = ctypes.c_void_p(-1).value
    if handle is None or handle == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # Read-only Windows files must be writable at the filesystem level
        # before they can be deleted, even if their share mode permits DELETE.
        if not directory:
            import stat
            if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
                raise PermissionError(f"Schreibgeschützte Datei: {path}")
    finally:
        close_handle(handle)


def ensure_scenario_deletable(directories: Iterable[Path]) -> None:
    """Fail before deleting anything if any scenario-owned item is unavailable."""
    for root in (Path(item) for item in directories):
        if not root.exists() and not root.is_symlink():
            continue
        try:
            _require_delete_access(root, directory=root.is_dir() and not root.is_symlink())
        except OSError as exc:
            raise ScenarioDeletionBlocked(root, exc) from exc
        if not root.is_dir() or root.is_symlink():
            continue

        def on_walk_error(exc: OSError) -> None:
            raise ScenarioDeletionBlocked(Path(exc.filename or root), exc) from exc

        for parent, folder_names, file_names in os.walk(root, followlinks=False, onerror=on_walk_error):
            for name in folder_names:
                path = Path(parent) / name
                try:
                    _require_delete_access(path, directory=not path.is_symlink())
                except OSError as exc:
                    raise ScenarioDeletionBlocked(path, exc) from exc
            for name in file_names:
                path = Path(parent) / name
                try:
                    _require_delete_access(path, directory=False)
                except OSError as exc:
                    raise ScenarioDeletionBlocked(path, exc) from exc
