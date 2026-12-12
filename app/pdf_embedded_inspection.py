from __future__ import annotations

from .system_columns import service_column_name

"""Bounded, read-only declared PDF profiles of embedded files."""

from io import BytesIO
from pathlib import PurePath
from typing import Any

from .pdf_analysis import declared_pdf_standard, extract_xmp_pairs, pdf_version
from .pdf_analysis_levels import PDF_ATTACHMENT_COLUMNS

MAX_INSPECT_ATTACHMENT_BYTES = 64 * 1024 * 1024
MAX_INSPECT_ATTACHMENTS = 500


def _attachment_type(filename: str, content: bytes) -> str:
    if content.startswith(b"%PDF-"):
        return "PDF"
    if content.startswith(b"PK\x03\x04"):
        return "ZIP"
    if content.startswith((b"II*\x00", b"MM\x00*")):
        return "TIFF"
    if content.lstrip()[:100].startswith((b"<?xml", b"<")):
        return "XML" if filename.lower().endswith(".xml") else "Text"
    return PurePath(filename.replace("\\", "/")).suffix.lstrip(".").upper() or "Unbekannt"


def analyse_attachments(reader: Any, parent_name: str, parent_path: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from pypdf import PdfReader

    rows: list[dict[str, Any]] = []
    profiles: list[str] = []
    pdf_count = 0
    truncated = False
    limited = False
    for index, attachment in enumerate(reader.attachment_list):
        if index >= MAX_INSPECT_ATTACHMENTS:
            truncated = True
            break
        name = str(getattr(attachment, "name", "") or f"Anlage_{index + 1}").replace("\n", " ").replace("\r", " ")
        declared_size = getattr(attachment, "size", None)
        details: dict[str, Any] = {
            service_column_name("Hauptdokument"): parent_name, service_column_name("Vollständiger Pfad Hauptdokument"): parent_path,
            service_column_name("Anlage"): name, service_column_name("Dateityp"): "", service_column_name("Dateigröße in Bytes"): None,
            service_column_name("PDF-Version Anlage"): "", service_column_name("PDF/A-Profil Anlage laut XMP"): "", service_column_name("Anlagenstatus"): "",
        }
        if isinstance(declared_size, int) and declared_size > MAX_INSPECT_ATTACHMENT_BYTES:
            limited = True
            details[service_column_name("Anlagenstatus")] = "Zu groß für Detailprüfung"
            details[service_column_name("Dateigröße in Bytes")] = declared_size
            details[service_column_name("Dateityp")] = PurePath(name).suffix.lstrip(".").upper() or "Unbekannt"
            if details[service_column_name("Dateityp")] == "PDF":
                pdf_count += 1
            rows.append(details)
            continue
        try:
            data = attachment.content
            if not isinstance(data, bytes):
                data = bytes(data)
            details[service_column_name("Dateigröße in Bytes")] = len(data)
            details[service_column_name("Dateityp")] = _attachment_type(name, data[:128])
            if details[service_column_name("Dateityp")] == "PDF":
                pdf_count += 1
            if len(data) > MAX_INSPECT_ATTACHMENT_BYTES:
                limited = True
                details[service_column_name("Anlagenstatus")] = "Zu groß für Detailprüfung"
            elif details[service_column_name("Dateityp")] == "PDF":
                embedded_reader = PdfReader(BytesIO(data), strict=False)
                if embedded_reader.is_encrypted and not embedded_reader.decrypt(""):
                    raise ValueError("PDF-Anlage ist kennwortgeschützt und konnte nicht entschlüsselt werden")
                # XMP extraction tolerates unreadable metadata. Verify that the
                # document catalog itself is readable before claiming success.
                embedded_reader.root_object
                details[service_column_name("PDF-Version Anlage")] = pdf_version(embedded_reader)
                xmp, pairs = extract_xmp_pairs(embedded_reader)
                del xmp
                profile = declared_pdf_standard(embedded_reader, pairs)
                details[service_column_name("PDF/A-Profil Anlage laut XMP")] = profile
                details[service_column_name("Anlagenstatus")] = "Deklaration gelesen" if profile else "Kein Profil deklariert"
                if profile and profile not in profiles:
                    profiles.append(profile)
            else:
                details[service_column_name("Anlagenstatus")] = "Typ erkannt"
        except Exception as exc:
            details[service_column_name("Anlagenstatus")] = f"Lesefehler: {str(exc)[:180]}"
        rows.append(details)
    has_errors = any(str(row[service_column_name("Anlagenstatus")]).startswith("Lesefehler:") for row in rows)
    summary = {
        service_column_name("PDF/A-Anlagen laut XMP"): "; ".join(profiles) if profiles else "Keine deklariert",
        service_column_name("Anzahl PDF-Anlagen"): pdf_count,
        service_column_name("Anlagen-Prüfstatus"): (
            "Fehler" if has_errors else "Begrenzt" if truncated or limited else "Geprüft" if rows else "Keine Anlagen"
        ),
    }
    return rows, summary
