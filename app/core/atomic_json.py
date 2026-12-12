from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from .diagnostics import log_ignored_exception

_REPLACE_RETRIES = 8
_RETRIABLE_WINERRORS = {5, 32, 33}


def _replace_with_retry(source: Path, destination: Path) -> None:
    last_error: PermissionError | None = None
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror not in (None, *_RETRIABLE_WINERRORS):
                raise
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    if last_error is not None:
        raise last_error


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(str(path), os.O_RDONLY)
    except (AttributeError, OSError):
        return
    try:
        os.fsync(descriptor)
    except OSError as exc:
        # Windows does not guarantee fsync support for directory handles.
        log_ignored_exception(f"JSON-Verzeichnis konnte nicht synchronisiert werden: {path}", exc)
    finally:
        os.close(descriptor)


def _write_payload_file(path: Path, payload: Any) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def atomic_write_json(
    path: str | os.PathLike[str],
    payload: Any,
    *,
    backup: bool = True,
) -> None:
    """Write JSON through a sibling temporary file and atomic replacement.

    When backup is enabled, ``.bak`` is refreshed *after* the primary replacement
    from the newly committed file.  The backup therefore contains the latest known
    good payload instead of lagging one save behind; the atomic primary replacement
    itself already preserves the previous primary if replacement fails.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    backup_path = destination.with_suffix(destination.suffix + ".bak")

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=destination.name + ".",
        suffix=".tmp",
        dir=str(destination.parent),
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    backup_temporary: Path | None = None
    try:
        _write_payload_file(temporary, payload)
        _replace_with_retry(temporary, destination)
        _fsync_directory(destination.parent)

        if backup:
            backup_descriptor, backup_name = tempfile.mkstemp(
                prefix=backup_path.name + ".",
                suffix=".tmp",
                dir=str(destination.parent),
            )
            backup_temporary = Path(backup_name)
            try:
                with destination.open("rb") as source, os.fdopen(backup_descriptor, "wb") as target:
                    while True:
                        block = source.read(1024 * 1024)
                        if not block:
                            break
                        target.write(block)
                    target.flush()
                    os.fsync(target.fileno())
            except Exception:
                try:
                    os.close(backup_descriptor)
                except OSError as close_exc:
                    log_ignored_exception("Temporärer JSON-Sicherungsdeskriptor konnte nicht geschlossen werden", close_exc)
                raise
            _replace_with_retry(backup_temporary, backup_path)
            backup_temporary = None
            _fsync_directory(destination.parent)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError as exc:
            log_ignored_exception(f"Temporäre JSON-Datei konnte nicht gelöscht werden: {temporary}", exc)
        if backup_temporary is not None:
            try:
                backup_temporary.unlink(missing_ok=True)
            except OSError as exc:
                log_ignored_exception(f"Temporäre JSON-Sicherung konnte nicht gelöscht werden: {backup_temporary}", exc)


def load_json_with_backup(
    path: str | os.PathLike[str],
    *,
    expected_type: type | tuple[type, ...] | None = None,
) -> Any:
    """Read primary JSON, fall back to .bak, and restore a valid backup."""
    destination = Path(path)
    backup_path = destination.with_suffix(destination.suffix + ".bak")
    errors: list[str] = []

    for candidate in (destination, backup_path):
        try:
            with candidate.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
            if expected_type is not None and not isinstance(payload, expected_type):
                expected_name = getattr(expected_type, "__name__", str(expected_type))
                raise TypeError(f"JSON-Wurzel muss {expected_name} sein")
            if candidate == backup_path:
                atomic_write_json(destination, payload, backup=False)
            return payload
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
            errors.append(f"{candidate}: {exc}")

    raise ValueError(
        "JSON-Datei und Sicherung konnten nicht gelesen werden: " + " | ".join(errors)
    )
