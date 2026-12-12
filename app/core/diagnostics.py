from __future__ import annotations

import logging

from ..app_log_paths import application_log_directory
from datetime import datetime
from pathlib import Path

LOGGER = logging.getLogger("reportflow")


def diagnostic_log_path() -> Path:
    return application_log_directory() / "diagnostics.log"


def log_ignored_exception(context: str, exc: BaseException) -> None:
    message = f"{context}: {type(exc).__name__}: {exc}"
    LOGGER.warning(message, exc_info=(type(exc), exc, exc.__traceback__))
    path = diagnostic_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"[{timestamp}] {message}\n")
    except OSError:
        return
