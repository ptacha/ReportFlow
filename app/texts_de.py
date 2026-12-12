from __future__ import annotations

import re

from .conversion_errors import conversion_error_output
from .document_outputs import document_outputs
from .source_exclusions import excluded_output

# Центральный каталог немецких терминов и основных пользовательских сообщений.
# Внутренние ключи конфигурации остаются стабильными и от локализации не зависят.

TERMS: dict[str, str] = {
    "source_file": "Quelldatei",
    "data_source": "Datenquelle",
    "input_table": "Eingabetabelle",
    "file_list": "Dateiliste",
    "result_table": "Ergebnistabelle",
    "main_table": "Haupttabelle",
    "lookup_table": "Hilfstabelle",
    "data_sources": "Datenquellen",
    "export_table": "Zu exportierende Tabelle",
    "export_tables": "Zu exportierende Tabellen",
    "output_file": "Ausgabedatei",
    "source_directory": "Quellordner",
    "file_extension": "Dateiendung",
    "worksheet": "Tabellenblatt",
    "execution": "Ausführung",
    "execution_id": "Ausführungs-ID",
    "not_selected": "Nicht ausgewählt",
    "column": "Spalte",
    "row": "Zeile",
}

TASK_DESCRIPTION_LABEL = "Schrittbeschreibung"
TASK_DESCRIPTION_IMPORTANT = "Wichtig"
TASK_DESCRIPTION_COUNT = "{count} / {limit} Zeichen"
MSG_TASK_DESCRIPTION_TOO_LONG = (
    "Die Schrittbeschreibung darf maximal {limit} Zeichen enthalten, "
    "einschließlich Leerzeichen"
)

TYPE_LABELS: dict[str, str] = {
    "file_list": "Erstellung einer Dateiliste aus Ordnern",
    "zip_content": "Erstellung einer Dateiliste aus ZIP-Archiven",
    "csv_load": "Import einer CSV-Datei",
    "excel_load": "Import einer Excel-Datei",
    "mdb_load": "Import einer MDB-Datei",
    "csv_merge": "Zusammenführung mehrerer CSV-Dateien",
    "xml_read": "Extraktion von Daten aus XML-Dateien",
    "pdf_page_count": "Analyse von PDF-Dateien",
    "pdf_barcode_scan": "Erkennung von Barcodes in PDF-Dateien",
    "ocr_text_search": "Texterkennung und Textsuche in PDF-Dateien und Bildern",
    "calculated_or_conditional_column": "Berechnung von Spaltenwerten",
    "concat_column_values": "Zusammenführung von Spaltenwerten",
    "extract_text_parts": "Extraktion von Teiltexten",
    "convert_data_type": "Konvertierung von Spaltentypen",
    "replace_column_values": "Ersetzung von Werten in Spalten",
    "filter_rows": "Filterung von Zeilen nach Bedingungen",
    "sort_rows": "Sortierung von Zeilen nach Spalten",
    "table_group": "Gruppierung und Aggregation von Tabellen",
    "deduplicate": "Entfernung von Duplikaten",
    "data_audit": "Datenaudit",
    "data_join": "Verknüpfung von Haupt- und Hilfstabelle",
    "multi_source_consolidate": "Konsolidierung mehrerer Tabellen über Schlüssel",
    "append_tables": "Zusammenführung von Tabellen untereinander",
    "excel_export": "Export von Tabellen nach Excel",
    "csv_row_export": "Export von Zeilen nach CSV (zeilenweise)",
    "csv_table_export": "Export von Tabellen nach CSV",
}


