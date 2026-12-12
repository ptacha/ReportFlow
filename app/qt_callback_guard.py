"""Capture uncaught exceptions in Qt callbacks during release GUI checks.

Qt normally reports Python exceptions from event handlers through
``sys.excepthook`` while continuing the event loop. Without a guard, a
GUI smoke/soak process can exit with code zero even after a traceback.
"""
from __future__ import annotations

from contextlib import contextmanager
import sys
import traceback
from typing import Iterator


@contextmanager
def capture_qt_callback_exceptions() -> Iterator[list[str]]:
    failures: list[str] = []
    prior = sys.excepthook

    def record(exc_type: type[BaseException], exc: BaseException, tb: object) -> None:
        failures.append("".join(traceback.format_exception(exc_type, exc, tb)))
        # Preserve the normal traceback when a console is available; windowed
        # PyInstaller executables usually do not have a stderr stream.
        if sys.stderr is not None:
            prior(exc_type, exc, tb)

    sys.excepthook = record
    try:
        yield failures
    finally:
        sys.excepthook = prior
