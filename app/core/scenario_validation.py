from __future__ import annotations
import math
from typing import Any
from ..excel_outputs import excel_passthrough_output_refs
from ..document_outputs import document_outputs
from ..ocr_text_search import validate_ocr_settings
from ..pdf_analysis_levels import pdf_page_checks_error
from ..pdf_barcode_options import BARCODE_TYPE_KEYS, barcode_page_limit_kb
from .consolidation_settings import (
    key_transformations, unified_key_output_columns, validate_legacy_duplicate_rule,
)
from ..conversion_errors import CONVERSION_ERROR_MODE_SEPARATE, conversion_error_output
from ..source_exclusions import excluded_output, validate_exclusion_rules
from ..xml_outputs import xml_rejected_output
from .schema_state import MANUAL_STRUCTURE_TYPES, manual_structure_message, manual_structure_ready
from .data_audit import validate_audit_settings
from .filter_comparison import LEGACY_DATE_OPERATORS, LENGTH_OPERATORS, validate_filter_condition
from .filter_metadata import declared_filter_metadata
from .text_extraction import normalize_extraction_rules
from ..task_catalog import FILE_LIST_INPUT_TYPES, OPTIONAL_SINGLE_INPUT_TYPES, SINGLE_INPUT_TYPES, STEP_TEMPLATES
from ..texts_de import MSG_APPEND_SOURCES_REQUIRED, MSG_CONSOLIDATE_SOURCES_REQUIRED, MSG_CSV_FILE_REQUIRED, MSG_EXCEL_FILE_REQUIRED, MSG_EXPORT_INPUT_REQUIRED, MSG_INPUT_TABLE_REQUIRED, MSG_JOIN_KEYS_REQUIRED, MSG_JOIN_TABLES_REQUIRED, MSG_MDB_FILE_REQUIRED, MSG_MDB_TABLE_REQUIRED, MSG_REPLACEMENT_RULE_REQUIRED, MSG_SORT_COLUMN_REQUIRED, MSG_CONSOLIDATE_KEYS_REQUIRED, input_role_label, invalid_internal_format
from ..texts_de import MSG_ZIP_SOURCE_REQUIRED

from .scenario_structure import validate_scenario_container as _validate_scenario_container

