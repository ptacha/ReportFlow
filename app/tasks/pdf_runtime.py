from __future__ import annotations

from ..system_columns import service_column_name

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ..core.diagnostics import log_ignored_exception
from ..core.execution import StepOutcome, ScenarioCancelled
from ..pdf_analysis_levels import (
    PDF_ATTACHMENT_COLUMNS, PDF_EXTENDED_INTEGER_TYPES, PDF_FRAME_COVERAGE_PERCENT, PDF_FRAME_DETAIL_COLUMNS,
    PDF_FRAME_DETAIL_TYPES, PDF_FRAME_EDGE_OFFSET_MM, PDF_FRAME_FINDING, PDF_FRAME_LENGTH_MM, PDF_FRAME_PAGE_SUMMARY,
    PDF_FRAME_POSITION, PDF_FRAME_START_MM, PDF_FRAME_WIDTH_MM, PDF_IMAGE_CM_SIZE, PDF_IMAGE_DPI,
    PDF_IMAGE_PIXEL_SIZE, PDF_PAGE_BYTE_SIZE, PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT,
    pdf_attachment_output, pdf_barcode_result_columns, pdf_depth, pdf_frame_detail_output, pdf_page_checks_error,
    pdf_result_columns,
)
from ..pdf_barcode_options import BARCODE_TYPE_KEYS, barcode_page_limit_kb
from ..pdf_embedded_inspection import analyse_attachments
from ..pdf_external_tools import selected_pdf_tools, examine_pdf_externally
from ..pdf_frame_check import read_pdf_frame_check
from ..pdf_page_inventory import (
    PDF_PAGE_INVENTORY_TYPES, pdf_page_inventory_columns, pdf_page_inventory_enabled,
    pdf_page_inventory_frame, pdf_page_inventory_output, read_pdf_page_inventory,
)

import pandas as pd

from ..barcode_pdf import BarcodeScanResult, scan_pdf_barcodes
from ..barcode_progress import barcode_source_label
from ..barcode_result_order import BarcodeResultOrder
from ..disk_table import DiskTableRef
from ..zip_pdf_source import PdfSource, materialized_pdf_source, pdf_source
from ..pdf_worker_scope import pdf_worker_zip_scope, pdf_mapped_results, pdf_output_guard
from uuid import uuid4
from ..pdf_analysis import attachment_names, declared_pdf_standard, detect_text_and_ocr_layers, extract_xmp_pairs, metadata_value, pdf_version
from ..pdf_analysis_progress import PdfAnalysisProgress
from ..system_columns import (
    ANZAHL_BARCODES, ANZAHL_EINGEBETTETER_DATEIEN, BARCODE_NR, BARCODE_VORHANDEN,
    DATEINAME, DEKLARIERTER_PDF_STANDARD,
    EINGEBETTETE_DATEIEN_VORHANDEN, EINGEBETTETE_DATEINAMEN, FEHLERMELDUNG,
    LESESTATUS, OCR_SCHICHT_ERKANNT, PDF_AUTOR, PDF_BETREFF, PDF_ERSTELLER,
    PDF_ERSTELLT_AM, PDF_GEAENDERT_AM, PDF_PAGE_COUNT_SCHEMA, PDF_PRODUZENT,
    PDF_SCHLUESSELWOERTER, PDF_TITEL, PDF_VERSCHLUESSELT, PDF_VERSION,
    SEITE, SEITENANZAHL, TEXTSCHICHT_VORHANDEN, VOLLSTAENDIGER_PFAD, XMP_METADATEN,
    normalize_system_boolean_columns,
)
from .pdf_barcode_results import barcode_result_row

if TYPE_CHECKING:
    from ..pdf_edge_strips import PdfEdgeStrip


def _pdf_processes_worthwhile(paths: list[PdfSource | Path], *, minimum_files: int, minimum_bytes: int) -> bool:
    if len(paths) >= max(minimum_files * 4, 40):
        return True
    if len(paths) < minimum_files:
        return False
    total = 0
    for path in paths:
        try:
            total += Path(path.physical_source if isinstance(path, PdfSource) else path).stat().st_size
        except OSError:
            continue
        if total >= minimum_bytes:
            return True
    return False


