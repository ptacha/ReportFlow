from __future__ import annotations

from .system_columns import DATEINAME, SEITE, VOLLSTAENDIGER_PFAD, service_column_name

"""Optional, read-only PDF inspection levels and stable output schemas."""

PDF_DEPTHS: tuple[tuple[int, str, str], ...] = (
    (0, "Nur Seitenprüfungen", "Grunddaten je PDF und aktivierte Seitenprüfungen"),
    (1, "Standard", "ReportFlow: PDF-Version, Seiten, XMP/PDF/A-Angabe, Text/OCR und eingebettete Dateien"),
    (2, "Struktur", "Standard + qpdf: PDF-Struktur, XRef-Warnungen, Verschlüsselung und Linearisation"),
    (3, "Inhalt", "Struktur + Poppler: Tagged PDF, Formulare, JavaScript, Schriften und Bildauflösungen"),
    (4, "Signaturen", "Inhalt + Poppler: Anzahl und technische Prüfung digitaler Signaturen"),
    (5, "Vollständig", "Signaturen + einzelne PDF-Anlagen: Dateityp, Größe, PDF-Version und laut XMP deklarierter Standard; keine PDF/A-Validierung"),
)

PDF_IMAGE_PIXEL_SIZE = service_column_name("Bildgröße in Pixeln")
PDF_PAGE_BYTE_SIZE = service_column_name("Seitengröße in Bytes")
PDF_PAGE_CM_SIZE = service_column_name("Seitengröße in cm")
PDF_PAGE_FORMAT = service_column_name("Seitenformat")
PDF_IMAGE_DPI = service_column_name("Bildauflösung im PDF (DPI)")
PDF_IMAGE_CM_SIZE = service_column_name("Bildgröße im PDF in cm")
PDF_FRAME_PAGE_SUMMARY = service_column_name("Seiten mit schwarzem Rahmen")
PDF_FRAME_FINDING = service_column_name("Befund")
PDF_FRAME_POSITION = service_column_name("Position")
PDF_FRAME_WIDTH_MM = service_column_name("Breite in mm")
PDF_FRAME_LENGTH_MM = service_column_name("Sichtbare Länge in mm")
PDF_FRAME_COVERAGE_PERCENT = service_column_name("Abdeckung in %")
PDF_FRAME_EDGE_OFFSET_MM = service_column_name("Abstand zum Rand in mm")
PDF_FRAME_START_MM = service_column_name("Beginn entlang der Kante in mm")

_PDF_FRAME_MEASUREMENTS = (
    PDF_FRAME_WIDTH_MM, PDF_FRAME_LENGTH_MM, PDF_FRAME_COVERAGE_PERCENT, PDF_FRAME_EDGE_OFFSET_MM, PDF_FRAME_START_MM,
)
PDF_FRAME_DETAIL_COLUMNS = (
    DATEINAME, VOLLSTAENDIGER_PFAD, SEITE, PDF_FRAME_FINDING, PDF_FRAME_POSITION, *_PDF_FRAME_MEASUREMENTS,
)
PDF_FRAME_DETAIL_TYPES = {SEITE: "integer", **dict.fromkeys(_PDF_FRAME_MEASUREMENTS, "float")}