def validate_scenario(scenario: dict[str, Any], require_export: bool=True) -> list[str]:
    __rf_structure_errors = _validate_scenario_container(scenario)
    if __rf_structure_errors:
        return __rf_structure_errors
    errors: list[str] = []
    available: set[str] = set()
    steps = list(scenario.get('steps', []))
    if not steps:
        return ['Das Szenario enthält keine Aufgaben']
    filter_metadata = declared_filter_metadata(steps) if any(step.get('type') == 'filter_rows' for step in steps) else {}
    for index, step in enumerate(steps, start=1):
        name = str(step.get('name') or f'Aufgabe {index}')
        step_type = step.get('type')
        if step_type not in STEP_TEMPLATES:
            errors.append(f"{name}: unbekannter Aufgabentyp '{step_type}'")
            continue
        inputs = step.get('inputs', {})
        if not isinstance(inputs, dict):
            errors.append(f"{name}: {invalid_internal_format('Eingaben')}")
            inputs = {}
        for input_name, reference in inputs.items():
            if reference and reference not in available:
                errors.append(f"{name}: {input_role_label(input_name, str(step_type or ''))} verweist auf eine noch nicht erzeugte Ergebnistabelle '{reference}'. Reihenfolge der Aufgaben prüfen")
        if step_type in SINGLE_INPUT_TYPES and (not inputs.get('source')):
            if step_type in FILE_LIST_INPUT_TYPES:
                errors.append(f'{name}: Dateiliste fehlt. Vorherige Aufgabe mit Dateiliste auswählen')
            else:
                errors.append(f'{name}: {MSG_INPUT_TABLE_REQUIRED}')
        if step_type == 'data_join' and (not inputs.get('left') or not inputs.get('right')):
            errors.append(f'{name}: {MSG_JOIN_TABLES_REQUIRED}')
        if step_type == 'multi_source_consolidate':
            references = [str(value).strip() for value in inputs.values() if str(value).strip()]
            if len(references) < 2 or len(set(references)) != len(references):
                errors.append(f'{name}: {MSG_CONSOLIDATE_SOURCES_REQUIRED}')
        if step_type == 'append_tables':
            references = [str(value).strip() for value in inputs.values() if str(value).strip()]
            if len(references) < 2 or len(set(references)) != len(references):
                errors.append(f'{name}: {MSG_APPEND_SOURCES_REQUIRED}')
        if step_type == 'csv_row_export':
            if not inputs.get('source'):
                errors.append(f'{name}: {MSG_INPUT_TABLE_REQUIRED}')
            from ..tasks.csv_row_export_runtime import csv_row_export_options
            try:
                csv_row_export_options(step.get('settings', {}) or {})
            except ValueError as exc:
                errors.append(f'{name}: {exc}')
        if step_type == 'excel_export':
            sheet_inputs = [value for value in inputs.values() if value]
            if not sheet_inputs:
                errors.append(f'{name}: {MSG_EXPORT_INPUT_REQUIRED}')
        if step_type in {'csv_load', 'excel_load'}:
            settings = step.get('settings', {})
            if inputs:
                errors.append(f'{name}: Diese Aufgabe lädt genau eine direkt ausgewählte Datei und akzeptiert keine Tabelleneingabe')
            if not str(settings.get('file', '')).strip():
                errors.append(f"{name}: {(MSG_CSV_FILE_REQUIRED if step_type == 'csv_load' else MSG_EXCEL_FILE_REQUIRED)}")
            if settings.get('files'):
                errors.append(f'{name}: Mehrere Quelldateien sind nicht erlaubt. Genau eine Datei auswählen')
        if step_type == 'file_list':
            settings = step.get('settings', {}) or {}
            if not str(settings.get('source_directory', '')).strip():
                errors.append(f'{name}: Ordner fehlt. Quellordner auswählen')
        if step_type == 'mdb_load':
            settings = step.get('settings', {})
            if not settings.get('file'):
                errors.append(f'{name}: {MSG_MDB_FILE_REQUIRED}')
            if not str(settings.get('table', '')).strip():
                errors.append(f'{name}: {MSG_MDB_TABLE_REQUIRED}')
        output = str(step.get('output', '')).strip()
        output_optional = step_type in {'excel_export', 'csv_row_export', 'csv_table_export'}
        if not output and (not output_optional):
            errors.append(f'{name}: Name der Ergebnistabelle fehlt. Namen angeben')
        if output:
            if output in available:
                errors.append(f"{name}: Ergebnistabelle '{output}' wurde bereits von einer anderen Aufgabe erzeugt")
            available.add(output)
        for reference, _columns, _label in document_outputs(step):
            if reference in available:
                errors.append(f"{name}: Zusätzliche Ergebnistabelle '{reference}' ist bereits vorhanden")
            available.add(reference)
        if step_type == 'excel_export' and output:
            for extra_output in excel_passthrough_output_refs(step)[1:]:
                if extra_output in available:
                    errors.append(f"{name}: Ergebnistabelle '{extra_output}' wurde bereits von einer anderen Aufgabe erzeugt")
                available.add(extra_output)
        settings = step.get('settings', {})
        if not isinstance(settings, dict):
            errors.append(f"{name}: {invalid_internal_format('Einstellungen')}")
            continue
        if step_type in OPTIONAL_SINGLE_INPUT_TYPES and (not inputs.get('source')) and (not str(settings.get('source_directory', '')).strip()):
            if step_type == 'zip_content':
                errors.append(f'{name}: {MSG_ZIP_SOURCE_REQUIRED}')
            else:
                source_label = {'csv_merge': 'CSV-Quelle', 'xml_read': 'XML-Quelle', 'pdf_page_count': 'PDF-Quelle', 'pdf_barcode_scan': 'PDF-Barcode-Quelle'}.get(str(step_type), 'Dateiquelle')
                errors.append(f'{name}: {source_label} fehlt. Vorherige Dateiliste auswählen oder einen Ordner angeben')
        if step_type in {"file_list", "zip_content", "csv_merge"}:
            for exclusion_error in validate_exclusion_rules(settings):
                errors.append(f"{name}: {exclusion_error}")
            omitted = excluded_output(settings)
            if omitted:
                if omitted in available:
                    errors.append(f"{name}: Zusätzliche Ergebnistabelle '{omitted}' ist bereits vorhanden")
                available.add(omitted)
        if step_type in MANUAL_STRUCTURE_TYPES and (not manual_structure_ready(str(step_type), settings)):
            errors.append(f'{name}: {manual_structure_message(str(step_type))}')
        if step_type == 'pdf_page_count':
            check_error = pdf_page_checks_error(settings)
            if check_error:
                errors.append(f'{name}: {check_error}')
        if step_type == 'pdf_barcode_scan':
            if not any(settings.get(key, False) for key in BARCODE_TYPE_KEYS):
                errors.append(f'{name}: Mindestens einen Barcode-Typ auswählen')
            try:
                barcode_page_limit_kb(settings)
            except ValueError as exc:
                errors.append(f'{name}: {exc}')
            scan_scope = str(settings.get('scan_scope', 'first') or 'first').strip().lower()
            if scan_scope not in {'first', 'all', 'range'}:
                errors.append(f'{name}: Ungültiger Seitenbereich für die Barcode-Erkennung')
            if scan_scope == 'range':
                try:
                    page_start = max(1, int(settings.get('page_start', 1) or 1))
                    page_end = max(1, int(settings.get('page_end', page_start) or page_start))
                except (TypeError, ValueError):
                    errors.append(f'{name}: Seitenbereich enthält keine gültigen Seitenzahlen')
                else:
                    if page_end < page_start:
                        errors.append(f'{name}: Letzte Seite muss größer oder gleich der ersten Seite sein')
        if step_type == 'ocr_text_search':
            try:
                validate_ocr_settings(settings, rules_selected=bool(inputs.get('rules')))
            except ValueError as exc:
                errors.append(f'{name}: {exc}')
        if step_type in {'table_group', 'csv_table_export'}:
            from ..tasks.table_aggregation_runtime import csv_table_export_options, table_group_options

            try:
                if step_type == 'table_group':
                    table_group_options(settings)
                else:
                    csv_table_export_options(settings)
            except ValueError as exc:
                errors.append(f'{name}: {exc}')
        if step_type == 'xml_read':
            if str(settings.get('structure_mode', 'strict')) not in {'strict', 'flexible'}:
                errors.append(f'{name}: Ungültige XML-Strukturprüfung')
            mode = str(settings.get('multiple_mode', 'separate'))
            if mode not in {'separate', 'join'}:
                errors.append(f'{name}: Ungültige Einstellung für mehrfache XML-Elemente')
            if mode == 'join' and str(settings.get('separator_mode', '; ')) == 'custom' and not str(settings.get('separator_custom', '')):
                errors.append(f'{name}: XML-Trennzeichen darf nicht leer sein')
            rejected = xml_rejected_output(settings)
            if rejected:
                if rejected in available:
                    errors.append(f"{name}: Zusätzliche Ergebnistabelle '{rejected}' ist bereits vorhanden")
                available.add(rejected)
        if step_type == 'calculated_or_conditional_column':
            calculations = [item for item in settings.get('calculations', []) or [] if isinstance(item, dict)]
            if not calculations:
                errors.append(f'{name}: Berechnung fehlt. Mindestens eine berechnete Spalte hinzufügen')
            for calculation in calculations:
                calc_name = str(calculation.get('name', '')).strip()
                rows = [item for item in calculation.get('rows', []) or [] if isinstance(item, dict)]
                if not calc_name or not rows:
                    errors.append(f'{name}: Berechnete Spalte ist unvollständig')
                    continue
                allowed_operations = {'add', 'sub', 'mul', 'div'}
                for position, row in enumerate(rows):
                    kind = str(row.get('kind', '')).strip().lower()
                    if kind == 'column':
                        if not str(row.get('column', '')).strip():
                            errors.append(f"{name}: Berechnung '{calc_name}' enthält eine unvollständige Spaltenauswahl")
                            break
                    elif kind == 'constant':
                        value = str(row.get('value', '')).strip().replace(' ', '')
                        try:
                            number = float(value.replace(',', '.'))
                        except (TypeError, ValueError):
                            number = math.nan
                        if not value or (',' in value and '.' in value) or (not math.isfinite(number)):
                            errors.append(f"{name}: Berechnung '{calc_name}' enthält eine ungültige numerische Konstante")
                            break
                    else:
                        errors.append(f"{name}: Berechnung '{calc_name}' enthält einen ungültigen Wert")
                        break
                    operation = str(row.get('operation', '')).strip().lower()
                    if position < len(rows) - 1:
                        if operation not in allowed_operations:
                            errors.append(f"{name}: Berechnung '{calc_name}' benötigt vor dem nächsten Wert einen Operator")
                            break
                    elif operation:
                        errors.append(f"{name}: Berechnung '{calc_name}' darf nicht mit einem Operator enden")
                        break
        if step_type == 'extract_text_parts':
            from ..schema import infer_step_schema, output_schemas_for_step
            known_schemas: dict[str, list[str]] = {}
            # Inspect declared schemas only. Invalid upstream configurations
            # keep their ordinary validator errors and are checked at runtime.
            try:
                for previous in steps[:index - 1]:
                    schema = infer_step_schema(previous, known_schemas)
                    known_schemas.update(output_schemas_for_step(previous, schema, known_schemas))
            except (ValueError, TypeError, KeyError):
                known_schemas = {}
            try:
                normalize_extraction_rules(settings.get('extractions', []), known_schemas.get(str(inputs.get('source', ''))),
                                           error_mode=settings.get('error_mode', 'empty'), fixed_value=settings.get('fixed_value', ''))
            except ValueError as exc:
                errors.append(f'{name}: {exc}')
        if step_type == 'concat_column_values':
            from ..tasks.column_concat_runtime import concat_columns_options
            try:
                concat_columns_options(settings)
            except ValueError as exc:
                errors.append(f'{name}: {exc}')
        if step_type == 'convert_data_type':
            error_mode = str(settings.get('conversion_error_mode', 'error') or 'error')
            if error_mode not in {'error', 'empty', CONVERSION_ERROR_MODE_SEPARATE}:
                errors.append(f'{name}: Ungültige Fehlerbehandlung für Typkonvertierung')
            rejected_output = conversion_error_output(settings)
            if error_mode == CONVERSION_ERROR_MODE_SEPARATE and not rejected_output:
                errors.append(f'{name}: Ausgabetabelle für ausgesonderte Konvertierungsfehler fehlt')
            if rejected_output:
                if rejected_output in available:
                    errors.append(f"{name}: Zusätzliche Ergebnistabelle '{rejected_output}' ist bereits vorhanden")
                available.add(rejected_output)
        if step_type == 'replace_column_values':
            rules = [item for item in settings.get('rules', []) or [] if isinstance(item, dict)]
            if not rules or not any((str(item.get('column', '')).strip() for item in rules)):
                errors.append(f'{name}: {MSG_REPLACEMENT_RULE_REQUIRED}')
            for item in rules:
                match_mode = str(item.get('match_mode', 'whole') or 'whole').strip().lower()
                if match_mode not in {'whole', 'substring'}:
                    errors.append(f"{name}: Ungültiger Suchmodus bei der Wertersetzung")
                elif match_mode == 'substring' and not str(item.get('old_value', '')):
                    errors.append(f"{name}: Bei Suchmodus Textstelle darf der alte Wert nicht leer sein")
        if step_type == 'sort_rows' and (not any((str(item.get('column', '')).strip() for item in settings.get('columns', []) or [] if isinstance(item, dict)))):
            errors.append(f'{name}: {MSG_SORT_COLUMN_REQUIRED}')
        if step_type == 'filter_rows':
            known_types = filter_metadata.get(str(inputs.get('source', '')), {}).get('logical_types', {})
            conditions = settings.get('conditions', []) or []
            for condition in conditions if isinstance(conditions, list) else []:
                if not isinstance(condition, dict):
                    continue
                operator = str(condition.get('operator', 'equals')).lower()
                logical_type = known_types.get(str(condition.get('column', '')), '')
                if logical_type or operator in LENGTH_OPERATORS or operator in LEGACY_DATE_OPERATORS:
                    try:
                        validate_filter_condition(condition, logical_type)
                    except ValueError as exc:
                        errors.append(f'{name}: {exc}')
        if step_type == 'data_audit':
            for audit_error in validate_audit_settings(settings):
                errors.append(f'{name}: {audit_error}')
        if step_type == 'deduplicate':
            deduplication = settings.get('deduplication', {}) or {}
            mode = str(deduplication.get('columns_mode', 'selected') or 'selected')
            columns = [str(value).strip() for value in deduplication.get('columns', []) or [] if str(value).strip()]
            if mode == 'selected' and (not columns):
                errors.append(f'{name}: Für die Duplikatentfernung mindestens eine Schlüsselspalte auswählen')
            removed_output = str(deduplication.get('removed_output', '')).strip()
            if removed_output:
                if removed_output in available:
                    errors.append(f"{name}: Zusätzliche Ergebnistabelle '{removed_output}' ist bereits vorhanden")
                available.add(removed_output)
        if step_type == 'multi_source_consolidate':
            for validate_settings in (validate_legacy_duplicate_rule, key_transformations):
                try:
                    validate_settings(settings)
                except ValueError as exc:
                    errors.append(f'{name}: {exc}')
            input_names = [str(input_name) for input_name, reference in inputs.items() if str(reference).strip()]
            keys = [item for item in settings.get('keys', []) or [] if isinstance(item, dict)]
            if not keys or any((not all((str(item.get(input_name, '')).strip() for input_name in input_names)) for item in keys)):
                errors.append(f'{name}: {MSG_CONSOLIDATE_KEYS_REQUIRED}')
            elif settings.get('prefix_source_columns', False) is False and settings.get('merge_key_columns', False):
                try:
                    unified_key_output_columns(keys, input_names)
                except ValueError as exc:
                    errors.append(f'{name}: {exc}')
        if step_type == 'excel_export':
            sheets = [item for item in settings.get('sheets', []) or [] if isinstance(item, dict)]
            configured_inputs = {str(item.get('input', '')).strip() for item in sheets if str(item.get('input', '')).strip()}
            missing_sheet_settings = [input_name for input_name, reference in inputs.items() if str(reference).strip() and str(input_name) not in configured_inputs]
            if missing_sheet_settings:
                errors.append(f'{name}: Für jedes Tabellenblatt müssen eigene Spalteneinstellungen vorhanden sein')
            for sheet in sheets:
                sheet_name = str(sheet.get('sheet_name', sheet.get('input', 'Tabelle')) or 'Tabelle')
                selected = [str(value).strip() for value in sheet.get('selected_columns', []) or [] if str(value).strip()]
                if not selected:
                    errors.append(f'{name}: Tabellenblatt "{sheet_name}": mindestens eine Spalte auswählen')
        if step_type == 'data_join':
            keys = [item for item in settings.get('keys', []) or [] if isinstance(item, dict)]
            if not keys or any((not str(item.get('left_column', '')).strip() or not str(item.get('right_column', '')).strip() for item in keys)):
                errors.append(f'{name}: {MSG_JOIN_KEYS_REQUIRED}')
            for side, label in (('left', 'Haupttabelle'), ('right', 'Hilfstabelle')):
                mode = str(settings.get(f'{side}_columns_mode') or ('selected' if settings.get(f'{side}_columns') else 'all'))
                columns = [str(value).strip() for value in settings.get(f'{side}_columns', []) or [] if str(value).strip()]
                if mode == 'selected' and (not columns):
                    errors.append(f'{name}: Für die {label} mindestens eine Ausgabespalte auswählen')
            for extra_name in ('unmatched_output', 'right_unmatched_output'):
                extra_output = str(settings.get(extra_name, '')).strip()
                if extra_output:
                    if extra_output in available:
                        errors.append(f"{name}: Zusätzliche Ergebnistabelle '{extra_output}' ist bereits vorhanden")
                    available.add(extra_output)
    if require_export:
        last = steps[-1]
        txt_export = last.get('type') == 'ocr_text_search' and (
            (last.get('settings') or {}).get('ocr_page_text_mode') == 'txt'
        )
        if not txt_export and last.get('type') not in {'excel_export', 'csv_row_export', 'csv_table_export'}:
            errors.append('Die letzte Aufgabe muss ein Excel-, CSV- oder TXT-Export sein')
    return errors
