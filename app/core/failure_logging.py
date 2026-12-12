"""Best-effort durable diagnostics for preflight/worker failures.

Regular per-run logging is preferable. These helpers cover failures before
RunTableStore/log initialization and preflight errors which never create a run.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import uuid4
from typing import Iterable

from .diagnostics import log_ignored_exception


def _safe_filename_part(value: str) -> str:
    return "".join(ch for ch in str(value or "") if ch.isalnum() or ch in "_-.")[:110] or uuid4().hex[:12]


def write_failure_log(logs_directory: Path, prefix: str, lines: Iterable[str]) -> Path | None:
    """Write diagnostic text without escalating a handled error into a crash."""
    try:
        directory = Path(logs_directory)
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"{_safe_filename_part(prefix)}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_error.log"
        destination = directory / filename
        destination.write_text("\n".join(str(line) for line in lines) + "\n", encoding="utf-8")
        return destination
    except (OSError, ValueError) as exc:
        log_ignored_exception("Fehlerprotokoll konnte nicht gespeichert werden", exc)
        return None