PDF_EXTENDED_COLUMNS: tuple[str, ...] = (
    service_column_name("PDF/A-Hauptdokument laut XMP"),
    service_column_name("QPDF-Prüfstatus"), service_column_name("QPDF-Meldungen"), service_column_name("QPDF-linearisiert"),
    service_column_name("Poppler-Prüfstatus"), service_column_name("Tagged PDF"), service_column_name("Formular"), service_column_name("JavaScript vorhanden"),
    service_column_name("Anzahl Schriftarten"), service_column_name("Nicht eingebettete Schriftarten"), service_column_name("Schriftarten ohne ToUnicode"),
    service_column_name("Anzahl Bilder"), service_column_name("Minimale Bildauflösung (DPI)"), service_column_name("Maximale Bildauflösung (DPI)"),
    service_column_name("Anzahl Signaturen"), service_column_name("Signaturprüfung"), service_column_name("Signaturinformationen"),
    service_column_name("PDF/A-Anlagen laut XMP"), service_column_name("Anzahl PDF-Anlagen"), service_column_name("Anlagen-Prüfstatus"),
)
PDF_EXTENDED_INTEGER_TYPES = {
    name: "integer" for name in (
        service_column_name("Anzahl Schriftarten"), service_column_name("Nicht eingebettete Schriftarten"), service_column_name("Schriftarten ohne ToUnicode"),
        service_column_name("Anzahl Bilder"), service_column_name("Minimale Bildauflösung (DPI)"), service_column_name("Maximale Bildauflösung (DPI)"),
        service_column_name("Anzahl Signaturen"), service_column_name("Anzahl PDF-Anlagen"),
    )
}
PDF_ATTACHMENT_COLUMNS: tuple[str, ...] = (
    service_column_name("Hauptdokument"), service_column_name("Vollständiger Pfad Hauptdokument"), service_column_name("Anlage"), service_column_name("Dateityp"),
    service_column_name("Dateigröße in Bytes"), service_column_name("PDF-Version Anlage"), service_column_name("PDF/A-Profil Anlage laut XMP"), service_column_name("Anlagenstatus"),
)


def pdf_depth(settings: dict | None) -> int:
    try:
        value = (settings or {}).get("pdf_analysis_depth", 1)
        if isinstance(value, bool):
            return 1
        depth = int(value)
        return 0 if depth == 0 else max(1, min(5, depth))
    except (ValueError, TypeError):
        return 1


def pdf_page_checks_error(settings: dict | None) -> str:
    options = settings or {}
    if options.get("pdf_check_black_frame"):
        from .pdf_frame_check import pdf_frame_page_range

        try:
            pdf_frame_page_range(options, 1)
        except ValueError as exc:
            return str(exc)
    elif pdf_depth(options) == 0 and not (
        options.get("pdf_include_page_overview") or options.get("pdf_check_blank_pages")
    ):
        return "Eine Seitenübersicht oder mindestens eine Seitenprüfung auswählen"
    return ""


def pdf_attachment_output(step: dict) -> str:
    if str(step.get("type", "")) != "pdf_page_count" or pdf_depth(step.get("settings")) < 5:
        return ""
    output = str(step.get("output", "") or "").strip()
    return f"{output}__Anlagen" if output else ""


def pdf_frame_detail_output(step: dict) -> str:
    if step.get("type") != "pdf_page_count" or not (step.get("settings") or {}).get("pdf_check_black_frame"):
        return ""
    output = str(step.get("output") or "").strip()
    return f"{output}__Rahmendetails" if output else ""


def pdf_result_columns(settings: dict | None) -> list[str]:
    from .system_columns import FEHLERMELDUNG, LESESTATUS, PDF_PAGE_COUNT_SCHEMA, SEITENANZAHL

    depth = pdf_depth(settings)
    if depth == 0:
        columns = [DATEINAME, VOLLSTAENDIGER_PFAD, SEITENANZAHL, LESESTATUS, FEHLERMELDUNG]
    else:
        columns = list(PDF_PAGE_COUNT_SCHEMA)
    if (settings or {}).get("pdf_check_black_frame"):
        columns.insert(columns.index(LESESTATUS), PDF_FRAME_PAGE_SUMMARY)
    if depth > 1:
        columns.extend(PDF_EXTENDED_COLUMNS)
    return columns


def pdf_barcode_result_columns(settings: dict | None) -> list[str]:
    from .system_columns import PDF_BARCODE_SCHEMA
    columns = list(PDF_BARCODE_SCHEMA)
    if (settings or {}).get("pdf_limit_page_size", False):
        columns.insert(columns.index(SEITE) + 1, PDF_PAGE_BYTE_SIZE)
    if (settings or {}).get("pdf_include_page_sizes", True):
        columns.extend((PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT, PDF_IMAGE_PIXEL_SIZE, PDF_IMAGE_DPI, PDF_IMAGE_CM_SIZE))
    return columns
