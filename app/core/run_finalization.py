"""Ensure terminal run results cannot leave a scenario marked as running.

The execution thread sometimes fails after its initial ``running`` record has
already been stored (for example during store cleanup or result finalization).
The GUI must reconcile the final worker result with that existing record.
This module has no Qt dependency so the same contract is regression-testable
outside Windows.
"""
from __future__ import annotations

from typing import Any

TERMINAL_RUN_STATUSES = frozenset({"success", "warning", "error", "cancelled"})


def final_run_status(value: object) -> str:
    """A finished worker must never produce another live/running state."""
    status = str(value or "").strip().lower()
    return status if status in TERMINAL_RUN_STATUSES else "error"


def reconcile_final_run(
    result: dict[str, Any], previous: dict[str, Any] | None, *, finished_at: str,
) -> dict[str, Any]:
    """Merge a terminal result over an earlier (possibly incomplete) run.

    A worker can return only an error message if it fails late in execution.
    Preserve the existing step history, paths and files when those fields are
    absent from the final result, but never preserve a stale ``running`` status.
    """
    record = dict(previous or {})
    for key, value in result.items():
        if key in {"preview_frame", "input_previews", "_worker_context", "_force_save_run"}:
            continue
        if key in {"steps", "result_files", "log", "warnings"} and not value and record.get(key):
            continue
        if key in {"execution_log", "error_log", "pipeline_database"} and not value and record.get(key):
            continue
        record[key] = value
    record["status"] = final_run_status(result.get("status"))
    record["finished_at"] = (
        str(result.get("finished_at") or "").strip()
        or str(record.get("finished_at") or "").strip()
        or finished_at
    )
    return record
