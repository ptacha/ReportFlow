from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path

from app.paths import AppPaths

from PySide6.QtCore import QObject, Signal, Slot

from app.core.scenario_analysis import ScenarioIssue, analyze_scenario
from app.schema import recalculate_scenario_schemas


_COLUMN_CODES = {
    "missing_column",
    "target_column_exists",
    "target_column_ambiguous",
    "dedup_columns_empty",
    "join_columns_empty",
    "consolidation_keys_incomplete",
    "append_schema_mismatch",
    "excel_sheet_settings_missing",
    "excel_columns_empty",
}
_SOURCE_CODES = {
    "missing_source",
    "network_source_unavailable",
    "network_source_timeout",
    "network_source_check_failed",
}
_OUTPUT_CODES = {
    "duplicate_output", "output_busy", "output_exists_overwrite",
    "csv_output_numbered", "csv_output_conflict",
    "output_exists_no_overwrite", "output_check_failed",
}
_RESULT_CODES = {"unused_output"}


@dataclass(frozen=True)
class ScenarioCheckSummary:
    errors: int = 1
    warnings: int = 0
    info: int = 0
    output_stamp: str = ""

    @property
    def runnable(self) -> bool:
        return self.errors == 0


class ScenarioCheckWorker(QObject):
    check_started = Signal(int, int, str)
    check_finished = Signal(int, int, str, str, str)
    detail = Signal(str, str, str)
    finished = Signal(int, int, int)

    def __init__(self, scenario: dict, *, results_dir: Path | None = None,
                 paths: AppPaths | None = None, output_stamp: str | None = None) -> None:
        super().__init__()
        self.scenario = copy.deepcopy(scenario)
        self.paths = paths
        self.results_dir = Path(results_dir) if results_dir is not None else None
        self.output_stamp = output_stamp

    @staticmethod
    def _status_for(issues: list[ScenarioIssue]) -> str:
        if any(issue.severity == "error" for issue in issues):
            return "ERROR"
        if any(issue.severity == "warning" for issue in issues):
            return "WARN"
        return "OK"

    @staticmethod
    def _message_for(issues: list[ScenarioIssue], *, ok_message: str) -> str:
        errors = sum(1 for issue in issues if issue.severity == "error")
        warnings = sum(1 for issue in issues if issue.severity == "warning")
        info = sum(1 for issue in issues if issue.severity == "info")
        if not issues:
            return ok_message
        parts: list[str] = []
        if errors:
            parts.append(f"{errors} Fehler")
        if warnings:
            parts.append(f"{warnings} Warnungen")
        if info:
            parts.append(f"{info} Hinweise")
        return ", ".join(parts)

    def _emit_section(
        self,
        index: int,
        total: int,
        name: str,
        issues: list[ScenarioIssue],
        *,
        ok_message: str,
    ) -> None:
        self.check_started.emit(index, total, name)
        for issue in issues:
            status = {
                "error": "ERROR",
                "warning": "WARN",
                "info": "INFO",
            }.get(issue.severity, "INFO")
            subject = issue.step_name or "Szenario"
            self.detail.emit(subject, status, issue.message)
        self.check_finished.emit(
            index,
            total,
            name,
            self._status_for(issues),
            self._message_for(issues, ok_message=ok_message),
        )

    @Slot()
    def run(self) -> None:
        total = 6
        self.check_started.emit(1, total, "Szenariovorbereitung")
        try:
            recalculate_scenario_schemas(self.scenario)
            issues = analyze_scenario(
                self.scenario,
                require_export=True,
                results_dir=self.results_dir,
                check_local_paths=True,
                paths=self.paths,
                output_stamp=self.output_stamp,
            )
        except Exception as exc:
            self.detail.emit("Szenario", "ERROR", f"{type(exc).__name__}: {exc}")
            self.check_finished.emit(1, total, "Szenariovorbereitung", "ERROR", "Fehler bei der Ausführung der Szenarioprüfung")
            self.finished.emit(1, 0, 0)
            return

        step_count = len(self.scenario.get("steps", []) or [])
        self.check_finished.emit(
            1,
            total,
            "Szenariovorbereitung",
            "OK",
            f"Szenariodaten: {step_count} Aufgaben, aktuelle Schemas",
        )

        structure = [issue for issue in issues if issue.code == "validation"]
        columns = [issue for issue in issues if issue.code in _COLUMN_CODES]
        sources = [issue for issue in issues if issue.code in _SOURCE_CODES]
        outputs = [issue for issue in issues if issue.code in _OUTPUT_CODES]
        results = [issue for issue in issues if issue.code in _RESULT_CODES]
        classified = set(id(issue) for group in (structure, columns, sources, outputs, results) for issue in group)
        additional = [issue for issue in issues if id(issue) not in classified]
        if additional:
            columns.extend(additional)

        self._emit_section(
            2,
            total,
            "Aufgaben und Verbindungen",
            structure,
            ok_message="Gültigkeit von Reihenfolge, Eingaben und Verbindungen",
        )
        self._emit_section(
            3,
            total,
            "Spalten und Tabellenschemas",
            columns,
            ok_message="Übereinstimmung gespeicherter Spalten mit den Quellschemas",
        )
        self._emit_section(
            4,
            total,
            "Quelldateien und Ordner",
            sources,
            ok_message="Lokale und Netzwerkquellen sind erreichbar",
        )
        self._emit_section(
            5,
            total,
            "Ausgabedateien",
            outputs,
            ok_message="Konfliktfreiheit der Ausgabedateien",
        )
        self._emit_section(
            6,
            total,
            "Verwendung der Ergebnistabellen",
            results,
            ok_message="Alle Ergebnistabellen werden verwendet oder sind als Endausgabe gekennzeichnet",
        )

        errors = sum(1 for issue in issues if issue.severity == "error")
        warnings = sum(1 for issue in issues if issue.severity == "warning")
        info = sum(1 for issue in issues if issue.severity == "info")
        self.finished.emit(errors, warnings, info)


