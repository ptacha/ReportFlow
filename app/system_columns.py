from __future__ import annotations

from collections.abc import Iterable
from typing import Any


SERVICE_PREFIX = "_Service."


def service_column_name(name: str) -> str:
    """Name an automatically generated public field in the service namespace."""
    text = str(name)
    return text if text.startswith(SERVICE_PREFIX) else SERVICE_PREFIX + text


def service_column_aliases(
    data_columns: Iterable[Any], requested_names: Iterable[str],
) -> dict[str, str]:
    """Reserve generated names without replacing an existing source column."""
    used = {str(column).casefold() for column in data_columns}
    result: dict[str, str] = {}
    for requested in requested_names:
        base = service_column_name(requested)
        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate.casefold())
        result[requested] = candidate
    return result


DATEINAME = service_column_name("Dateiname")
DATEINAME_OHNE_ENDUNG = service_column_name("Dateiname ohne Endung")
DATEIENDUNG = service_column_name("Dateiendung")
VOLLSTAENDIGER_PFAD = service_column_name("Vollständiger Pfad")
ORDNER = service_column_name("Ordner")
DATEIGROESSE_BYTES = service_column_name("Dateigröße in Bytes")
ERSTELLT_AM = service_column_name("Erstellt am")
GEAENDERT_AM = service_column_name("Geändert am")
DATEI_VORHANDEN = service_column_name("Datei vorhanden")
DATEI_VERSTECKT = service_column_name("Versteckt")
BESITZER = service_column_name("Besitzer")

ARCHIVNAME = service_column_name("Archivname")
ARCHIVPFAD = service_column_name("Archivpfad")
DATEINAME_IM_ARCHIV = service_column_name("Dateiname im Archiv")
PFAD_IM_ARCHIV = service_column_name("Pfad im Archiv")
KOMPRIMIERTE_GROESSE_BYTES = service_column_name("Komprimierte Größe in Bytes")

QUELLDATEI = service_column_name("Quelldatei")
QUELLPFAD = service_column_name("Quellpfad")
QUELLBLATT = service_column_name("Quellblatt")
QUELLTABELLE = service_column_name("Quelltabelle")

SEITENANZAHL = service_column_name("Seitenanzahl")
PDF_VERSCHLUESSELT = service_column_name("PDF verschlüsselt")
PDF_VERSION = service_column_name("PDF-Version")
TEXTSCHICHT_VORHANDEN = service_column_name("Textschicht vorhanden")
OCR_SCHICHT_ERKANNT = service_column_name("OCR-Schicht erkannt")
EINGEBETTETE_DATEIEN_VORHANDEN = service_column_name("Eingebettete Dateien vorhanden")
ANZAHL_EINGEBETTETER_DATEIEN = service_column_name("Anzahl eingebetteter Dateien")
EINGEBETTETE_DATEINAMEN = service_column_name("Eingebettete Dateinamen")
PDF_TITEL = service_column_name("Titel")
PDF_AUTOR = service_column_name("Autor")
PDF_BETREFF = service_column_name("Betreff")
PDF_SCHLUESSELWOERTER = service_column_name("Schlüsselwörter")
PDF_ERSTELLER = service_column_name("Ersteller")
PDF_PRODUZENT = service_column_name("PDF-Produzent")
PDF_ERSTELLT_AM = service_column_name("PDF erstellt am")
PDF_GEAENDERT_AM = service_column_name("PDF geändert am")
DEKLARIERTER_PDF_STANDARD = service_column_name("Deklarierter PDF-Standard")
XMP_METADATEN = service_column_name("XMP-Metadaten")
LESESTATUS = service_column_name("Lesestatus")
FEHLERMELDUNG = service_column_name("Fehlermeldung")

BARCODE_VORHANDEN = service_column_name("Barcode vorhanden")
ANZAHL_BARCODES = service_column_name("Anzahl Barcodes")
BARCODE_NR = service_column_name("Barcode-Nr.")
BARCODE_TYP = service_column_name("Barcode-Typ")
BARCODE_WERT = service_column_name("Barcode-Wert")
SEITE = service_column_name("Seite")
AUDITPROBLEME = service_column_name("Auditprobleme")

FILE_LIST_SCHEMA = [
    DATEINAME,
    DATEINAME_OHNE_ENDUNG,
    DATEIENDUNG,
    VOLLSTAENDIGER_PFAD,
    ORDNER,
    DATEIGROESSE_BYTES,
    ERSTELLT_AM,
    GEAENDERT_AM,
    DATEI_VORHANDEN,
    DATEI_VERSTECKT,
    BESITZER,
]

