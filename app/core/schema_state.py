from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from ..system_columns import zip_archive_path_column
from ..texts_de import MSG_ZIP_PATH_COLUMN_REQUIRED


MANUAL_STRUCTURE_TYPES = frozenset({"csv_load", "excel_load", "mdb_load", "csv_merge", "xml_read"})
FIXED_SCHEMA_TYPES = frozenset({"file_list", "zip_content", "pdf_page_count", "pdf_barcode_scan", "ocr_text_search"})
AUTOMATIC_SCHEMA_TYPES = frozenset({
    "calculated_or_conditional_column",
    "concat_column_values",
    "extract_text_parts",
    "convert_data_type",
    "replace_column_values",
    "filter_rows",
    "sort_rows",
    "deduplicate",
    "data_audit",
    "data_join",
    "multi_source_consolidate",
    "append_tables",
    "excel_export",
    "csv_row_export",
    "csv_table_export",
    "table_group",
})
MULTI_INPUT_SCHEMA_TYPES = frozenset({"data_join", "multi_source_consolidate", "append_tables", "excel_export"})

def manual_structure_ready(step_type: str, settings: Mapping[str, Any] | None) -> bool:
    settings = settings or {}
    step_type = str(step_type or "")
    if step_type not in MANUAL_STRUCTURE_TYPES:
        return True
    if step_type in {"csv_load", "excel_load", "csv_merge"}:
        return bool(settings.get("discovered_columns") or settings.get("automatic_columns"))
    if step_type == "mdb_load":
        table = str(settings.get("table", "") or "").strip()
        discovered = [str(value) for value in (settings.get("discovered_columns", []) or []) if str(value)]
        return bool(table and discovered)
    if step_type == "xml_read":
        # Discovery may find XML files but reject every document.  That is a
        # checked source with an empty primary table and a usable rejected-file
        # table, not an unchecked XML task.  The editor clears this marker when
        # the source or structure settings change.
        return settings.get("xml_structure_checked") is True or bool([
            str(value) for value in (settings.get("discovered_xml_paths", []) or []) if str(value).strip()
        ])
    return False


def manual_structure_message(step_type: str) -> str:
    if str(step_type or "") == "xml_read":
        return "Automatische XML-Struktur konnte noch nicht ermittelt werden. XML-Quelle prüfen"
    return "Automatische Struktur konnte noch nicht ermittelt werden. Quelle und Formateinstellungen prüfen"


@dataclass(frozen=True)
class SchemaReferenceIssue:
    context: str
    column: str
    input_name: str = "source"
    details: str = ""

    def message(self) -> str:
        return self.details or f'{self.context}: Spalte "{self.column}" ist in der aktuell gewählten Tabelle nicht vorhanden'


def _schema_for_input(
    inputs: Mapping[str, Any],
    schema_by_output: Mapping[str, Iterable[Any]],
    input_name: str,
) -> list[str]:
    reference = str(inputs.get(input_name, "") or "").strip()
    return [str(value) for value in schema_by_output.get(reference, [])]


def _add_missing(
    issues: list[SchemaReferenceIssue],
    *,
    context: str,
    input_name: str,
    requested: Iterable[Any],
    available: Iterable[Any],
) -> None:
    available_set = {str(value) for value in available}
    seen: set[str] = set()
    for raw in requested:
        column = str(raw or "").strip()
        if not column or column in available_set or column in seen:
            continue
        seen.add(column)
        issues.append(SchemaReferenceIssue(context=context, column=column, input_name=input_name))


