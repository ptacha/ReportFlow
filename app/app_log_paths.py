"""Centralized, portable log paths next to the ReportFlow application.

No diagnostics or application run log is redirected to LOCALAPPDATA.  A
read-only installation must report a write error instead of claiming that
there is a log at another, unexpected location.
"""
from __future__ import annotations

import sys
from pathlib import Path


def application_directory() -> Path:
    if bool(getattr(sys, "frozen", False)):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def application_log_directory() -> Path:
    return application_directory() / "logs"


def scenario_log_directory(log_root: Path, scenario_id: str) -> Path:
    name = str(scenario_id or "").strip()
    if not name or name in {".", ".."} or any(c in name for c in ("/", "\\", ":", "\x00")):
        raise ValueError("Ungültige Szenario-ID für Protokollverzeichnis")
    return Path(log_root) / "scenarios" / name
