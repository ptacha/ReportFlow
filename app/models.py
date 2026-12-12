from __future__ import annotations

from datetime import datetime
import re
from typing import Any
from uuid import uuid4

from .branding import APP_VERSION
from .scenario_versioning import task_schema_version


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"




SCENARIO_NAME_MAX_LENGTH = 100


def unique_scenario_name(base: str, existing_names: list[str] | set[str] | tuple[str, ...]) -> str:
    name = str(base).strip() or "Szenario"
    name = name[:SCENARIO_NAME_MAX_LENGTH].rstrip() or "Szenario"
    existing = {str(value).strip().casefold() for value in existing_names if str(value).strip()}
    if name.casefold() not in existing:
        return name

    counter = 1
    while True:
        suffix = f" {counter}"
        base_limit = max(1, SCENARIO_NAME_MAX_LENGTH - len(suffix))
        candidate_base = name[:base_limit].rstrip() or "Szenario"[:base_limit]
        candidate = f"{candidate_base}{suffix}"
        if candidate.casefold() not in existing:
            return candidate
        counter += 1

def unique_task_name(
    base: str, existing_names: list[str] | set[str] | tuple[str, ...], *, for_copy: bool = False,
) -> str:
    name = str(base).strip() or "Aufgabe"
    existing = {str(value).strip().casefold() for value in existing_names if str(value).strip()}
    if name.casefold() not in existing:
        return name
    counter = 1
    if for_copy:
        parts = name.rsplit(maxsplit=1)
        if len(parts) == 2 and parts[1].isdecimal():
            name, number = parts
            counter = int(number) + 1
    while f"{name} {counter}".casefold() in existing:
        counter += 1
    return f"{name} {counter}"

def is_default_task_name(name: str, step_type: str) -> bool:
    """Распознать штатное имя, включая номера, назначенные unique_task_name.

    Пользовательские имена с дополнительными словами не переименовываются.
    Старые сценарии могут содержать несколько числовых суффиксов подряд.
    """
    from .texts_de import TYPE_LABELS

    text = str(name or "").strip()
    if not text or text == "Neue Aufgabe":
        return True
    default = TYPE_LABELS.get(str(step_type))
    labels = [default] if default else []
    # Этот прежний стандарт также поддерживается task_list_display_name.
    if step_type == "csv_row_export":
        labels.append("Export von Zeilen nach CSV")
    return any(re.fullmatch(re.escape(label) + r"(?: [1-9][0-9]*)*", text, re.IGNORECASE)
               for label in labels)


def new_scenario(name: str) -> dict[str, Any]:
    timestamp = now_iso()
    return {
        "reportflow_version": APP_VERSION,
        "created_with_reportflow_version": APP_VERSION,
        "last_saved_with_reportflow_version": APP_VERSION,
        "scenario_revision": 1,
        "service_column_namespace_version": 1,
        "revision_created_at": timestamp,
        "id": new_id("scenario"),
        "name": str(name).strip()[:SCENARIO_NAME_MAX_LENGTH],
        "locked": False,
        "created_at": timestamp,
        "updated_at": timestamp,
        "options": {},
        "steps": [],
    }


def new_step(step_type: str = "file_list", settings: dict[str, Any] | None = None) -> dict[str, Any]:
    step_id = new_id("step")
    output = f"result_{step_id.rsplit('_', 1)[-1]}"
    return {
        "id": step_id,
        "name": "Neue Aufgabe",
        "description": "",
        "description_important": False,
        "type": step_type,
        "schema_version": task_schema_version(step_type),
        "inputs": {},
        "output": output,
        "schema": [],
        "settings": settings or {},
    }


def step_processing_configuration(step: dict[str, Any]) -> dict[str, Any]:
    """Compare processing fields without invalidating previews for documentation edits."""
    return {key: value for key, value in step.items() if key not in {"description", "description_important"}}
