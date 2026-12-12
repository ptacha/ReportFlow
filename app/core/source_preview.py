"""Подготовка зависимостей выбранной таблицы без выполнения редактируемой задачи."""
from __future__ import annotations

import copy
from typing import Any

from app.dependencies import preview_dependency_steps, step_outputs


class SourcePreviewPending(RuntimeError):
    """Колонки будут прочитаны после фоновой подготовки списка файлов."""


def source_preview_snapshot(scenario: dict[str, Any], reference: str) -> tuple[dict[str, Any], str]:
    producers = [step for step in scenario.get("steps", []) if reference in step_outputs(step)]
    if len(producers) != 1:
        raise ValueError("Die ausgewählte Ergebnistabelle muss genau eine vorherige Quellaufgabe haben")
    target = str(producers[0].get("id", ""))
    snapshot = copy.deepcopy(scenario)
    snapshot["steps"] = preview_dependency_steps(snapshot.get("steps", []), target)
    return snapshot, target


def source_preview_checkpoint(result: dict[str, Any], reference: str, primary_reference: str) -> dict[str, Any]:
    if result.get("status") not in {"success", "warning"}:
        error = result.get("error") or {}
        raise ValueError(str(error.get("message") or result.get("message") or "Die automatische Vorschau ist fehlgeschlagen"))
    checkpoints = result.get("output_checkpoints") or {}
    table = str(checkpoints.get(reference, "") or "")
    if not table and reference == primary_reference:
        table = str(result.get("checkpoint_table", "") or "")
    database = str(result.get("pipeline_database", "") or "")
    if not database or not table:
        raise ValueError("Die automatische Vorschau hat keine lesbare Ergebnistabelle für die ausgewählte Quelle erzeugt")
    return {"checkpoint_database": database, "checkpoint_table": table,
            "checkpoint_limited": result.get("full_file_references") is not True}