PDF_BARCODE_SCHEMA = [
    DATEINAME,
    DATEINAME_OHNE_ENDUNG,
    VOLLSTAENDIGER_PFAD,
    SEITENANZAHL,
    SEITE,
    BARCODE_VORHANDEN,
    ANZAHL_BARCODES,
    BARCODE_NR,
    BARCODE_TYP,
    BARCODE_WERT,
    LESESTATUS,
    FEHLERMELDUNG,
]

PDF_PAGE_COUNT_SCHEMA = [
    DATEINAME,
    VOLLSTAENDIGER_PFAD,
    SEITENANZAHL,
    PDF_VERSCHLUESSELT,
    PDF_VERSION,
    TEXTSCHICHT_VORHANDEN,
    OCR_SCHICHT_ERKANNT,
    EINGEBETTETE_DATEIEN_VORHANDEN,
    ANZAHL_EINGEBETTETER_DATEIEN,
    EINGEBETTETE_DATEINAMEN,
    PDF_TITEL,
    PDF_AUTOR,
    PDF_BETREFF,
    PDF_SCHLUESSELWOERTER,
    PDF_ERSTELLER,
    PDF_PRODUZENT,
    PDF_ERSTELLT_AM,
    PDF_GEAENDERT_AM,
    DEKLARIERTER_PDF_STANDARD,
    XMP_METADATEN,
    LESESTATUS,
    FEHLERMELDUNG,
]

ZIP_CONTENT_SCHEMA = [
    ARCHIVNAME,
    ARCHIVPFAD,
    DATEINAME_IM_ARCHIV,
    DATEINAME_OHNE_ENDUNG,
    DATEIENDUNG,
    PFAD_IM_ARCHIV,
    DATEIGROESSE_BYTES,
    KOMPRIMIERTE_GROESSE_BYTES,
    GEAENDERT_AM,
    VOLLSTAENDIGER_PFAD,
]

def find_column(columns: Iterable[Any], german_name: str) -> str | None:
    available = {str(value): str(value) for value in columns}
    canonical = service_column_name(german_name)
    legacy = canonical.removeprefix(SERVICE_PREFIX)
    return available.get(canonical) or available.get(german_name) or available.get(legacy)


def zip_archive_path_column(columns: Iterable[Any]) -> str | None:
    columns = tuple(columns)
    return find_column(columns, ARCHIVPFAD) or find_column(columns, VOLLSTAENDIGER_PFAD)


def is_file_reference_schema(columns: Iterable[Any]) -> bool:
    available = {str(value).strip().casefold() for value in columns if str(value).strip()}
    full_path = VOLLSTAENDIGER_PFAD.casefold()
    archive_path = ARCHIVPFAD.casefold()
    member_path = PFAD_IM_ARCHIV.casefold()
    def present(name: str) -> bool:
        return name in available or name.removeprefix(SERVICE_PREFIX.casefold()) in available
    return present(full_path) or (present(archive_path) and present(member_path))


def system_source_columns(
    settings: dict[str, Any], data_columns: Iterable[Any] = (),
) -> list[str]:
    result: list[str] = []
    if settings.get("add_source_file_column"):
        result.append(QUELLDATEI)
    if settings.get("add_source_path_column"):
        result.append(QUELLPFAD)
    if settings.get("add_source_sheet_column"):
        result.append(QUELLBLATT)
    if settings.get("add_source_table_column"):
        result.append(QUELLTABELLE)
    return list(service_column_aliases(data_columns, result).values())



def normalize_system_boolean_columns(frame: Any) -> Any:
    try:
        import pandas as pd
    except ImportError:
        return frame
    if not isinstance(frame, pd.DataFrame):
        return frame
    boolean_columns = [
        column for name in (DATEI_VORHANDEN, DATEI_VERSTECKT, PDF_VERSCHLUESSELT, TEXTSCHICHT_VORHANDEN, OCR_SCHICHT_ERKANNT, EINGEBETTETE_DATEIEN_VORHANDEN, BARCODE_VORHANDEN)
        for column in [find_column(frame.columns, name)] if column
    ]
    if not boolean_columns:
        return frame

    def to_bool(value: Any) -> bool:
        if pd.isna(value):
            return False
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in {0, 1}:
            return bool(value)
        text = str(value).strip().casefold()
        if text in {"true", "1", "yes", "ja", "wahr"}:
            return True
        if text in {"false", "0", "no", "nein", "falsch", ""}:
            return False
        return bool(value)

    result = frame.copy()
    for column in boolean_columns:
        result[column] = result[column].map(to_bool).astype(bool)
    return result
