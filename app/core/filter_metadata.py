"""Conservative declared input contracts for filter editors and preflight.

Only current saved task settings are used. Runtime checkpoints and inferred
sample values cannot override a newer conversion declaration. Unknown or
data-dependent results deliberately have no declared type.
"""
from __future__ import annotations

import copy
from typing import Any

from ..conversion_errors import conversion_error_output
from ..excel_outputs import excel_passthrough_specs
from ..schema import infer_step_schema, output_schemas_for_step
from .types import logical_type_for_conversion


def _empty() -> dict[str, dict[str, str]]:
    return {"logical_types": {}, "display_formats": {}}


def _limited(metadata: dict[str, dict[str, str]], columns: list[str]) -> dict[str, dict[str, str]]:
    allowed = set(columns)
    return {key: {name: value for name, value in metadata[key].items() if name in allowed}
            for key in ("logical_types", "display_formats")}


def _conversion_format(settings: dict[str, Any], kind: str) -> str:
    day = str(settings.get("target_date_format", "%d.%m.%Y") or "%d.%m.%Y")
    if kind == "date" or any(token in day for token in
            ("%H", "%M", "%S", "%f", "%I", "%p", "%#H", "%#M", "%#S", "%#I")):
        return day
    return day + " " + str(settings.get("target_time_format", "%H:%M:%S") or "%H:%M:%S")


def _supported_shape(step: dict[str, Any]) -> bool:
    """Malformed saved settings are for semantic validation, not inference."""
    settings = step.get("settings", {}) or {}
    if not isinstance(settings, dict) or not isinstance(step.get("inputs", {}) or {}, dict):
        return False
    list_keys = ("rules", "calculations", "sheets", "keys", "columns", "left_columns", "right_columns",
                 "selected_columns", "custom_columns", "automatic_columns", "discovered_columns",
                 "discovered_xml_paths", "passthrough_tables")
    if any(settings.get(key) is not None and not isinstance(settings[key], list) for key in list_keys):
        return False
    if any(settings.get(key) is not None and not isinstance(settings[key], dict)
           for key in ("rename_columns", "discovered_tables", "source_column_prefixes", "deduplication")):
        return False
    if any(not isinstance(value, list) for value in (settings.get("discovered_tables") or {}).values()):
        return False
    for key in ("rules", "calculations", "sheets", "keys", "passthrough_tables"):
        for item in settings.get(key, []) or []:
            if not isinstance(item, dict):
                return False
            if item.get("operations") is not None and not isinstance(item["operations"], list):
                return False
            if item.get("selected_columns") is not None and not isinstance(item["selected_columns"], list):
                return False
            if item.get("rename_columns") is not None and not isinstance(item["rename_columns"], dict):
                return False
    deduplication = settings.get("deduplication") or {}
    return deduplication.get("columns") is None or isinstance(deduplication["columns"], list)


