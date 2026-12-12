from __future__ import annotations

from pathlib import Path
from typing import Any

from .core.atomic_json import atomic_write_json, load_json_with_backup


class JsonStore:
    """Compatibility facade for the single atomic JSON storage implementation."""

    @staticmethod
    def read(path: Path, default: Any = None) -> Any:
        path = Path(path)
        backup_path = path.with_suffix(path.suffix + ".bak")
        if not path.exists() and not backup_path.exists():
            return default
        return load_json_with_backup(path)

    @staticmethod
    def write_atomic(path: Path, data: Any, *, backup: bool = True) -> None:
        atomic_write_json(path, data, backup=backup)