def _pdf_barcode_worker(payload: tuple[str | PdfSource, dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, bool, str]:
    with pdf_worker_zip_scope(str(payload[1].get("_zip_operation", ""))):
        return _pdf_barcode_read(payload)


def _pdf_barcode_read(payload: tuple[str | PdfSource, dict[str, Any]]) -> tuple[list[dict[str, Any]], bool, bool, str]:
    path = payload[0] if isinstance(payload[0], PdfSource) else pdf_source(payload[0])
    settings = payload[1]
    include_page_sizes = bool(settings.get("pdf_include_page_sizes", True))
    check = settings.get("_cancel_check") or (lambda: None)
    try:
        with materialized_pdf_source(path, check_cancelled=check) as local_pdf:
            result: BarcodeScanResult = scan_pdf_barcodes(local_pdf, settings)
        check()
        raw_warning = str(result.warning or "")
        warning = f"{path.name}: {raw_warning}" if raw_warning else ""
        if not result.pages:
            return ([
                barcode_result_row(
                    path,
                    page_count=result.page_count,
                    page=None,
                    present=False,
                    count=0,
                    number=None,
                    status="Teilweise",
                    message=warning or "Im gewählten Seitenbereich ist keine Seite verfügbar",
                )
            ], True, False, warning)

        rows: list[dict[str, Any]] = []
        has_barcodes = False
        ambiguous_pages: list[str] = []
        for page_result in result.pages:
            page_dimensions: dict[str, str | int] = {}
            if page_result.page_size_bytes is not None:
                page_dimensions[PDF_PAGE_BYTE_SIZE] = page_result.page_size_bytes
            if include_page_sizes:
                pixels, dpi, centimetres = page_result.source_image_values
                page_dimensions.update({
                    PDF_IMAGE_PIXEL_SIZE: pixels,
                    PDF_PAGE_CM_SIZE: page_result.page_size_cm,
                    PDF_PAGE_FORMAT: page_result.page_format,
                    PDF_IMAGE_DPI: dpi,
                    PDF_IMAGE_CM_SIZE: centimetres,
                })
            codes = list(page_result.codes)
            count = len(codes)
            if not codes:
                status = "Teilweise" if warning else "Kein Barcode erkannt"
                message = warning
                if page_result.skip_reason:
                    status, message = "Übersprungen", page_result.skip_reason
                elif page_result.page_error:
                    status, message = "Fehler", page_result.page_error
                rows.append(
                    barcode_result_row(
                        path,
                        page_count=result.page_count,
                        page=page_result.page,
                        present=False,
                        count=0,
                        number=None,
                        status=status,
                        message=message,
                        page_dimensions=page_dimensions,
                    )
                )
                continue
            has_barcodes = True
            if any(code.get("orientation_candidates") for code in codes):
                ambiguous_pages.append(str(page_result.page))
            for number, code in enumerate(codes, start=1):
                status = "Teilweise" if warning else "Erfolgreich"
                message = warning
                if candidates := code.get("orientation_candidates"):
                    status = "Mehrdeutig"
                    detail = f"Leserichtung mehrdeutig. Mögliche Barcode-Werte sind {candidates}"
                    message = " ".join(part for part in (detail, warning) if part)
                rows.append(
                    barcode_result_row(
                        path,
                        page_count=result.page_count,
                        page=page_result.page,
                        present=True,
                        count=count,
                        number=number,
                        barcode_type=str(code.get("type", "")),
                        barcode_value=str(code.get("value", "")),
                        status=status,
                        message=message,
                        page_dimensions=page_dimensions,
                    )
                )
        if ambiguous_pages:
            pages = ", ".join(ambiguous_pages)
            note = f"{path.name}: Mehrdeutige Leserichtung bei beschädigten Barcodes auf Seite(n) {pages}"
            warning = " ".join(part for part in (warning, note) if part)
        return rows, True, has_barcodes, warning
    except ScenarioCancelled:
        raise
    except Exception as exc:
        row = barcode_result_row(
            path,
            page_count=0,
            page=None,
            present=False,
            count=0,
            number=None,
            status="Fehler",
            message=str(exc),
        )
        return [row], False, False, f"Barcode-Prüfung fehlgeschlagen: {path.name}: {exc}"


def _pdf_analysis_worker(path_value: str | tuple[str | PdfSource, dict[str, Any]]) -> tuple:
    settings = path_value[1] if isinstance(path_value, tuple) else {}
    with pdf_worker_zip_scope(str(settings.get("_zip_operation", ""))):
        return _pdf_analysis_read(path_value)


_PDF_FRAME_FINDINGS = {
    "closed_frame": "Geschlossener Rahmen",
    "interrupted_frame": "Rahmen mit Unterbrechungen",
    "corner": "Schwarzer Winkel",
    "strip": "Einzelner Randstreifen",
}
_PDF_FRAME_POSITIONS = {
    "top": "oben", "right": "rechts", "bottom": "unten", "left": "links",
    "top_left": "oben links", "top_right": "oben rechts",
    "bottom_left": "unten links", "bottom_right": "unten rechts",
}


def _pdf_frame_detail_rows(path: PdfSource, findings: list[tuple[int, PdfEdgeStrip]]) -> list[dict[str, Any]]:
    rows = []
    for number, strip in findings:
        position = _PDF_FRAME_POSITIONS[strip.position or strip.side]
        if strip.position:
            axis = "waagerecht" if strip.side in {"top", "bottom"} else "senkrecht"
            position = f"{position}, {axis}"
        rows.append({
            DATEINAME: path.name, VOLLSTAENDIGER_PFAD: path.path, SEITE: number,
            PDF_FRAME_FINDING: _PDF_FRAME_FINDINGS[strip.kind], PDF_FRAME_POSITION: position,
            PDF_FRAME_WIDTH_MM: round(strip.width_mm, 1),
            PDF_FRAME_LENGTH_MM: round(strip.length_mm, 1),
            PDF_FRAME_COVERAGE_PERCENT: round(strip.coverage_percent, 1),
            PDF_FRAME_EDGE_OFFSET_MM: round(strip.edge_offset_mm, 1),
            PDF_FRAME_START_MM: round(strip.start_mm, 1),
        })
    return rows


def _pdf_analysis_read(path_value: str | tuple[str | PdfSource, dict[str, Any]]) -> tuple:
    settings = path_value[1] if isinstance(path_value, tuple) else {}
    path_string = path_value[0] if isinstance(path_value, tuple) else path_value
    depth = pdf_depth(settings)
    include_pages = pdf_page_inventory_enabled(settings)
    include_frame = bool(settings.get("pdf_check_black_frame"))
    check = settings.get("_cancel_check") or (lambda: None)

    path = path_string if isinstance(path_string, PdfSource) else pdf_source(path_string)
    attachments: list[dict[str, Any]] = []
    page_rows: list[dict[str, Any]] = []
    frame_rows: list[dict[str, Any]] = []
    extensions: dict[str, Any] = {}
    encrypted = False
    page_count: int | str = ""
    frame_summary = ""
    version = ""
    text_layer = False
    ocr_layer = False
    embedded_names: list[str] = []
    title = author = subject = keywords = creator = producer = ""
    pdf_created = pdf_modified = declared_standard = xmp_metadata = ""
    status = "Erfolgreich"
    error_parts: list[str] = []
    warning = ""
    ok = False
    share_local_snapshot = depth > 1 or include_pages or (depth == 1 and include_frame)
    try:
        with materialized_pdf_source(
            path, snapshot_network=share_local_snapshot, check_cancelled=check,
        ) as local_pdf:
            if depth:
                from pypdf import PdfReader

                with local_pdf.open("rb") as handle:
                    reader = PdfReader(handle, strict=False)
                    encrypted = bool(reader.is_encrypted)
                    version = pdf_version(reader)
                    if encrypted:
                        try:
                            reader.decrypt("")
                        except Exception as exc:
                            log_ignored_exception(f"PDF-Entschlüsselung ohne Kennwort ist fehlgeschlagen: {path}", exc)
                    page_count = len(reader.pages)
                    metadata = None
                    try:
                        metadata = reader.metadata
                    except Exception as exc:
                        error_parts.append(f"Metadaten: {exc}")
                    title = metadata_value(metadata, "title")
                    author = metadata_value(metadata, "author")
                    subject = metadata_value(metadata, "subject")
                    keywords = metadata_value(metadata, "keywords")
                    creator = metadata_value(metadata, "creator")
                    producer = metadata_value(metadata, "producer")
                    pdf_created = metadata_value(metadata, "creation_date")
                    pdf_modified = metadata_value(metadata, "modification_date")
                    try:
                        embedded_names = attachment_names(reader)
                    except Exception as exc:
                        error_parts.append(f"Eingebettete Dateien: {exc}")
                    try:
                        xmp_metadata, xmp_pairs = extract_xmp_pairs(reader)
                        declared_standard = declared_pdf_standard(reader, xmp_pairs)
                    except Exception as exc:
                        error_parts.append(f"XMP: {exc}")
                    try:
                        text_layer, ocr_layer = detect_text_and_ocr_layers(reader)
                    except Exception as exc:
                        error_parts.append(f"Text-/OCR-Schicht: {exc}")
                    if depth >= 5:
                        try:
                            attachments, summary = analyse_attachments(reader, path.name, path.path)
                            extensions.update(summary)
                            inspection_status = str(summary.get(service_column_name("Anlagen-Prüfstatus"), ""))
                            if inspection_status in {"Fehler", "Begrenzt"}:
                                details = [
                                    f"{item.get(service_column_name('Anlage'), '')}: {item.get(service_column_name('Anlagenstatus'), '')}"
                                    for item in attachments
                                    if str(item.get(service_column_name("Anlagenstatus"), "")).startswith(("Lesefehler:", "Zu groß"))
                                ]
                                if inspection_status == "Begrenzt":
                                    details.append("Anlagenprüfung wegen Größen- oder Anzahlgrenze unvollständig")
                                error_parts.append("Anlagenanalyse: " + "; ".join(details or ["Prüfung unvollständig"]))
                        except Exception as exc:
                            extensions[service_column_name("Anlagen-Prüfstatus")] = "Fehler"
                            error_parts.append(f"Anlagenanalyse: {str(exc)[:250]}")
            if include_frame:
                try:
                    findings: list[tuple[int, PdfEdgeStrip]] = []
                    total_pages, matches, checked, frame_errors = read_pdf_frame_check(
                        local_pdf, settings, check, details=findings,
                    )
                    frame_rows = _pdf_frame_detail_rows(path, findings)
                    if page_count == "":
                        page_count = total_pages
                    elif total_pages != page_count:
                        error_parts.append("Rahmenprüfung: Abweichende Seitenanzahl erkannt")
                    if checked:
                        frame_summary = f"{matches} von {checked}"
                    error_parts.extend(f"Rahmenprüfung: {error}" for error in frame_errors)
                except ScenarioCancelled:
                    raise
                except (ImportError, OSError, RuntimeError, ValueError, MemoryError) as exc:
                    error_parts.append(f"Rahmenprüfung: {str(exc)[:250]}")
            if include_pages:
                try:
                    page_rows, failed_pages = read_pdf_page_inventory(local_pdf, path, settings, check)
                    if failed_pages:
                        error_parts.append(f"Seitenübersicht: Unvollständig geprüfte Seiten: {failed_pages}")
                    if page_count == "":
                        page_count = page_rows[0][SEITENANZAHL] if page_rows else 0
                    elif page_rows and page_rows[0][SEITENANZAHL] != page_count:
                        error_parts.append("Seitenübersicht: Abweichende Seitenanzahl erkannt")
                except ScenarioCancelled:
                    raise
                except (ImportError, OSError, RuntimeError, ValueError, MemoryError) as exc:
                    error_parts.append(f"Seitenübersicht: {str(exc)[:250]}")
            if depth >= 2:
                extensions[service_column_name("PDF/A-Hauptdokument laut XMP")] = declared_standard
                try:
                    check()
                    extensions.update(examine_pdf_externally(local_pdf, settings))
                    check()
                except ScenarioCancelled:
                    raise
                except Exception as exc:
                    error_parts.append(f"Externe PDF-Prüfung: {str(exc)[:250]}")
        check()
        ok = page_count != ""
        if not ok:
            status = "Fehler"
            warning = f"PDF konnte nicht gelesen werden: {path.name}: " + "; ".join(error_parts)
        elif error_parts:
            status = "Teilweise"
            warning = f"PDF-Analyse unvollständig: {path.name}: " + "; ".join(error_parts)
    except ScenarioCancelled:
        raise
    except Exception as exc:
        status = "Fehler"
        error_parts.append(str(exc))
        warning = f"PDF konnte nicht gelesen werden: {path.name}: {exc}"
    row = {
        DATEINAME: path.name, VOLLSTAENDIGER_PFAD: path.path,
        SEITENANZAHL: page_count, PDF_VERSCHLUESSELT: bool(encrypted), PDF_VERSION: version,
        TEXTSCHICHT_VORHANDEN: bool(text_layer), OCR_SCHICHT_ERKANNT: bool(ocr_layer),
        EINGEBETTETE_DATEIEN_VORHANDEN: bool(embedded_names), ANZAHL_EINGEBETTETER_DATEIEN: len(embedded_names),
        EINGEBETTETE_DATEINAMEN: "; ".join(embedded_names), PDF_TITEL: title, PDF_AUTOR: author,
        PDF_BETREFF: subject, PDF_SCHLUESSELWOERTER: keywords, PDF_ERSTELLER: creator, PDF_PRODUZENT: producer,
        PDF_ERSTELLT_AM: pdf_created, PDF_GEAENDERT_AM: pdf_modified, DEKLARIERTER_PDF_STANDARD: declared_standard,
        XMP_METADATEN: xmp_metadata, LESESTATUS: status, FEHLERMELDUNG: "; ".join(part for part in error_parts if part),
    }
    if include_frame:
        row[PDF_FRAME_PAGE_SUMMARY] = frame_summary
    if depth == 0:
        row = {name: row[name] for name in pdf_result_columns(settings)}
    if depth > 1:
        resolved = settings.get("_resolved_tools")
        if not isinstance(resolved, dict):
            resolved = selected_pdf_tools(settings)
        # A failed base PDF read may skip the external inspection. Keep every
        # status cell informative and never claim that a check passed.
        if service_column_name("QPDF-Prüfstatus") not in extensions:
            extensions[service_column_name("QPDF-Prüfstatus")] = (
                "Nicht durchgeführt" if resolved.get("qpdf") else "Nicht verfügbar"
            )
        if depth < 4:
            # The schema includes this column from level 2 onward, although
            # signature inspection begins only at level 4.
            extensions[service_column_name("Signaturprüfung")] = "Nicht geprüft (Prüftiefe unter Signaturen)"
        elif service_column_name("Signaturprüfung") not in extensions:
            extensions[service_column_name("Signaturprüfung")] = (
                "Prüfung nicht durchgeführt" if resolved.get("pdfsig") else "Nicht verfügbar"
            )
        row.update(extensions)
    if include_frame:
        return row, ok, warning, attachments, page_rows, frame_rows
    if include_pages:
        return row, ok, warning, attachments, page_rows
    if depth > 1:
        return row, ok, warning, attachments
    return row, ok, warning


_PDF_BARCODE_INTEGER_TYPES = {
    SEITENANZAHL: "integer", SEITE: "integer",
    ANZAHL_BARCODES: "integer", BARCODE_NR: "integer",
}
_PDF_ANALYSIS_INTEGER_TYPES = {
    SEITENANZAHL: "integer", ANZAHL_EINGEBETTETER_DATEIEN: "integer",
}


def _typed_pdf_frame(rows: list[dict[str, Any]], columns: list[str], kinds: dict[str, str]) -> pd.DataFrame:
    frame = normalize_system_boolean_columns(pd.DataFrame(rows, columns=columns))
    for column in kinds:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("Int64")
    return frame


class PdfTaskRuntimeMixin:
    def _pdf_barcode_scan(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {}) or {}
        if not any(bool(settings.get(key, False)) for key in BARCODE_TYPE_KEYS):
            raise ValueError("Mindestens einen Barcode-Typ auswählen")
        limit_kb = barcode_page_limit_kb(settings)

        paths = self._pdf_sources(step)
        if not paths:
            raise FileNotFoundError("Keine PDF-Dateien gefunden. Dateiliste und Ordner prüfen")

        columns = pdf_barcode_result_columns(settings)
        integer_types = dict(_PDF_BARCODE_INTEGER_TYPES)
        if limit_kb is not None:
            integer_types[PDF_PAGE_BYTE_SIZE] = "integer"
        table_name = self._store().new_name(str(step.get("output") or "pdf_barcodes"))
        with pdf_output_guard(self._store(), table_name):
            created = False
            batch: list[dict[str, Any]] = []
            successful_files = 0
            files_with_barcodes = 0
            total_barcodes = 0
            size_skipped_pages = 0
            total = len(paths)
            processed_files = 0

            use_processes = (
                self.parallel_workers > 1
                and not self.preview_mode
                and _pdf_processes_worthwhile(paths, minimum_files=4, minimum_bytes=2 * 1024 * 1024)
            )
            if use_processes:
                self._log(f"PDF-Barcodeanalyse verwendet {self.parallel_workers} parallele Prozesse")
            self._report_task_progress(0, total, f"PDF-Barcodes: 0/{total}")

            work_settings = {**settings, "_zip_operation": uuid4().hex} if use_processes else {**settings, "_cancel_check": self._check_cancelled}

            def trace_payloads():
                for number, path in enumerate(paths, start=1):
                    self._check_cancelled()
                    # At x1 this is the current PDF; with x3/x6/x9 the next PDFs
                    # can already be queued by the bounded parallel mapper.
                    status = "eingeplant" if use_processes else "wird geprüft"
                    self._log(
                        f"PDF-Barcodeanalyse: Datei {number}/{total} {status} | "
                        f"{barcode_source_label(path)}"
                    )
                    if not use_processes:
                        self._report_task_progress(
                            processed_files, total, f"PDF {number}/{total}: {path.name}"
                        )
                    yield (path if path.archive else path.path), dict(work_settings)

            # The scanner may finish PDFs in any order.  Spool later documents to
            # disk until the earlier ones arrive; SQLite rows keep input order and
            # the GUI still receives completion progress immediately.
            mapper = self._parallel_process_map if use_processes else self._parallel_map
            options = {"completed_first": True} if use_processes else {}
            with TemporaryDirectory(prefix="ReportFlow_PDF_Results_") as spool, pdf_mapped_results(
                mapper, _pdf_barcode_worker, trace_payloads(), **options
            ) as mapped:
                ordered_rows = BarcodeResultOrder(Path(spool))
                results = mapped if use_processes else enumerate(mapped, start=1)
                for position, (rows, ok, has_barcodes, warning) in results:
                    self._check_cancelled()
                    if warning:
                        self._warn(warning)
                    if ok:
                        successful_files += 1
                    if has_barcodes:
                        files_with_barcodes += 1
                        total_barcodes += sum(1 for row in rows if bool(row.get(BARCODE_VORHANDEN)))
                    if limit_kb is not None:
                        size_skipped_pages += sum(1 for row in rows if row.get(LESESTATUS) == "Übersprungen")
                    for ready_rows in ordered_rows.accept(position, rows):
                        batch.extend(ready_rows)
                        if len(batch) >= self.chunk_size:
                            frame = _typed_pdf_frame(batch, columns, integer_types)
                            self._store().append_frame(
                                table_name, frame, create=not created,
                                logical_types=integer_types)
                            created = True
                            batch = []
                    processed_files += 1
                    self._log(
                        f"PDF-Barcodeanalyse: Datei {position}/{total} abgeschlossen "
                        f"| {'Erfolgreich' if ok else 'Fehler'} | {paths[position - 1].name}"
                    )
                    self._report_task_progress(
                        processed_files, total, f"PDF-Barcodes geprüft: {processed_files}/{total}"
                    )
                    if self._preview_limit_reached(processed_files):
                        break
                if not self.preview_mode:
                    ordered_rows.assert_complete(total)

            if batch:
                frame = _typed_pdf_frame(batch, columns, integer_types)
                self._store().append_frame(table_name, frame, create=not created, logical_types=integer_types)
                created = True
            if not created:
                self._store().append_frame(table_name, pd.DataFrame(columns=columns), create=True, logical_types=integer_types)
            if successful_files == 0:
                raise ValueError("Für keine PDF-Datei konnte der gewählte Seitenbereich auf Barcodes geprüft werden. Fehlerprotokoll prüfen")

            ref = self._store().ref(table_name)
            self._log(
                f"PDF-Barcodes: {processed_files} Dateien geprüft; {files_with_barcodes} mit Barcode; "
                f"{total_barcodes} Codes erkannt"
            )
            if size_skipped_pages:
                self._log(f"PDF-Barcodes: {size_skipped_pages} Seite(n) wegen des Größenlimits übersprungen")
            self._check_cancelled()
            self._check_cancelled()
            return ref

    def _pdf_page_count(self, step: dict[str, Any]) -> DiskTableRef | StepOutcome:
        settings = step.get("settings", {}) or {}
        check_error = pdf_page_checks_error(settings)
        if check_error:
            raise ValueError(check_error)
        depth = pdf_depth(settings)
        self._log("Ermitteln der PDF-Dateien für die Analyse...")
        self._report_task_progress(0, 0, "Ermitteln der PDF-Dateien...")
        paths = self._pdf_sources(step)
        if not paths:
            raise FileNotFoundError("Keine PDF-Dateien gefunden. Dateiliste und Ordner prüfen")
        status = PdfAnalysisProgress(paths, log=self._log, report=self._report_task_progress)
        status.start()

        tools = selected_pdf_tools(settings) if depth > 1 else {}
        if depth > 1:
            for binary in ("qpdf", "pdfinfo", "pdffonts", "pdfimages", "pdfsig"):
                if binary in tools:
                    location = tools[binary] or "Nicht verfügbar"
                    self._log(f"PDF-Werkzeug {binary}: {location}")
            self._log(f"PDF-Prüftiefe: {depth}/5; deklarierte PDF/A-Profile sind keine Validierung")
        work_settings = dict(settings)
        if depth > 1:
            work_settings["_resolved_tools"] = tools
        columns = pdf_result_columns(settings)
        kinds = {name: kind for name, kind in _PDF_ANALYSIS_INTEGER_TYPES.items() if name in columns}
        if depth > 1:
            kinds.update(PDF_EXTENDED_INTEGER_TYPES)
        table_name = self._store().new_name(str(step.get("output") or "pdf_analysis"))
        created = False
        batch: list[dict[str, Any]] = []
        attachment_output = pdf_attachment_output(step)
        attachment_table = self._store().new_name(attachment_output) if attachment_output else ""
        page_output = pdf_page_inventory_output(step)
        page_table = self._store().new_name(page_output) if page_output else ""
        frame_output = pdf_frame_detail_output(step)
        frame_table = self._store().new_name(frame_output) if frame_output else ""
        page_columns = pdf_page_inventory_columns(settings)
        page_preview_remaining = self._preview_limit()
        frame_preview_remaining = self._preview_limit()
        if page_table and page_preview_remaining is not None:
            work_settings["_page_inventory_preview_limit"] = page_preview_remaining
        with pdf_output_guard(self._store(), table_name, attachment_table, page_table, frame_table):
            attachments_created = False
            attachment_batch: list[dict[str, Any]] = []
            pages_created = False
            page_batch: list[dict[str, Any]] = []
            frames_created = False
            frame_batch: list[dict[str, Any]] = []
            successful = 0
            total = len(paths)
            processed = 0

            def write_pages() -> None:
                nonlocal pages_created
                for start in range(0, len(page_batch), self.chunk_size):
                    self._check_cancelled()
                    data = pdf_page_inventory_frame(page_batch[start:start + self.chunk_size], page_columns)
                    self._store().append_frame(page_table, data, create=not pages_created,
                                               logical_types=PDF_PAGE_INVENTORY_TYPES)
                    pages_created = True
                page_batch.clear()

            def write_frame_details() -> None:
                nonlocal frames_created
                for start in range(0, len(frame_batch), self.chunk_size):
                    self._check_cancelled()
                    data = pd.DataFrame(frame_batch[start:start + self.chunk_size], columns=PDF_FRAME_DETAIL_COLUMNS)
                    self._store().append_frame(frame_table, data, create=not frames_created,
                                               logical_types=PDF_FRAME_DETAIL_TYPES)
                    frames_created = True
                frame_batch.clear()

            use_processes = (
                self.parallel_workers > 1 and not self.preview_mode
                and _pdf_processes_worthwhile(paths, minimum_files=8, minimum_bytes=8 * 1024 * 1024)
            )
            if use_processes:
                self._log(f"PDF-Analyse verwendet {self.parallel_workers} parallele Prozesse")
            if use_processes:
                work_settings = {**work_settings, "_zip_operation": uuid4().hex}
            else:
                work_settings = {**work_settings, "_cancel_check": self._check_cancelled}
            payloads = ((path if path.archive else path.path, work_settings) for path in paths)
            mapper = self._parallel_process_map if use_processes else self._parallel_map
            with pdf_mapped_results(mapper, _pdf_analysis_worker, payloads, observer=status) as results:
                for position, item in enumerate(results, start=1):
                    self._check_cancelled()
                    row, ok, warning = item[:3]
                    attachment_rows = item[3] if len(item) > 3 else []
                    page_rows = item[4] if len(item) > 4 else []
                    frame_rows = item[5] if len(item) > 5 else []
                    if warning:
                        self._warn(warning)
                    if ok:
                        successful += 1
                    batch.append(row)
                    processed += 1
                    if attachment_table and attachment_rows:
                        attachment_batch.extend(attachment_rows)
                        if len(attachment_batch) >= self.chunk_size:
                            data = pd.DataFrame(attachment_batch, columns=PDF_ATTACHMENT_COLUMNS)
                            self._store().append_frame(attachment_table, data, create=not attachments_created,
                                                       logical_types={service_column_name("Dateigröße in Bytes"): "integer"})
                            attachments_created = True
                            attachment_batch = []
                    if page_table and page_rows:
                        if page_preview_remaining is not None:
                            page_rows = page_rows[:page_preview_remaining]
                            page_preview_remaining -= len(page_rows)
                        page_batch.extend(page_rows)
                        if len(page_batch) >= self.chunk_size:
                            write_pages()
                    if frame_table and frame_rows:
                        if frame_preview_remaining is not None:
                            frame_rows = frame_rows[:frame_preview_remaining]
                            frame_preview_remaining -= len(frame_rows)
                        frame_batch.extend(frame_rows)
                        if len(frame_batch) >= self.chunk_size:
                            write_frame_details()
                    if len(batch) >= self.chunk_size:
                        frame = _typed_pdf_frame(batch, columns, kinds)
                        self._store().append_frame(table_name, frame, create=not created, logical_types=kinds)
                        created = True
                        batch = []
                    if self._preview_limit_reached(processed):
                        break

            status.finishing()
            if batch:
                frame = _typed_pdf_frame(batch, columns, kinds)
                self._store().append_frame(table_name, frame, create=not created, logical_types=kinds)
                created = True
            if not created:
                self._store().append_frame(table_name, pd.DataFrame(columns=columns), create=True, logical_types=kinds)
            if successful == 0:
                raise ValueError("Für keine PDF-Datei konnten Analysedaten ermittelt werden. PDF-Dateien und Fehlerprotokoll prüfen")
            ref = self._store().ref(table_name)
            self._log(f"Analysierte PDF-Dateien: {ref.row_count}; erfolgreich oder teilweise gelesen: {successful}")
            extras: dict[str, DiskTableRef] = {}
            if attachment_table:
                if attachment_batch:
                    self._store().append_frame(attachment_table, pd.DataFrame(attachment_batch, columns=PDF_ATTACHMENT_COLUMNS),
                                               create=not attachments_created, logical_types={service_column_name("Dateigröße in Bytes"): "integer"})
                    attachments_created = True
                if not attachments_created:
                    self._store().append_frame(attachment_table, pd.DataFrame(columns=PDF_ATTACHMENT_COLUMNS),
                                               create=True, logical_types={service_column_name("Dateigröße in Bytes"): "integer"})
                attachment_ref = self._store().ref(attachment_table)
                self._log(f"PDF-Anlagen: {attachment_ref.row_count} Einträge in separater Ergebnistabelle")
                extras[attachment_output] = attachment_ref
            if page_table:
                write_pages()
                if not pages_created:
                    self._store().append_frame(page_table, pdf_page_inventory_frame([], page_columns),
                                               create=True, logical_types=PDF_PAGE_INVENTORY_TYPES)
                page_ref = self._store().ref(page_table)
                self._log(f"PDF-Seitenübersicht: {page_ref.row_count} Seiten in separater Ergebnistabelle")
                extras[page_output] = page_ref
            if frame_table:
                write_frame_details()
                if not frames_created:
                    self._store().append_frame(frame_table, pd.DataFrame(columns=PDF_FRAME_DETAIL_COLUMNS),
                                               create=True, logical_types=PDF_FRAME_DETAIL_TYPES)
                frame_ref = self._store().ref(frame_table)
                self._log(f"PDF-Rahmendetails: {frame_ref.row_count} Einträge in separater Ergebnistabelle")
                extras[frame_output] = frame_ref
            self._check_cancelled()
            return StepOutcome(ref, extras=extras) if extras else ref
