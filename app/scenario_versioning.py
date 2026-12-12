from __future__ import annotations

import copy
import json
from typing import Any

from .branding import APP_VERSION
from .step_description import description_is_important

SCENARIO_REVISION_LIMIT = 50
UNKNOWN_REPORTFLOW_VERSION = "unbekannt"

# Task configuration schemas are versioned independently from ReportFlow itself.
# Future migrations can raise individual entries without keeping old runtime code.
TASK_SCHEMA_VERSIONS: dict[str, int] = {
    "file_list": 1,
    "zip_content": 2,
    "csv_load": 1,
    "excel_load": 1,
    "mdb_load": 1,
    "csv_merge": 1,
    "xml_read": 1,
    "pdf_page_count": 2,
    "pdf_barcode_scan": 2,
    "calculated_or_conditional_column": 1,
    "concat_column_values": 1,
    "extract_text_parts": 1,
    "convert_data_type": 1,
    "replace_column_values": 2,
    "filter_rows": 1,
    "sort_rows": 1,
    "deduplicate": 1,
    "data_audit": 1,
    "data_join": 1,
    "multi_source_consolidate": 1,
    "append_tables": 1,
    "excel_export": 1,
    "csv_row_export": 1,
}

_SCENARIO_REVISION_METADATA = {
    "scenario_revision",
    "created_with_reportflow_version",
    "last_saved_with_reportflow_version",
    "revision_created_at",
    "reportflow_version",
    "updated_at",
    "service_column_namespace_version",
}


def task_schema_version(step_type: str) -> int:
    return int(TASK_SCHEMA_VERSIONS.get(str(step_type or ""), 1))


def ensure_task_schema_versions(scenario: dict[str, Any]) -> None:
    for step in scenario.get("steps", []) or []:
        if not isinstance(step, dict):
            continue
        step_type = str(step.get("type", ""))
        current = task_schema_version(step_type)
        try:
            stored = int(step.get("schema_version", 0) or 0)
        except (TypeError, ValueError):
            stored = 0

        # Legacy replacement rules had only whole-value matching. Make that default
        # explicit when migrating to schema 2 without changing the task's behavior.
        if step_type == "replace_column_values" and stored < 2:
            settings = step.get("settings", {}) or {}
            rules = settings.get("rules", []) or []
            for rule in rules:
                if isinstance(rule, dict):
                    rule.setdefault("match_mode", "whole")
            step["settings"] = settings
            step["schema_version"] = 2
            continue

        # Do not silently downgrade a configuration produced by a newer ReportFlow.
        if stored <= 0:
            step["schema_version"] = current
        else:
            step["schema_version"] = stored


def ensure_scenario_version_metadata(
    scenario: dict[str, Any],
    *,
    new_scenario: bool = False,
) -> dict[str, Any]:
    old_reportflow_version = str(scenario.get("reportflow_version", "") or "").strip()
    created_at = str(scenario.get("created_at", "") or "").strip()
    updated_at = str(scenario.get("updated_at", "") or "").strip()

    try:
        revision = int(scenario.get("scenario_revision", 0) or 0)
    except (TypeError, ValueError):
        revision = 0
    scenario["scenario_revision"] = max(1, revision)

    if not str(scenario.get("created_with_reportflow_version", "") or "").strip():
        # For legacy scenarios only the last saved ReportFlow version was historically
        # recorded.  The original creation version cannot be reconstructed reliably.
        scenario["created_with_reportflow_version"] = (
            APP_VERSION if new_scenario else UNKNOWN_REPORTFLOW_VERSION
        )

    if not str(scenario.get("last_saved_with_reportflow_version", "") or "").strip():
        scenario["last_saved_with_reportflow_version"] = old_reportflow_version or (
            APP_VERSION if new_scenario else UNKNOWN_REPORTFLOW_VERSION
        )

    if not str(scenario.get("revision_created_at", "") or "").strip():
        scenario["revision_created_at"] = updated_at or created_at

    ensure_task_schema_versions(scenario)
    # A missing description in legacy data is an empty optional documentation field.
    # Normalization is in memory; reading a scenario never rewrites its history.
    for step in scenario.get("steps", []) or []:
        if isinstance(step, dict):
            step["description"] = str(step.get("description", "") or "")
            step["description_important"] = description_is_important(step.get("description_important"))
    return scenario


def scenario_content_fingerprint(scenario: dict[str, Any]) -> str:
    """Return a stable JSON representation of user-relevant scenario configuration.

    Revision metadata and task schema markers do not themselves create a new revision.
    Everything else, including name, lock state, execution options, task order and task
    settings, nonempty task descriptions and their importance, is part of the snapshot identity.
    Missing and empty descriptions and missing/false importance are equivalent for legacy compatibility.
    """
    payload = copy.deepcopy(scenario)
    for key in _SCENARIO_REVISION_METADATA:
        payload.pop(key, None)
    for step in payload.get("steps", []) or []:
        if isinstance(step, dict):
            step.pop("schema_version", None)
            if not description_is_important(step.get("description_important")):
                step.pop("description_important", None)
            if not str(step.get("description", "") or "").strip():
                step.pop("description", None)
            if str(step.get("type", "")) == "replace_column_values":
                settings = step.get("settings", {}) or {}
                for rule in settings.get("rules", []) or []:
                    if isinstance(rule, dict) and str(rule.get("match_mode", "whole") or "whole") == "whole":
                        rule.pop("match_mode", None)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
