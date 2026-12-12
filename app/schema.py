from __future__ import annotations

from typing import Any

from .columns import merged_join_columns, normalize_source_column_names, protect_source_column_names, source_column_references
from .core.consolidation_settings import unified_key_output_columns
from .core.data_audit import AUDIT_RESULT_COLUMN_DEFAULT
from .excel_outputs import excel_passthrough_specs
from .document_outputs import document_outputs
from .ocr_text_search import ocr_result_columns
from .pdf_analysis_levels import pdf_barcode_result_columns, pdf_result_columns
from .conversion_errors import conversion_error_output, conversion_error_schema
from .source_exclusions import EXCLUDED_SCHEMA, excluded_output
from .xml_outputs import XML_REJECTED_SCHEMA, xml_rejected_output, xml_metadata_columns
from .core.consolidation_settings import source_named_output_columns
from .provenance import visible_columns
from .system_columns import (
    FILE_LIST_SCHEMA, PDF_PAGE_COUNT_SCHEMA, ZIP_CONTENT_SCHEMA,
    QUELLTABELLE, service_column_aliases, service_column_name, system_source_columns,
)



def infer_step_schema(step: dict[str, Any], schema_by_output: dict[str, list[str]]) -> list[str]:
    step_type = str(step.get("type", ""))
    settings = step.get("settings", {}) or {}
    inputs = step.get("inputs", {}) or {}
    source = list(schema_by_output.get(str(inputs.get("source", "")), []))

    if step_type == "file_list":
        return list(FILE_LIST_SCHEMA)
    if step_type == "zip_content":
        return list(ZIP_CONTENT_SCHEMA)
    if step_type == "pdf_page_count":
        return pdf_result_columns(settings)
    if step_type == "pdf_barcode_scan":
        return pdf_barcode_result_columns(settings)
    if step_type == "ocr_text_search":
        return list(ocr_result_columns(settings))
    if step_type == "table_group":
        from .tasks.table_aggregation_runtime import table_group_result_columns

        try:
            return list(table_group_result_columns(settings))
        except ValueError:
            return []
    if step_type == "csv_table_export":
        selected = settings.get("selected_columns") or []
        return [column for column in selected if column in source] if selected else source
    if step_type == "xml_read":
        schema = [str(column) for column in settings.get("discovered_xml_paths", []) if str(column)]
        additions = list(xml_metadata_columns(schema, settings).values())
        return schema + additions
    if step_type in {"csv_load", "excel_load", "mdb_load", "csv_merge"}:
        source_normalizer = protect_source_column_names if step_type == "mdb_load" else normalize_source_column_names
        raw_schema = source_normalizer(settings.get("discovered_columns", []))
        schema = list(raw_schema)
        raw_context = (settings.get("discovered_tables", {}) or {}).get(str(settings.get("table", "")), []) or settings.get("discovered_columns", [])
        selected = source_column_references(settings.get("selected_columns", []), raw_context)
        if selected:
            schema = selected
        header_mode = str(settings.get("header_mode", "")).lower()
        if not schema and header_mode in {"no_header", "none", "no"}:
            schema = normalize_source_column_names(settings.get("custom_columns", []))
            if not schema:
                schema = normalize_source_column_names(settings.get("automatic_columns", []))
        reserved = list(dict.fromkeys([*raw_schema, *schema]))
        metadata_settings = settings
        if step_type == "excel_load":
            metadata_settings = {**settings, "add_source_sheet_column": settings.get(
                "add_source_sheet_column", bool(settings.get("all_sheets", False))
            )}
        additions = system_source_columns(metadata_settings, data_columns=reserved)
        return schema + [value for value in additions if value not in schema]
    if step_type == "calculated_or_conditional_column":
        result = list(source)
        for item in settings.get("calculations", []):
            name = str(item.get("name", "")).strip()
            if name and name not in result:
                result.append(name)
        return result
    if step_type == "concat_column_values":
        selected = [str(value) for value in settings.get("columns", []) or []]
        name = str(settings.get("target_column", "") or "").strip()
        result = list(source) if settings.get("keep_source_columns", True) else [col for col in source if col not in selected]
        if name and name not in result:
            result.append(name)
        return result
    if step_type == "extract_text_parts":
        result = list(source)
        definitions = settings.get("extractions", [])
        for item in definitions if isinstance(definitions, list) else []:
            name = item.get("name", "") if isinstance(item, dict) else ""
            name = name.strip() if isinstance(name, str) else ""
            if name and name not in result:
                result.append(name)
        return result
    if step_type == "data_audit":
        result = list(source)
        result_column = str(settings.get("result_column", AUDIT_RESULT_COLUMN_DEFAULT) or "").strip()
        if result_column and result_column not in result:
            result.append(result_column)
        return result
    if step_type == "replace_column_values":
        result = list(source)
        for rule in settings.get("rules", []) or []:
            if not isinstance(rule, dict):
                continue
            target = str(rule.get("target_column", "")).strip()
            if target and target not in result:
                result.append(target)
        return result

    if step_type == "data_join":
        left = list(schema_by_output.get(str(inputs.get("left", "")), []))
        right = list(schema_by_output.get(str(inputs.get("right", "")), []))
        left_mode = str(settings.get("left_columns_mode") or ("selected" if settings.get("left_columns") else "all"))
        right_mode = str(settings.get("right_columns_mode") or ("selected" if settings.get("right_columns") else "all"))
        selected_left = left if left_mode == "all" else [str(value) for value in settings.get("left_columns", [])]
        selected_right = right if right_mode == "all" else [str(value) for value in settings.get("right_columns", [])]
        suffix = str(settings.get("right_suffix", "") or "_right")
        return merged_join_columns(selected_left, selected_right, suffix)
    if step_type in {"multi_source_consolidate", "append_tables"}:
        result: list[str] = []
        references = [str(reference) for reference in inputs.values() if str(reference).strip()]
        if step_type == "append_tables" and str(settings.get("column_structure_mode", "flexible")) == "strict" and references:
            result = list(schema_by_output.get(references[0], []))
        else:
            for reference in references:
                for column in schema_by_output.get(reference, []):
                    text = str(column)
                    if text not in result:
                        result.append(text)
        if step_type == "multi_source_consolidate":
            input_names = [str(name) for name, reference in inputs.items() if str(reference).strip()]
            mappings = [item for item in settings.get("keys", []) or [] if isinstance(item, dict) and any(item.values())]
            if settings.get("prefix_source_columns", False):
                schemas = {
                    name: visible_columns(schema_by_output.get(str(inputs[name]), []))
                    for name in input_names
                }
                key_names, fields = source_named_output_columns(settings, schemas, mappings)
                result = [*key_names, *(field[2] for field in fields)]
            elif settings.get("merge_key_columns", False):
                key_names, mapped_names = unified_key_output_columns(mappings, input_names)
                result = [column for column in result if column not in mapped_names or column in key_names]
        if step_type == "append_tables" and settings.get("add_source_table_column", False):
            source_column = service_column_aliases(result, [QUELLTABELLE])[QUELLTABELLE]
            result.append(source_column)
        if step_type == "multi_source_consolidate" and settings.get("add_source_proof_column", False):
            proof_base = service_column_name("Datenquellen")
            proof_column = service_column_aliases(result, [proof_base])[proof_base]
            result.append(proof_column)
        return result
    if step_type == "excel_export":
        configured_sheets = settings.get("sheets", []) or []
        first_sheet = configured_sheets[0] if configured_sheets and isinstance(configured_sheets[0], dict) else {}
        if first_sheet:
            first_input_name = str(first_sheet.get("input", "source"))
            reference = str(inputs.get(first_input_name, ""))
        elif inputs.get("source"):
            reference = str(inputs.get("source", ""))
        else:
            reference = next((str(value) for value in inputs.values() if str(value).strip()), "")
        schema = list(schema_by_output.get(reference, []))
        selected = [str(value) for value in (first_sheet.get("selected_columns", []) or []) if str(value)]
        schema = [column for column in selected if column in schema] if first_sheet else schema
        if first_sheet and not selected:
            schema = []
        rename = {str(key): str(value) for key, value in (first_sheet.get("rename_columns", {}) or {}).items() if str(value).strip()}
        return [rename.get(column, column) for column in schema]
    return source



