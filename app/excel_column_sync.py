"""Keep Excel export column choices aligned with existing upstream outputs.

Only references with a known producer are reconciled.  An unknown table
reference remains untouched so ordinary dependency validation can report it
rather than silently deleting a user's Excel sheet configuration.
"""
from __future__ import annotations

from typing import Any

from .schema import infer_step_schema, output_schemas_for_step


def initial_excel_source_columns(
    sheet: dict[str, Any], columns: list[str],
) -> tuple[list[str], list[str]]:
    """Seed an Excel editor from the source schema without reviving deleted choices.

    Older or new sheet definitions can omit selected_columns entirely: that
    means the user has not chosen yet, so initially select available columns.
    In contrast, an explicitly stored empty list means the user selected none
    (possibly after upstream columns disappeared) and must remain empty.
    """
    available = [str(column) for column in columns]
    available_set = set(available)
    selection = sheet.get("selected_columns", available)
    order = sheet.get("selected_columns_order", available)
    selected = [str(column) for column in (selection or [])]
    ordered = [str(column) for column in (order or [])]
    if available:
        selected = [column for column in selected if column in available_set]
        ordered = [column for column in ordered if column in available_set]
    return selected, ordered


def sync_excel_export_columns(scenario: dict[str, Any]) -> list[tuple[str, str, list[str]]]:
    """Remove column choices that have disappeared after editing prior tasks.

    Returns (task name, sheet name, removed selected columns) for diagnostics.
    No source is read and no output file is touched.  Never replace an empty
    explicit selection with 'all columns' -- the user must select again.
    """
    known_outputs: dict[str, list[str]] = {}
    changes: list[tuple[str, str, list[str]]] = []
    for step in scenario.get("steps", []) or []:
        if not isinstance(step, dict):
            continue
        step_type = str(step.get("type", ""))
        if step_type == "excel_export":
            settings = step.get("settings", {}) or {}
            inputs = step.get("inputs", {}) or {}
            for sheet in settings.get("sheets", []) or []:
                if not isinstance(sheet, dict):
                    continue
                source = str(inputs.get(str(sheet.get("input", "source") or "source"), "") or "").strip()
                if not source or source not in known_outputs or not known_outputs[source]:
                    # A missing producer or an as-yet unknown schema must not
                    # erase user selections (e.g. while a network share is down).
                    continue
                available = set(known_outputs[source])
                selected = [str(col) for col in sheet.get("selected_columns", []) or []]
                removed = [col for col in selected if col not in available]
                if removed:
                    sheet["selected_columns"] = [col for col in selected if col in available]
                    changes.append((str(step.get("name", "Excel-Export")), str(sheet.get("sheet_name", "Tabelle")), removed))
                if "selected_columns_order" in sheet:
                    old_order = [str(col) for col in sheet.get("selected_columns_order", []) or []]
                    new_order = [col for col in old_order if col in available]
                    if new_order != old_order:
                        sheet["selected_columns_order"] = new_order
                renames = sheet.get("rename_columns", {}) or {}
                if isinstance(renames, dict):
                    new_renames = {key: value for key, value in renames.items() if str(key) in available}
                    if new_renames != renames:
                        sheet["rename_columns"] = new_renames
        schema = infer_step_schema(step, known_outputs)
        known_outputs.update(output_schemas_for_step(step, schema, known_outputs))
    return changes
