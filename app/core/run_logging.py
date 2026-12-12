from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ..error_reporting import safe_exception_report
from ..branding import APP_VERSION
from .diagnostics import log_ignored_exception


class RunLoggingMixin:
    def _log(self, message: str, *, level: str = "INFO") -> None:
        level = str(level).upper()
        if level not in {"INFO", "WARN", "ERROR", "OK", "RUN"}:
            raise ValueError(f"Unbekannte Protokollstufe: {level}")
        line = f"{datetime.now().strftime('%H:%M:%S')}  [{level}] {message}"
        self.log_messages.append(line)
        execution_log_path = getattr(self, "execution_log_path", None)
        if execution_log_path is not None:
            try:
                with execution_log_path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError as exc:
                log_ignored_exception(f"Ausführungsprotokoll konnte nicht geschrieben werden: {execution_log_path}", exc)
        self.progress(line)

    def _write_error_report(self, exc: BaseException, step: dict[str, Any] | None = None) -> None:
        error_log_path = getattr(self, "error_log_path", None)
        if error_log_path is None:
            return
        details = safe_exception_report(exc)
        context = {
            "version": APP_VERSION,
            "scenario_id": self.scenario_id,
            "scenario_name": self.scenario.get("name", ""),
            "run_id": self.run_id,
            "step_index": self.current_step_index + 1,
            "step_id": (step or {}).get("id", ""),
            "step_name": (step or {}).get("name", ""),
            "step_type": (step or {}).get("type", ""),
            "input_references": dict((step or {}).get("inputs", {}) or {}),
            "last_source": self.current_source_label,
            # Do not initialize the SQLite store while reporting a prior error:
            # startup failure or unreachable cache path must not hide the cause.
            "pipeline_database": str(getattr(getattr(self, "table_store", None), "database_path", "")),
            "message": str(exc),
        }
        try:
            error_log_path.parent.mkdir(parents=True, exist_ok=True)
            with error_log_path.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps(context, ensure_ascii=False, indent=2) + "\n\n")
                handle.write(details)
        except OSError as write_exc:
            log_ignored_exception(f"Fehlerbericht konnte nicht geschrieben werden: {error_log_path}", write_exc)

    def _warn(self, message: str) -> None:
        self.current_step_warnings.append(message)
        self.warnings.append(message)
        self._log(f"Warnung: {message}", level="WARN")