def output_schemas_for_step(
    step: dict[str, Any],
    schema: list[str],
    schema_by_output: dict[str, list[str]],
) -> dict[str, list[str]]:
    """Return the exact schema of every output produced by *step*.

    Additional JOIN outputs intentionally keep the schema of the table they
    originate from: unmatched rows of the main table use the left schema,
    unmatched rows of the lookup table use the right schema.
    """
    result: dict[str, list[str]] = {}
    step_type = str(step.get("type", ""))
    settings = step.get("settings", {}) or {}
    inputs = step.get("inputs", {}) or {}
    output = str(step.get("output", "")).strip()

    if step_type == "excel_export" and output:
        configured_sheets = [item for item in (settings.get("sheets", []) or []) if isinstance(item, dict)]
        sheets_by_input = {str(item.get("input", "")): item for item in configured_sheets}
        for spec in excel_passthrough_specs(step):
            source_reference = str(spec.get("source", "")).strip()
            sheet_schema = list(schema_by_output.get(source_reference, []))
            sheet_settings = sheets_by_input.get(str(spec.get("input", "")), {})
            selected = [str(value) for value in (sheet_settings.get("selected_columns", []) or []) if str(value)]
            rename = {
                str(key): str(value)
                for key, value in (sheet_settings.get("rename_columns", {}) or {}).items()
                if str(value).strip()
            }
            sheet_schema = [column for column in selected if column in sheet_schema] if selected else []
            if rename:
                sheet_schema = [rename.get(column, column) for column in sheet_schema]
            output_reference = str(spec.get("output", "")).strip()
            if output_reference:
                result[output_reference] = sheet_schema
    elif output:
        result[output] = list(schema)

    if step_type == "xml_read":
        rejected = xml_rejected_output(settings)
        if rejected:
            result[rejected] = list(XML_REJECTED_SCHEMA)

    for reference, columns, _label in document_outputs(step):
        result[reference] = columns

    if step_type in {"file_list", "zip_content", "csv_merge"}:
        omitted = excluded_output(settings)
        if omitted:
            result[omitted] = list(EXCLUDED_SCHEMA)

    if step_type == "deduplicate":
        removed = str((settings.get("deduplication", {}) or {}).get("removed_output", "")).strip()
        if removed:
            result[removed] = list(schema)

    if step_type == "convert_data_type":
        rejected = conversion_error_output(settings)
        if rejected:
            source_schema = list(schema_by_output.get(str(inputs.get("source", "")), schema))
            result[rejected] = conversion_error_schema(source_schema)

    if step_type == "data_join":
        unmatched = str(settings.get("unmatched_output", "")).strip()
        if unmatched:
            result[unmatched] = list(schema_by_output.get(str(inputs.get("left", "")), []))
        right_unmatched = str(settings.get("right_unmatched_output", "")).strip()
        if right_unmatched:
            result[right_unmatched] = list(schema_by_output.get(str(inputs.get("right", "")), []))

    return result


def recalculate_scenario_schemas(scenario: dict[str, Any]) -> None:
    schema_by_output: dict[str, list[str]] = {}
    for step in scenario.get("steps", []):
        schema = infer_step_schema(step, schema_by_output)
        outputs = output_schemas_for_step(step, schema, schema_by_output)
        if str(step.get("type", "")) == "excel_export":
            specs = excel_passthrough_specs(step)
            first_output = str(specs[0].get("output", "")).strip() if specs else ""
            step["schema"] = list(outputs.get(first_output, schema))
        else:
            step["schema"] = list(schema)
        schema_by_output.update(outputs)