def task_list_display_name(step_type: str, task_name: str) -> str:
    type_label = str(TYPE_LABELS.get(str(step_type or ""), str(step_type or "") or "Aufgabe")).strip()
    name = str(task_name or "").strip()
    if not name:
        return type_label
    automatic_pattern = rf"{re.escape(type_label)}(?: [1-9]\d*)?"
    if re.fullmatch(automatic_pattern, name):
        return name
    # Existing CSV tasks may still use the old automatically assigned name.
    # Keep their stored JSON unchanged and show the new label without doubling it.
    if step_type == "csv_row_export":
        previous = "Export von Zeilen nach CSV"
        match = re.fullmatch(rf"{re.escape(previous)}( [1-9]\d*)?", name)
        if match:
            return type_label + (match.group(1) or "")
    return f"{type_label} - {name}"


TYPE_CATEGORIES: dict[str, str] = {
    "file_list": "Datenquellen",
    "zip_content": "Datenquellen",
    "csv_load": "Datenquellen",
    "excel_load": "Datenquellen",
    "mdb_load": "Datenquellen",
    "csv_merge": "Datenquellen",
    "xml_read": "Datenquellen",
    "pdf_page_count": "Datenquellen",
    "pdf_barcode_scan": "Datenquellen",
    "ocr_text_search": "Datenquellen",
    "calculated_or_conditional_column": "Transformationen",
    "concat_column_values": "Transformationen",
    "extract_text_parts": "Transformationen",
    "convert_data_type": "Transformationen",
    "replace_column_values": "Transformationen",
    "filter_rows": "Transformationen",
    "sort_rows": "Transformationen",
    "table_group": "Transformationen",
    "deduplicate": "Transformationen",
    "data_audit": "Transformationen",
    "data_join": "Verknüpfungen",
    "multi_source_consolidate": "Verknüpfungen",
    "append_tables": "Verknüpfungen",
    "excel_export": "Ausgabe",
    "csv_row_export": "Ausgabe",
    "csv_table_export": "Ausgabe",
}

VALIDATION_TITLE = "Prüfung"

MSG_SCENARIO_NAME_REQUIRED = "Szenarioname fehlt. Namen eingeben"
MSG_TASK_NAME_REQUIRED = "Aufgabenname fehlt. Namen eingeben"
MSG_INPUT_TABLE_REQUIRED = "Eingabetabelle fehlt. Ergebnistabelle einer vorherigen Aufgabe auswählen"
MSG_JOIN_TABLES_REQUIRED = "Verknüpfung unvollständig. Haupttabelle und Hilfstabelle auswählen"
MSG_JOIN_TABLES_DIFFERENT = "Haupttabelle und Hilfstabelle sind identisch. Zwei unterschiedliche Tabellen auswählen"
MSG_JOIN_KEYS_REQUIRED = "Verknüpfungsschlüssel fehlen. Mindestens ein Schlüsselpaar hinzufügen"
MSG_CONSOLIDATE_SOURCES_REQUIRED = "Datenquellen fehlen. Mindestens zwei unterschiedliche Ergebnistabellen auswählen"
MSG_APPEND_SOURCES_REQUIRED = "Datenquellen fehlen. Mindestens zwei unterschiedliche Ergebnistabellen auswählen"
MSG_APPEND_STRICT_SCHEMA = "Strenger Modus erfordert identische Spaltenstrukturen einschließlich Spaltenreihenfolge"
MSG_CONSOLIDATE_KEYS_REQUIRED = "Konsolidierungsschlüssel fehlen. Für jeden Schlüssel in jeder Datenquelle eine Spalte auswählen"
MSG_EXPORT_INPUT_REQUIRED = "Zu exportierende Tabellen fehlen. Mindestens eine Ergebnistabelle auswählen"
MSG_SOURCE_DIRECTORY_REQUIRED = "Ordner fehlt. Ordner mit Quelldateien auswählen"
MSG_ZIP_SOURCE_REQUIRED = "ZIP-Quelle fehlt. Vorherige Ergebnistabelle auswählen oder einen Ordner angeben"
MSG_ZIP_PATH_COLUMN_REQUIRED = "Keine Standard-Pfadspalte für ZIP-Archive gefunden. Pfadspalte auswählen"
MSG_CSV_FILE_REQUIRED = "CSV-Datei fehlt. CSV-Datei auswählen"
MSG_EXCEL_FILE_REQUIRED = "Excel-Datei fehlt. Excel-Datei auswählen"
MSG_MDB_FILE_REQUIRED = "MDB-Datei fehlt. MDB-Datei auswählen"
MSG_MDB_TABLE_REQUIRED = "MDB-Tabelle fehlt. MDB-Datei auswählen und automatisch erkannte Tabelle prüfen"
MSG_MDB_STRUCTURE_REQUIRED = 'MDB-Struktur fehlt. MDB-Datei auswählen; die Struktur wird automatisch gelesen'
MSG_MDB_COLUMNS_REQUIRED = "Zu ladende Spalten fehlen. Mindestens eine MDB-Spalte auswählen"
MSG_FILE_STRUCTURE_REQUIRED = 'Dateistruktur fehlt. Quelle prüfen; die Struktur wird automatisch gelesen'
MSG_XML_FIELDS_REQUIRED = "XML-Struktur wurde noch nicht erkannt. XML-Quelle prüfen"
MSG_XML_STRUCTURE_PARTIAL = "Die XML-Struktur ist vorläufig. Weitere Spalten können hinzukommen."
MSG_COLUMN_DEFINITION_REQUIRED = "Berechnung fehlt. Mindestens eine berechnete Spalte hinzufügen"
MSG_FILTER_RULE_REQUIRED = "Filterregel fehlt. Mindestens eine Bedingung hinzufügen"
MSG_REPLACEMENT_RULE_REQUIRED = "Ersetzungsregel fehlt. Mindestens eine Ersetzung hinzufügen"
MSG_VALIDATION_RULE_REQUIRED = "Prüfregel fehlt. Mindestens eine Prüfung hinzufügen"
MSG_SORT_COLUMN_REQUIRED = "Sortierspalte fehlt. Mindestens eine Spalte auswählen"
MSG_GROUP_COLUMN_REQUIRED = "Gruppierungsschlüssel fehlt. Mindestens eine Spalte auswählen"
MSG_AGGREGATION_REQUIRED = "Berechnung fehlt. Mindestens eine Berechnung hinzufügen"
MSG_OUTPUT_FILE_REQUIRED = "Ausgabedatei fehlt. Namen für die neue Excel-Datei eingeben"