def declared_filter_metadata(steps: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, str]]]:
    """Map output references to known logical_types/display_formats, without I/O.

    This is intentionally a small declaration pass, not runtime type inference.
    Raw business imports are text. Explicit conversions establish types; safe
    row operations retain them. An unknown mutation invalidates its contract.
    """
    result: dict[str, dict[str, dict[str, str]]] = {}
    schemas: dict[str, list[str]] = {}
    for original in steps if isinstance(steps, list) else []:
        if not isinstance(original, dict):
            continue
        step = copy.deepcopy(original)  # Excel output aliases may be normalized by schema helpers.
        if not _supported_shape(step):
            # Keep the output reference for downstream unknown-type handling.
            # Do not repair bad settings or assert a type on the validator's behalf.
            step.update(type="__unknown_filter_contract__", settings={})
            if not isinstance(step.get("inputs", {}) or {}, dict):
                step["inputs"] = {}
        kind = str(step.get("type", ""))
        settings = step.get("settings", {}) or {}
        inputs = step.get("inputs", {}) or {}
        output = str(step.get("output", "")).strip()
        source = result.get(str(inputs.get("source", "")), _empty())
        try:
            schema = infer_step_schema(step, schemas)
            outputs = output_schemas_for_step(step, schema, schemas)
        except (TypeError, ValueError):
            # Some schema helpers also validate task-specific mappings. Metadata
            # is optional and must not replace the ordinary semantic validator
            # (for example, duplicated consolidation keys) with an exception.
            if output:
                result[output] = _empty()
                schemas[output] = []
            continue
        current = _empty()

        if kind == "ocr_text_search":
            from ..ocr_text_search import OCR_INTEGER_TYPES

            current["logical_types"] = {column: logical_type for column, logical_type in OCR_INTEGER_TYPES.items() if column in schema}
        elif kind in {"csv_load", "excel_load", "mdb_load", "csv_merge"}:
            current["logical_types"] = {column: "text" for column in schema}
        elif kind == "convert_data_type":
            current = copy.deepcopy(source)
            for rule in settings.get("rules", []) or []:
                if not isinstance(rule, dict):
                    continue
                column = str(rule.get("column", ""))
                operations = rule.get("operations", []) or []
                target = logical_type_for_conversion(operations[0] if operations else "")
                current["logical_types"].pop(column, None)
                current["display_formats"].pop(column, None)
                if target and column in schema:
                    current["logical_types"][column] = target
                    if target in {"date", "datetime"}:
                        current["display_formats"][column] = _conversion_format(settings, target)
        elif kind == "table_group":
            from ..tasks.table_aggregation_runtime import table_group_result_types

            try:
                current["logical_types"] = table_group_result_types(settings, source["logical_types"])
            except ValueError:
                pass
        elif kind in {"filter_rows", "sort_rows", "deduplicate", "csv_row_export", "csv_table_export", "data_audit"}:
            current = copy.deepcopy(source)
            if kind == "data_audit":
                # Result text is new; existing business columns are unchanged.
                for column in schema:
                    if column not in schemas.get(str(inputs.get("source", "")), []):
                        current["logical_types"][column] = "text"
        elif kind == "extract_text_parts":
            current = copy.deepcopy(source)
            rules = settings.get("extractions", [])
            original = schemas.get(str(inputs.get("source", "")), [])
            for rule in rules if isinstance(rules, list) else []:
                target = rule.get("name", "") if isinstance(rule, dict) else ""
                target = target.strip() if isinstance(target, str) else ""
                if target in schema and target not in original:
                    current["logical_types"][target] = "text"
                    current["display_formats"].pop(target, None)
        elif kind in {"replace_column_values", "calculated_or_conditional_column", "concat_column_values"}:
            current = copy.deepcopy(source)
            if kind == "replace_column_values":
                affected = [str(rule.get("target_column") or rule.get("column", ""))
                            for rule in settings.get("rules", []) or [] if isinstance(rule, dict)]
            elif kind == "calculated_or_conditional_column":
                affected = [str(rule.get("name", "")) for rule in settings.get("calculations", []) or []
                            if isinstance(rule, dict)]
            else:
                affected = [str(settings.get("target_column", "") or "").strip()]
            for column in affected:
                current["logical_types"].pop(column, None)
                current["display_formats"].pop(column, None)
            if kind == "concat_column_values" and affected[0] in schema:
                current["logical_types"][affected[0]] = "text"

        for reference, columns in outputs.items():
            result[reference] = _limited(current, columns) if reference == output else _empty()

        if kind == "ocr_text_search":
            from ..ocr_text_margin import OCR_TEXT_MARGIN_TYPES, ocr_text_margin_output
            from ..ocr_text_orientation import OCR_TEXT_ORIENTATION_TYPES, ocr_orientation_output

            for reference, logical_types in (
                (ocr_text_margin_output(step), OCR_TEXT_MARGIN_TYPES),
                (ocr_orientation_output(step), OCR_TEXT_ORIENTATION_TYPES),
            ):
                if reference in outputs:
                    result[reference]["logical_types"] = dict(logical_types)
        elif kind == "deduplicate":
            removed = str((settings.get("deduplication", {}) or {}).get("removed_output", "")).strip()
            if removed in outputs:
                result[removed] = _limited(source, outputs[removed])
        elif kind == "convert_data_type":
            rejected = conversion_error_output(settings)
            if rejected in outputs:
                result[rejected] = _limited(source, outputs[rejected])
        elif kind == "excel_export":
            configured = {str(sheet.get("input", "")): sheet for sheet in settings.get("sheets", []) or []
                          if isinstance(sheet, dict)}
            for spec in excel_passthrough_specs(step):
                reference = str(spec.get("output", ""))
                sheet = configured.get(str(spec.get("input", "")))
                if reference not in outputs or sheet is None:
                    continue
                source_meta = result.get(str(spec.get("source", "")), _empty())
                rename = {str(name): str(value) for name, value in (sheet.get("rename_columns", {}) or {}).items()
                          if str(value).strip()}
                selected = [str(name) for name in sheet.get("selected_columns", []) or []]
                targets = [rename.get(name, name) for name in selected]
                mapped = _empty()
                for name in selected:
                    target = rename.get(name, name)
                    if targets.count(target) != 1:
                        continue  # Collision repair is runtime-dependent.
                    for key in mapped:
                        if name in source_meta[key]:
                            mapped[key][target] = source_meta[key][name]
                result[reference] = _limited(mapped, outputs[reference])
        schemas.update(outputs)
    return result
