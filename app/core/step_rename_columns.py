# Copyright © 2025-2026 Andrey Shpak
# SPDX-License-Identifier: AGPL-3.0-only
"""Keep column references stable when a source task is renamed.

Only source-specific column prefixes and column-reference fields are migrated.
Literal values, output names and user-defined Excel column aliases are not touched.
The step IDs and input/output references remain stable.
"""
from __future__ import annotations

from typing import Any, Mapping

from ..schema import infer_step_schema, output_schemas_for_step


def _columns_after_step(step: dict[str, Any], known: dict[str, list[str]]) -> dict[str, list[str]]:
    schema = infer_step_schema(step, known)
    return output_schemas_for_step(step, schema, known)


def _rename_value(value: Any, replacements: Mapping[str, str]) -> Any:
    return replacements.get(value, value) if isinstance(value, str) else value


def _rename_array(value: Any, replacements: Mapping[str, str]) -> None:
    if isinstance(value, list):
        value[:] = [_rename_value(item, replacements) for item in value]


def _rename_field(rows: Any, field: str, replacements: Mapping[str, str]) -> None:
    if isinstance(rows, list):
        for entry in rows:
            if isinstance(entry, dict) and field in entry:
                entry[field] = _rename_value(entry[field], replacements)


def _rewrite_input_columns(step: dict[str, Any], changed: Mapping[str, Mapping[str, str]]) -> None:
    """Rewrite only actual input column references for their corresponding role."""
    settings = step.get("settings", {}) or {}
    step_type = str(step.get("type", ""))
    source = changed.get("source", {})

    if step_type == "multi_source_consolidate":
        for item in settings.get("keys", []) or []:
            if isinstance(item, dict):
                for input_role, replacements in changed.items():
                    if input_role in item:
                        item[input_role] = _rename_value(item[input_role], replacements)
    elif step_type == "excel_export":
        for sheet in settings.get("sheets", []) or []:
            if not isinstance(sheet, dict):
                continue
            input_role = str(sheet.get("input", "source") or "source")
            replacements = changed.get(input_role, {})
            _rename_array(sheet.get("selected_columns"), replacements)
            _rename_array(sheet.get("selected_columns_order"), replacements)
            renames = sheet.get("rename_columns")
            if isinstance(renames, dict):
                # Values are explicit user-facing Excel names and must not change.
                # Preserve insertion order and refuse silently overwriting aliases.
                translated: dict[str, Any] = {}
                for old_name, excel_name in renames.items():
                    new_name = _rename_value(old_name, replacements)
                    if new_name in translated and old_name != new_name:
                        raise ValueError(
                            f'Excel-Spaltenumbenennung ist nicht eindeutig: "{new_name}". '
                            "Bitte die Spaltenzuordnung überprüfen"
                        )
                    translated[new_name] = excel_name
                sheet["rename_columns"] = translated
    elif step_type == "data_join":
        for field, role in (("left_column", "left"), ("right_column", "right")):
            for item in settings.get("keys", []) or []:
                if isinstance(item, dict) and field in item:
                    item[field] = _rename_value(item[field], changed.get(role, {}))
        for role in ("left", "right"):
            replacements = changed.get(role, {})
            _rename_array(settings.get(f"{role}_columns"), replacements)
            _rename_array(settings.get(f"{role}_columns_order"), replacements)
    elif step_type == "calculated_or_conditional_column":
        for calculation in settings.get("calculations", []) or []:
            if not isinstance(calculation, dict):
                continue
            for entry in calculation.get("rows", []) or []:
                if isinstance(entry, dict) and str(entry.get("kind", "")).lower() == "column":
                    entry["column"] = _rename_value(entry.get("column", ""), source)
    elif step_type == "extract_text_parts":
        _rename_field(settings.get("extractions"), "column", source)
    elif step_type in {"convert_data_type", "filter_rows", "sort_rows"}:
        entry_name = "conditions" if step_type == "filter_rows" else ("columns" if step_type == "sort_rows" else "rules")
        _rename_field(settings.get(entry_name), "column", source)
    elif step_type == "replace_column_values":
        _rename_field(settings.get("rules"), "column", source)
        _rename_field(settings.get("rules"), "target_column", source)
    elif step_type == "deduplicate":
        _rename_array((settings.get("deduplication", {}) or {}).get("columns"), source)
    elif step_type == "zip_content" and "path_column" in settings:
        settings["path_column"] = _rename_value(settings["path_column"], source)


def _visible_name_mapping(before: list[str], after: list[str]) -> dict[str, str]:
    """Detect only safe one-to-one schema renames, never map a disappeared row.

    Unchanged column positions are not migrated. A structural mismatch is left
    for the normal scenario validator instead of guessing another column's name.
    """
    if len(before) != len(after) or len(set(before)) != len(before) or len(set(after)) != len(after):
        return {}
    # Resolve references by stable column position. A source rename can move
    # existing names to another output column (for example when two prefixes
    # become equal and the later source receives a _2 suffix). A name-only
    # exclusion would leave references pointing at the wrong source.
    return {old: new for old, new in zip(before, after) if old != new}


def update_after_step_rename(
    previous_steps: list[dict[str, Any]],
    current_steps: list[dict[str, Any]],
    renamed_index: int,
) -> bool:
    """Propagate source-name-derived columns to the downstream scenario.

    Mutates only *current_steps*. The caller should invoke this when the task
    name changes, before recalculating schemas and saving the scenario.
    Returns whether a processing setting was updated.
    """
    if len(previous_steps) != len(current_steps) or not (0 <= renamed_index < len(current_steps)):
        return False
    old_step = previous_steps[renamed_index]
    new_step = current_steps[renamed_index]
    if str(old_step.get("id", "")) != str(new_step.get("id", "")):
        return False
    old_name = str(old_step.get("name", ""))
    new_name = str(new_step.get("name", ""))
    if old_name == new_name:
        return False

    # Primary result references are stable strings; sheet results from Excel
    # use the actual sheet names and are not affected by the task title.
    renamed_primary_output = str(old_step.get("output", "") or "")
    if old_step.get("type") == "excel_export":
        renamed_primary_output = ""

    old_schemas: dict[str, list[str]] = {}
    new_schemas: dict[str, list[str]] = {}
    column_changes: dict[str, dict[str, str]] = {}
    updated = False
    for index, (old, current) in enumerate(zip(previous_steps, current_steps)):
        if index > renamed_index:
            inputs = current.get("inputs", {}) or {}
            role_changes = {
                str(role): column_changes.get(str(ref), {})
                for role, ref in inputs.items()
                if column_changes.get(str(ref))
            }
            if role_changes:
                _rewrite_input_columns(current, role_changes)
                updated = True
            if str(current.get("type", "")) == "multi_source_consolidate" and renamed_primary_output:
                settings = current.get("settings", {}) or {}
                prefixes = settings.get("source_column_prefixes")
                if isinstance(prefixes, dict):
                    for role, ref in inputs.items():
                        if str(ref) != renamed_primary_output:
                            continue
                        # Only change a prefix that came from the renamed task;
                        # any custom/older prefix belongs to the saved scenario.
                        if prefixes.get(role) == old_name:
                            prefixes[role] = new_name
                            updated = True

        old_outputs = _columns_after_step(old, old_schemas)
        new_outputs = _columns_after_step(current, new_schemas)
        for ref, old_cols in old_outputs.items():
            if ref in new_outputs:
                changes = _visible_name_mapping(old_cols, new_outputs[ref])
                if changes:
                    column_changes[ref] = changes
        old_schemas.update(old_outputs)
        new_schemas.update(new_outputs)
    return updated