def input_role_label(name: str, step_type: str = "") -> str:
    key = str(name or "").strip()
    step_type = str(step_type or "").strip()
    if key == "left":
        return TERMS["main_table"]
    if key == "right":
        return TERMS["lookup_table"]
    if step_type == "ocr_text_search" and key == "rules":
        return "Suchbegriffstabelle"
    if step_type == "excel_export" and (key == "source" or key.startswith("sheet_")):
        return TERMS["export_tables"]
    if key == "source" and step_type in (OPTIONAL_FILE_LIST_TYPES | FILE_LIST_INPUT_TYPES):
        return TERMS["file_list"]
    if key == "source":
        return TERMS["input_table"]
    if key.startswith("source_"):
        return TERMS["data_source"]
    if key.startswith("calc_"):
        return "Berechnungstabelle"
    if key.startswith("sheet_"):
        return TERMS["export_tables"]
    return "Eingabe"


FILE_LIST_INPUT_TYPES = set()
OPTIONAL_FILE_LIST_TYPES: set[str] = {"csv_merge", "xml_read", "pdf_page_count", "pdf_barcode_scan", "ocr_text_search"}
DIRECT_SOURCE_TYPES = {"file_list", "csv_load", "excel_load", "mdb_load"}
def task_input_values(
    step_type: str,
    inputs: dict[str, str] | None,
    labels_by_value: dict[str, str] | None = None,
    *,
    direct_source: str = "",
) -> list[str]:
    step_type = str(step_type or "")
    inputs = {str(k): str(v) for k, v in (inputs or {}).items() if v}
    labels = labels_by_value or {}

    def resolve(value: str) -> str:
        return str(labels.get(value, value))

    if step_type == "data_join":
        values = [resolve(inputs.get("left", "")), resolve(inputs.get("right", ""))]
        return [value for value in values if value] or ["Nicht ausgewählt"]
    if step_type in {"multi_source_consolidate", "append_tables", "excel_export"}:
        values = [resolve(value) for value in inputs.values() if value]
        return values or ["Nicht ausgewählt"]
    if step_type in FILE_LIST_INPUT_TYPES:
        source = inputs.get("source", "")
        return [resolve(source)] if source else ["Nicht ausgewählt"]
    if step_type == "zip_content" or step_type in OPTIONAL_FILE_LIST_TYPES:
        source = inputs.get("source", "")
        if step_type == "ocr_text_search" and inputs.get("rules"):
            return [resolve(source) if source else direct_source or "Dateisystem", resolve(inputs["rules"])]
        if source:
            return [resolve(source)]
        return [direct_source or "Dateisystem"]
    if step_type in DIRECT_SOURCE_TYPES:
        return [direct_source or "Datei oder Dateisystem"]
    source = inputs.get("source", "")
    return [resolve(source)] if source else ["Nicht ausgewählt"]