def find_schema_reference_issues(
    step_type: str,
    settings: Mapping[str, Any] | None,
    inputs: Mapping[str, Any] | None,
    schema_by_output: Mapping[str, Iterable[Any]],
) -> list[SchemaReferenceIssue]:
    settings = settings or {}
    inputs = inputs or {}
    issues: list[SchemaReferenceIssue] = []
    source_schema = _schema_for_input(inputs, schema_by_output, "source")

    if step_type in {"csv_load", "excel_load", "mdb_load", "csv_merge"}:
        discovered = [str(value) for value in (settings.get("discovered_columns", []) or [])]
        selected = [str(value) for value in (settings.get("selected_columns", []) or [])]
        if discovered and selected:
            _add_missing(
                issues,
                context="Spaltenauswahl",
                input_name="source",
                requested=selected,
                available=discovered,
            )
        return issues

    if step_type == "xml_read":
        # Automatic XML import has no selected path references to become stale.
        return issues

    if step_type == "csv_row_export":
        _add_missing(issues, context="CSV-Dateiname", input_name="source",
                     requested=[settings.get("filename_column", "")], available=source_schema)
        _add_missing(issues, context="CSV-Ausgabespalten", input_name="source",
                     requested=settings.get("selected_columns", []) or [], available=source_schema)

    if step_type == "csv_table_export":
        _add_missing(issues, context="CSV-Ausgabespalten", input_name="source",
                     requested=settings.get("selected_columns", []) or [], available=source_schema)

    if step_type == "table_group":
        _add_missing(issues, context="Gruppierungsspalten", input_name="source",
                     requested=settings.get("group_columns", []) or [], available=source_schema)
        _add_missing(issues, context="Aggregationen", input_name="source",
                     requested=[item.get("column", "") for item in settings.get("aggregations", [])
                                if isinstance(item, dict) and item.get("operation") != "count_rows"],
                     available=source_schema)

    if step_type == "zip_content" and source_schema:
        path_column = str(settings.get("path_column", "") or "")
        if path_column and path_column not in source_schema:
            issues.append(SchemaReferenceIssue("ZIP-Pfadspalte", path_column))
        elif not path_column and zip_archive_path_column(source_schema) is None:
            issues.append(SchemaReferenceIssue("ZIP-Pfadspalte", "", details=MSG_ZIP_PATH_COLUMN_REQUIRED))

    if step_type in {"pdf_page_count", "pdf_barcode_scan", "ocr_text_search"}:
        path_column = str(settings.get("path_column", "") or "").strip()
        if path_column and str(inputs.get("source", "") or "").strip():
            _add_missing(
                issues, context="PDF-Pfadspalte", input_name="source",
                requested=[path_column], available=source_schema,
            )
    if step_type == "ocr_text_search" and str(inputs.get("rules", "") or "").strip():
        from ..ocr_text_search import SUCHBEGRIFF
        from ..system_columns import find_column

        rule_schema = _schema_for_input(inputs, schema_by_output, "rules")
        if rule_schema and not find_column(rule_schema, SUCHBEGRIFF):
            _add_missing(issues, context="Suchbegriffstabelle", input_name="rules",
                         requested=["Suchbegriff"], available=rule_schema)

    if step_type == "calculated_or_conditional_column":
        requested = [
            str(row.get("column", ""))
            for calculation in (settings.get("calculations", []) or [])
            if isinstance(calculation, Mapping)
            for row in (calculation.get("rows", []) or [])
            if isinstance(row, Mapping) and str(row.get("kind", "")).lower() == "column"
        ]
        _add_missing(issues, context="Berechnung", input_name="source", requested=requested, available=source_schema)

    elif step_type == "concat_column_values":
        _add_missing(
            issues, context="Zusammenführung von Spaltenwerten", input_name="source",
            requested=settings.get("columns", []) or [], available=source_schema,
        )

    elif step_type == "extract_text_parts":
        rules = settings.get("extractions", [])
        requested = [rule.get("column", "") for rule in rules if isinstance(rule, Mapping)] if isinstance(rules, list) else []
        _add_missing(issues, context="Extraktion von Teiltexten", input_name="source", requested=requested, available=source_schema)

    elif step_type == "convert_data_type":
        requested = [
            str(rule.get("column", ""))
            for rule in (settings.get("rules", []) or [])
            if isinstance(rule, Mapping)
        ]
        _add_missing(issues, context="Typkonvertierung", input_name="source", requested=requested, available=source_schema)

    elif step_type == "replace_column_values":
        requested = [
            str(rule.get("column", ""))
            for rule in (settings.get("rules", []) or [])
            if isinstance(rule, Mapping)
        ]
        _add_missing(issues, context="Wertersetzung", input_name="source", requested=requested, available=source_schema)

    elif step_type == "data_audit":
        requested = [str(rule.get("column", "")) for rule in (settings.get("rules", []) or []) if isinstance(rule, Mapping)]
        _add_missing(issues, context="Datenaudit", input_name="source", requested=requested, available=source_schema)

    elif step_type == "filter_rows":
        requested = [
            str(item.get("column", ""))
            for item in (settings.get("conditions", []) or [])
            if isinstance(item, Mapping)
        ]
        _add_missing(issues, context="Filter", input_name="source", requested=requested, available=source_schema)

    elif step_type == "sort_rows":
        requested = [
            str(item.get("column", ""))
            for item in (settings.get("columns", []) or [])
            if isinstance(item, Mapping)
        ]
        _add_missing(issues, context="Sortierung", input_name="source", requested=requested, available=source_schema)

    elif step_type == "deduplicate":
        dedup_config = settings.get("deduplication", {}) or {}
        if str(dedup_config.get("columns_mode", "selected") or "selected") == "selected":
            raw = dedup_config.get("columns", [])
            requested = [str(raw)] if isinstance(raw, str) and raw else [str(value) for value in (raw or [])]
            _add_missing(issues, context="Duplikatentfernung", input_name="source", requested=requested, available=source_schema)

    elif step_type == "data_join":
        left_schema = _schema_for_input(inputs, schema_by_output, "left")
        right_schema = _schema_for_input(inputs, schema_by_output, "right")
        keys = [item for item in (settings.get("keys", []) or []) if isinstance(item, Mapping)]
        _add_missing(
            issues,
            context="Join-Schlüssel Haupttabelle",
            input_name="left",
            requested=[str(item.get("left_column", "")) for item in keys],
            available=left_schema,
        )
        _add_missing(
            issues,
            context="Join-Schlüssel Hilfstabelle",
            input_name="right",
            requested=[str(item.get("right_column", "")) for item in keys],
            available=right_schema,
        )
        if str(settings.get("left_columns_mode") or ("selected" if settings.get("left_columns") else "all")) == "selected":
            _add_missing(
                issues,
                context="Ausgabespalten Haupttabelle",
                input_name="left",
                requested=[str(value) for value in (settings.get("left_columns", []) or [])],
                available=left_schema,
            )
        if str(settings.get("right_columns_mode") or ("selected" if settings.get("right_columns") else "all")) == "selected":
            _add_missing(
                issues,
                context="Ausgabespalten Hilfstabelle",
                input_name="right",
                requested=[str(value) for value in (settings.get("right_columns", []) or [])],
                available=right_schema,
            )

    elif step_type == "multi_source_consolidate":
        for mapping in (settings.get("keys", []) or []):
            if not isinstance(mapping, Mapping):
                continue
            for input_name, reference in inputs.items():
                input_name = str(input_name)
                column = str(mapping.get(input_name, "") or "").strip()
                if not column:
                    continue
                _add_missing(
                    issues,
                    context=f"Konsolidierungsschlüssel {input_name}",
                    input_name=input_name,
                    requested=[column],
                    available=schema_by_output.get(str(reference or ""), []),
                )

    elif step_type == "excel_export":
        for sheet in (settings.get("sheets", []) or []):
            if not isinstance(sheet, Mapping):
                continue
            input_name = str(sheet.get("input", "source") or "source")
            reference = str(inputs.get(input_name, "") or "")
            available = [str(value) for value in schema_by_output.get(reference, [])]
            sheet_name = str(sheet.get("sheet_name", input_name) or input_name)
            selected = [str(value) for value in (sheet.get("selected_columns", []) or [])]
            _add_missing(
                issues,
                context=f'Excel-Ausgabe "{sheet_name}"',
                input_name=input_name,
                requested=selected,
                available=available,
            )
            rename_columns = sheet.get("rename_columns", {}) or {}
            if isinstance(rename_columns, Mapping):
                _add_missing(
                    issues,
                    context=f'Excel-Umbenennung "{sheet_name}"',
                    input_name=input_name,
                    requested=[str(value) for value in rename_columns.keys()],
                    available=available,
                )

    return issues
