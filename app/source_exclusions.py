"""Task-local filesystem exclusions and optional report of actually skipped entries.

ZIP *members* are deliberately outside this feature.  An excluded directory
is pruned before enumeration; its contents are not inspected for the report.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .core.execution import StepOutcome
from .disk_table import DiskTableRef
from .system_columns import service_column_name

EXCLUDED_SCHEMA = [service_column_name(name) for name in ("Typ", "Pfad", "Ausschlussgrund")]
EXCLUDED_OUTPUT_KEY = "excluded_output"


def excluded_output(settings: dict[str, Any] | None) -> str:
    return str((settings or {}).get(EXCLUDED_OUTPUT_KEY, "") or "").strip()


def validate_exclusion_rules(settings: dict[str, Any] | None) -> list[str]:
    rules = (settings or {}).get("excluded_paths", [])
    if not isinstance(rules, list):
        return ["Die Ausschlussliste muss eine Tabelle sein"]
    errors: list[str] = []
    for index, item in enumerate(rules, start=1):
        if not isinstance(item, dict):
            errors.append(f"Ausschluss {index}: Ungültiger Eintrag")
            continue
        if str(item.get("type", "")).strip() not in {"file", "folder"}:
            errors.append(f"Ausschluss {index}: Datei oder Ordner auswählen")
        if not str(item.get("path", "") or "").strip():
            errors.append(f"Ausschluss {index}: Pfad fehlt")
    return errors



def reconcile_exclusion_types(
    rules: list[dict[str, str]], resolve: Callable[[str], Path],
) -> tuple[list[dict[str, str]], list[tuple[int, str, str, str]]]:
    """Match saved file/folder selections to *existing* filesystem objects.

    Never guess a type from a filename extension.  Missing, inaccessible or
    otherwise unresolvable paths are left unchanged.  No excluded directory is
    enumerated and no source file is opened/read; only the path's file type is
    checked.  The original rules are never mutated.

    Returns (updated rules, changes as (zero-based row, old type, new type, path)).
    """
    updated = [dict(rule) for rule in rules]
    changes: list[tuple[int, str, str, str]] = []
    for index, rule in enumerate(updated):
        selected_type = str(rule.get("type", "") or "").strip()
        raw = str(rule.get("path", "") or "").strip()
        if selected_type not in {"file", "folder"} or not raw:
            continue
        try:
            mode = resolve(raw).stat().st_mode
        except (OSError, ValueError, RuntimeError):
            continue
        actual_type = "file" if stat.S_ISREG(mode) else ("folder" if stat.S_ISDIR(mode) else "")
        if actual_type and actual_type != selected_type:
            rule["type"] = actual_type
            changes.append((index, selected_type, actual_type, raw))
    return updated, changes


def _canonical(path: str | Path) -> str:
    """Component-safe comparisons on the current OS (case-insensitive on Windows)."""
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


class SourceExclusionMatcher:
    def __init__(self, settings: dict[str, Any] | None, resolve: Callable[[str], Path]):
        self.files: set[str] = set()
        self.folders: set[str] = set()
        for item in (settings or {}).get("excluded_paths", []) or []:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type", "") or "").strip()
            raw = str(item.get("path", "") or "").strip()
            if not raw:
                continue
            normalized = _canonical(resolve(raw))
            if kind == "file":
                self.files.add(normalized)
            elif kind == "folder":
                self.folders.add(normalized)

    @property
    def enabled(self) -> bool:
        return bool(self.files or self.folders)

    def reason(self, path: str | Path, *, is_dir: bool = False) -> str:
        """Return the reason or empty string; never use textual prefix matching."""
        if not self.enabled:
            return ""
        candidate = _canonical(path)
        ancestor = candidate
        while True:
            if ancestor in self.folders:
                return "Ordner ausgeschlossen"
            parent = os.path.dirname(ancestor)
            if parent == ancestor:
                break
            ancestor = parent
        if not is_dir and candidate in self.files:
            return "Datei ausgeschlossen"
        return ""


class ExclusionReport:
    """Stream report rows to disk, without retaining large file lists in RAM."""

    def __init__(self, runner: Any, settings: dict[str, Any] | None):
        self.runner = runner
        self.output = excluded_output(settings)
        self.count = 0
        self._rows: list[dict[str, str]] = []
        self._created = False
        self._table_name = runner._store().new_name(self.output) if self.output else ""

    def record(self, kind: str, path: str | Path, reason: str) -> None:
        if not reason:
            return
        if not self.output:
            self.count += 1
            return
        path_text = os.fspath(path)
        self.count += 1
        self._rows.append(dict(zip(EXCLUDED_SCHEMA, (
            "Ordner" if kind == "folder" else "Datei", path_text, reason,
        ))))
        if len(self._rows) >= max(500, self.runner.chunk_size):
            self._flush()

    def _flush(self) -> None:
        if not self._rows:
            return
        self.runner._store().append_frame(
            self._table_name, pd.DataFrame(self._rows, columns=EXCLUDED_SCHEMA),
            create=not self._created,
            logical_types={column: "text" for column in EXCLUDED_SCHEMA},
        )
        self._created = True
        self._rows.clear()

    def extra(self) -> dict[str, DiskTableRef]:
        if not self.output:
            return {}
        self._flush()
        if not self._created:
            self.runner._store().append_frame(
                self._table_name, pd.DataFrame(columns=EXCLUDED_SCHEMA),
                create=True, logical_types={column: "text" for column in EXCLUDED_SCHEMA},
            )
        return {self.output: self.runner._store().ref(self._table_name)}

    def outcome(self, value: DiskTableRef) -> StepOutcome | DiskTableRef:
        if self.count:
            self.runner._log(f"Ausgeschlossene Einträge: {self.count}")
        if not self.output:
            return value
        return StepOutcome(value=value, extras=self.extra())