def task_direct_source_text(step_type: str, settings: dict[str, object] | None) -> str:
    step_type = str(step_type or "")
    settings = settings or {}
    key_by_type = {
        "file_list": "source_directory",
        "zip_content": "source_directory",
        "csv_merge": "source_directory",
        "xml_read": "source_directory",
        "pdf_page_count": "source_directory",
        "pdf_barcode_scan": "source_directory",
        "ocr_text_search": "source_directory",
        "csv_load": "file",
        "excel_load": "file",
        "mdb_load": "file",
    }
    value = str(settings.get(key_by_type.get(step_type, ""), "") or "").strip()
    if value:
        return value
    if step_type in {"csv_load", "excel_load", "mdb_load"}:
        return "Datei wird in den Einstellungen festgelegt"
    return "Dateisystem"


def task_output_file_text(settings: dict[str, object] | None) -> str:
    settings = settings or {}
    return str(settings.get("output_file_name", "") or "").strip() or "wird in den Einstellungen festgelegt"


def task_output_values(
    step_type: str,
    settings: dict[str, object] | None = None,
    *,
    result_text: str = "Ergebnistabelle wird erstellt",
    output_file: str = "",
    result_reference: str | None = None,
) -> list[str]:
    step_type = str(step_type or "")
    settings = settings or {}
    if step_type == "csv_row_export":
        name = str(settings.get("output_subdirectory", "CSV-Export_{datetime}") or "")
        return [result_text, "CSV-Dateien: results\\" + name]
    if step_type == "csv_table_export":
        return [result_text, "CSV-Datei: " + (output_file or task_output_file_text(settings))]
    if step_type == "excel_export":
        return [
            result_text,
            f"Excel-Datei: {output_file or 'wird in den Einstellungen festgelegt'}",
        ]

    document_step = {
        "type": step_type,
        "settings": settings,
        "output": result_text if result_reference is None else result_reference,
    }
    values = [result_text, *(label for _reference, _columns, label in document_outputs(document_step))]
    if step_type in {"file_list", "zip_content", "csv_merge"} and excluded_output(settings):
        values.append("Ausgeschlossene Einträge")
    if step_type == "convert_data_type":
        rejected = conversion_error_output(settings)
        if rejected:
            values.append("Konvertierungsfehler")
    for key in ("unmatched_output", "right_unmatched_output"):
        value = str(settings.get(key, "") or "").strip()
        if value:
            values.append(value)
    deduplication = settings.get("deduplication", {})
    if isinstance(deduplication, dict):
        removed = str(deduplication.get("removed_output", "") or "").strip()
        if removed:
            values.append(removed)
    return values

def invalid_internal_format(section: str) -> str:
    return f"Gespeicherte Einstellungen für {section} sind ungültig. Aufgabe erneut konfigurieren"
