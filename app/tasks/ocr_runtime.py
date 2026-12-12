"""Scenario task for searchable PDF and image results."""
from __future__ import annotations

from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter
from typing import Any, Callable, Iterator
import zipfile

import pandas as pd

from ..core.execution import ScenarioCancelled, StepOutcome
from ..disk_table import DiskTableRef
from ..ocr_backends import LocalOcr, OcrPage
from ..ocr_options import OCR_PAGE_TEXT_CELL_LIMIT, OCR_PREVIEW_PAGE_LIMIT, ocr_page_text_mode
from ..ocr_pdf_renderer import DeferredPdfBatch, PdfRenderPool, PdfRendererUnavailable, defer_pdf_batches, prepare_pdf_batch
from ..ocr_progress import OCR_SAVING_LABEL, OcrProgress
from ..ocr_txt_output import OcrTextWriter
from ..ocr_text_margin import (
    BETROFFENE_RAENDER, OCR_TEXT_MARGIN_COLUMNS, OCR_TEXT_MARGIN_TYPES, RANDABSTAND_MM, TEXT_AM_RAND,
    margin_limit_mm, ocr_text_margin_output, text_margin_finding,
)
from ..ocr_text_orientation import (
    OCR_TEXT_ORIENTATION_COLUMNS, OCR_TEXT_ORIENTATION_TYPES, ORIENTATION_REASON, ORIENTATION_STATUS,
    RECOMMENDED_ROTATION, ocr_orientation_output,
)
from ..ocr_text_search import (
    ANZAHL_TREFFER, KATEGORIE, OCR_EXTENSIONS, OCR_INTEGER_TYPES, OCR_PAGE_TEXT_COLUMNS,
    OCR_SEARCH_MODES, OCR_SPRACHE, SEITENTEXT, SUCHART, SUCHBEGRIFF, TEXTAUSSCHNITT, TEXTQUELLE,
    TREFFER_NR, DocumentPage, PreparedOcrBatch, SearchRule, SearchableText, finish_batch,
    inline_rules, make_rule, ocr_context_lengths, ocr_page_text_output, ocr_result_columns, page_text, prepare_document,
    ocr_size_columns, read_document, recognize_batch, validate_ocr_settings,
)
from ..pdf_analysis_levels import PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT
from ..pdf_worker_scope import pdf_output_guard
from ..system_columns import (
    DATEINAME, FEHLERMELDUNG, LESESTATUS, SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD, find_column,
)
from ..zip_archive_session import open_zip_archive, scoped_zip_session
from ..zip_member_identity import iter_zip_member_references
from ..zip_pdf_source import PdfSource, materialized_pdf_source, pdf_source, pdf_source_suffix


_PARALLEL_OCR_BATCH_SIZE = 3


def _append_rows(store, table, rows, columns, *, create: bool, logical_types=OCR_INTEGER_TYPES) -> None:
    frame = pd.DataFrame(rows, columns=columns)
    kinds = {name: kind for name, kind in logical_types.items() if name in columns}
    nullable_types = {"integer": "Int64", "float": "Float64", "boolean": "boolean"}
    for name, kind in kinds.items():
        frame[name] = pd.array(frame[name], dtype=nullable_types[kind])
    store.append_frame(table, frame, create=create, logical_types=kinds)


def _input_value(value: Any) -> str:
    return "" if value is None or pd.isna(value) else str(value)


def _margin_row(document: DocumentPage, shared: dict, limit: float, check) -> dict:
    result = document.result
    row = {**shared, TEXT_AM_RAND: None, BETROFFENE_RAENDER: "", RANDABSTAND_MM: None, TEXTAUSSCHNITT: "",
           LESESTATUS: result.status or "Geprüft"}
    if document.margin_source:
        row[TEXTQUELLE] = document.margin_source
    if document.margin_geometry is None:
        row[LESESTATUS] = result.status or "Nicht geprüft"
        row[FEHLERMELDUNG] = "; ".join(part for part in (result.message, document.margin_message) if part)
        return row

    lines = result.lines if document.margin_lines is None else document.margin_lines
    finding = text_margin_finding(document.margin_geometry, lines, limit, check)
    row[TEXT_AM_RAND] = True if finding.edges else (None if result.status else False)
    row[BETROFFENE_RAENDER] = ", ".join(finding.edges)
    row[RANDABSTAND_MM] = finding.distance_mm
    row[TEXTAUSSCHNITT] = finding.excerpt
    return row


def _orientation_row(document: DocumentPage, shared: dict) -> dict:
    orientation = document.orientation
    if orientation is None:
        return {**shared, ORIENTATION_STATUS: "Nicht geprüft", RECOMMENDED_ROTATION: None,
                ORIENTATION_REASON: document.result.message, LESESTATUS: document.result.status or "Nicht geprüft"}
    rotation = orientation.finding.rotation
    status = "Unklar" if rotation is None else ("Aufrecht" if rotation == 0 else "Drehung empfohlen")
    reason = orientation.finding.reason
    if rotation:
        reason += " Die Drehung ist im Uhrzeigersinn angegeben."
    return {**shared, ORIENTATION_STATUS: status, RECOMMENDED_ROTATION: rotation,
            ORIENTATION_REASON: reason, TEXTQUELLE: orientation.source,
            OCR_SPRACHE: orientation.language, LESESTATUS: document.result.status or "Geprüft"}


class OcrTaskRuntimeMixin:
    def _ocr_rules(self, step: dict[str, Any], settings: dict[str, Any]) -> list[SearchRule]:
        rules = inline_rules(settings)
        if (step.get("inputs") or {}).get("rules"):
            table = self._table_ref(step, "rules")
            term = find_column(table.columns, SUCHBEGRIFF)
            if not term:
                raise ValueError("Suchworttabelle benötigt die Spalte Suchbegriff")
            mode = find_column(table.columns, SUCHART)
            category = find_column(table.columns, KATEGORIE)
            columns = [name for name in (term, mode, category) if name]
            for values in self._iter_table_rows(table, columns):
                row = dict(zip(columns, values))
                if not _input_value(row[term]).strip():
                    continue
                rules.append(make_rule(
                    _input_value(row[term]), _input_value(row.get(mode)).strip() or settings.get("ocr_search_mode", "word"),
                    _input_value(row.get(category)), case_sensitive=bool(settings.get("ocr_case_sensitive", False)),
                ))
        # The same rule may come from both sources; categories carry intentional distinctions.
        return list({(rule.term, rule.mode, rule.category): rule for rule in rules}.values())

    def _ocr_documents(self, paths: list[PdfSource]) -> Iterator[tuple[PdfSource, str]]:
        seen: set[str] = set()
        for source in paths:
            self._check_cancelled()
            if pdf_source_suffix(source.name) != ".zip" or source.archive:
                if source.path not in seen:
                    seen.add(source.path)
                    yield source, ""
                continue
            if source.path in seen:
                continue
            seen.add(source.path)
            try:
                found = False
                with open_zip_archive(source.path) as archive:
                    for info, reference in iter_zip_member_references(archive):
                        self._check_cancelled()
                        if info.is_dir() or pdf_source_suffix(info.filename) not in OCR_EXTENSIONS:
                            continue
                        found = True
                        try:
                            member = pdf_source("", archive=source.path, member=reference)
                        except ValueError as exc:
                            yield PdfSource(f"{source.path} -> {info.filename}"), str(exc)
                            continue
                        if member.path not in seen:
                            seen.add(member.path)
                            yield member, ""
                if not found:
                    yield source, "ZIP-Archiv enthält keine unterstützten Dokumente"
            except ScenarioCancelled:
                raise
            except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                yield source, f"ZIP-Archiv konnte nicht gelesen werden: {exc}"

    def _ocr_document_input(self, source: PdfSource, error: str,
                            read: Callable[[Path, str], Iterator[PreparedOcrBatch | DeferredPdfBatch | DocumentPage]]
                            ) -> Iterator[PreparedOcrBatch | DeferredPdfBatch | DocumentPage]:
        if error:
            yield DocumentPage(None, None, OcrPage(status="Fehler", message=error))
            return
        try:
            with materialized_pdf_source(source, check_cancelled=self._check_cancelled) as path:
                yield from read(path, pdf_source_suffix(source.name))
        except ScenarioCancelled:
            raise
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
            yield DocumentPage(None, None, OcrPage(status="Fehler", message=str(exc)))

    def _ocr_parallel_documents(self, paths: list[PdfSource], settings: dict, engine: LocalOcr,
                                work_dir: Path, stopped: Event, check: Callable[[], None],
                                total_documents: int, progress: OcrProgress, *, report_completed: bool,
                                ) -> Iterator[tuple[PdfSource, Iterator[DocumentPage], float]]:
        # Deferred PDF jobs borrow an isolated renderer while holding their existing OCR slot.
        batch_size = _PARALLEL_OCR_BATCH_SIZE
        render_leases = 3 if self.parallel_workers == 9 else 2
        mode = settings.get("ocr_text_mode")
        profiled_scan = (mode == "auto" and "ocr_document_profile" in settings
                         and settings.get("ocr_check_text_orientation"))
        deferred_raster = not self.preview_mode and (mode == "always" or profiled_scan)
        started: dict[int, float] = {}

        def jobs():
            with closing(self._ocr_documents(paths)) as sources:
                for ordinal, (source, error) in enumerate(sources, 1):
                    started[ordinal] = perf_counter()
                    if ordinal == total_documents == 1:
                        progress["current_document"] = source.name
                        self._report_task_progress(0, 0, f"Textsuche: Dokument 1/1 ({source.name}) | Wird geöffnet")

                    def read(path, extension):
                        if deferred_raster and renderer.enabled and not source.archive and extension == ".pdf":
                            deferred = defer_pdf_batches(
                                path, settings, engine, batch_size, f"ocr-{ordinal}", work_dir=work_dir, check=check,
                                render_enabled=lambda: renderer.enabled, read_regular=prepare_document,
                            )
                            if deferred is not None:
                                return deferred
                        return prepare_document(path, extension, settings, engine, work_dir, check,
                                                batch_size=batch_size, raster_prefix=f"ocr-{ordinal}")

                    for piece in self._ocr_document_input(source, error, read):
                        yield ordinal, source, piece

        def process(job):
            ordinal, source, piece = job
            if isinstance(piece, DeferredPdfBatch):
                try:
                    piece = renderer.render(piece, engine)
                except PdfRendererUnavailable:
                    return job, None
            recognized = list(recognize_batch(piece, engine, check)) if isinstance(piece, PreparedOcrBatch) else None
            return (ordinal, source, piece), recognized

        outstanding: dict[int, int] = {}
        submitted_last: set[int] = set()

        def completed(ordinal, source, piece):
            outstanding[ordinal] -= 1
            document_done = not outstanding[ordinal] and ordinal in submitted_last
            if document_done:
                del outstanding[ordinal]
                submitted_last.remove(ordinal)
                if report_completed:
                    progress["documents_completed"] += 1
                    progress["last_document"] = source.name
            if total_documents == 1:
                if isinstance(piece, DocumentPage):
                    return
                pages_completed = progress.get("pages_completed", 0) + len(piece.pages)
                progress.update(pages_completed=pages_completed, pages_total=piece.selected)
                label = f"Textsuche: Dokument 1/1 ({source.name}) | {pages_completed}/{piece.selected} Seiten bearbeitet"
                self._report_task_progress(pages_completed, piece.selected, label)
                return
            if document_done and report_completed:
                documents_completed = progress["documents_completed"]
                count = f"{documents_completed}/{total_documents}" if total_documents else str(documents_completed)
                self._report_task_progress(
                    documents_completed, total_documents, f"Textsuche: {count} Dokumente bearbeitet | {source.name}",
                )

        def observe(event, index, value):
            if event == "submitted":
                ordinal, source, piece = value
                outstanding[ordinal] = outstanding.get(ordinal, 0) + 1
                if isinstance(piece, DocumentPage) or piece.last:
                    submitted_last.add(ordinal)
                if total_documents == 1 and index == 1 and isinstance(piece, (PreparedOcrBatch, DeferredPdfBatch)):
                    progress.update(pages_completed=0, pages_total=piece.selected)
                    self._report_task_progress(0, piece.selected, f"Textsuche: Dokument 1/1 ({source.name}) | OCR wird ausgeführt")
            elif event == "completed":
                (ordinal, source, piece), _recognized = value
                if not isinstance(piece, DeferredPdfBatch):
                    completed(ordinal, source, piece)

        def document_pages(ordinal, source, piece, recognized, batches):
            while isinstance(piece, (PreparedOcrBatch, DeferredPdfBatch)):
                if isinstance(piece, DeferredPdfBatch):
                    # A failed renderer leaves PyMuPDF fallback with its original scheduler thread.
                    check()
                    piece = prepare_pdf_batch(piece, settings, engine, work_dir, check)
                    recognized = list(recognize_batch(piece, engine, check))
                    completed(ordinal, source, piece)
                yield from finish_batch(piece, iter(recognized))
                if piece.last:
                    return
                (_ordinal, _source, piece), recognized = next(batches)
            yield piece

        if total_documents != 1:
            self._report_task_progress(0, total_documents, "Textsuche: Dokumente werden bearbeitet")
        with (PdfRenderPool(settings, work_dir, check, leases=render_leases) as renderer, closing(jobs()) as inputs,
              closing(self._parallel_map(
                  process, inputs, observer=observe, buffer_limit=2 * self.parallel_workers,
              )) as batches):
            try:
                for (ordinal, source, piece), recognized in batches:
                    yield source, document_pages(ordinal, source, piece, recognized, batches), started.pop(ordinal)
            finally:
                stopped.set()

    def _ocr_search_rows(self, shared: dict, text: str, page_status: str, rules: list[SearchRule],
                         by_occurrence: bool, context_before: int, context_after: int) -> Iterator[dict]:
        if not rules:
            if not by_occurrence:
                yield {**shared, SUCHBEGRIFF: "", SUCHART: "", KATEGORIE: "", ANZAHL_TREFFER: None,
                       TEXTAUSSCHNITT: "", LESESTATUS: page_status or "Geprüft"}
            return
        searchable = SearchableText(text, context_before=context_before, context_after=context_after) if text else None
        for rule in rules:
            self._check_cancelled()
            row = {**shared, SUCHBEGRIFF: rule.term, SUCHART: OCR_SEARCH_MODES[rule.mode], KATEGORIE: rule.category}
            if by_occurrence:
                if searchable is not None:
                    for ordinal, snippet in enumerate(searchable.matching_snippets(rule, self._check_cancelled), 1):
                        yield {**row, ANZAHL_TREFFER: 1, TREFFER_NR: ordinal, TEXTAUSSCHNITT: snippet,
                               LESESTATUS: page_status or "Treffer"}
            else:
                count, snippet = searchable.match(rule, self._check_cancelled) if searchable is not None else (0, "")
                yield {**row, ANZAHL_TREFFER: count if count or not page_status else None, TEXTAUSSCHNITT: snippet,
                       LESESTATUS: page_status or ("Treffer" if count else "Kein Treffer")}

    def _ocr_text_search(self, step: dict[str, Any]) -> DiskTableRef | StepOutcome:
        progress: OcrProgress = {"documents_completed": 0, "documents_total": None, "last_document": ""}
        summaries = []
        if self._active_run is not None:
            record = self._active_run["steps"][self.current_step_index]
            record["ocr_progress"] = progress
            record["ocr_file_summaries"] = summaries
        settings = step.get("settings", {}) or {}
        validate_ocr_settings(settings, rules_selected=bool((step.get("inputs") or {}).get("rules")))
        context_before, context_after = ocr_context_lengths(settings)
        rules = self._ocr_rules(step, settings)
        text_mode = ocr_page_text_mode(settings)
        if not rules and not (text_mode != "off" or settings.get("ocr_check_text_margins")
                              or settings.get("ocr_check_text_orientation")):
            raise ValueError("Die ausgewählte Suchworttabelle enthält keine Suchbegriffe")
        self._report_task_progress(0, 0, "Dokumente für die Textsuche werden ermittelt")
        paths = self._pdf_sources(step, extensions=OCR_EXTENSIONS | {".zip"}, source_label="Dokumentreferenzen")
        if not paths:
            progress["documents_total"] = 0
            raise FileNotFoundError("Keine PDF-Dateien oder unterstützten Bilder gefunden")

        contains_whole_zip = any(not source.archive and pdf_source_suffix(source.name) == ".zip" for source in paths)
        total_documents = 0 if contains_whole_zip else len({source.path for source in paths})
        preview_file_limit = self._preview_file_limit()
        if preview_file_limit is not None:
            total_documents = min(total_documents, preview_file_limit)
        progress["documents_total"] = total_documents or None
        preview_row_limit = self._preview_limit()
        native_only = settings.get("ocr_text_mode") == "native"
        remaining_preview_pages = OCR_PREVIEW_PAGE_LIMIT if preview_row_limit is not None and not native_only else None
        if remaining_preview_pages is not None:
            self._log(f"OCR-Vorschau: insgesamt höchstens {remaining_preview_pages} ausgewählte Seiten")

        columns = ocr_result_columns(settings)
        size_columns = ocr_size_columns(settings)
        text_columns = (*OCR_PAGE_TEXT_COLUMNS, *size_columns)
        margin_columns = (*OCR_TEXT_MARGIN_COLUMNS, *size_columns)
        orientation_columns = (*OCR_TEXT_ORIENTATION_COLUMNS, *size_columns)
        by_occurrence = settings.get("ocr_result_mode") == "occurrence"
        store = self._store()
        main_table = store.new_name(str(step.get("output") or "textsuche"))
        text_output = ocr_page_text_output(step)
        text_table = store.new_name(text_output) if text_output else ""
        margin_output = ocr_text_margin_output(step)
        margin_table = store.new_name(margin_output) if margin_output else ""
        margin_limit = margin_limit_mm(settings) if margin_table else 0.0
        orientation_output = ocr_orientation_output(step)
        orientation_table = store.new_name(orientation_output) if orientation_output else ""
        parallel = not self.preview_mode and self.parallel_workers > 1 and not native_only
        stopped = Event()

        def check_ocr() -> None:
            self._check_cancelled()
            if stopped.is_set():
                raise ScenarioCancelled("Texterkennung wurde beendet")

        with (pdf_output_guard(store, main_table, text_table, margin_table, orientation_table),
              scoped_zip_session(), TemporaryDirectory(prefix="ReportFlow_OCR_") as temp,
              ExitStack() as readers, ExitStack() as current_document):
            work_dir = Path(temp)
            text_writer = None
            if text_mode == "txt" and not self.preview_mode:
                destination = self._ocr_txt_output_directory(step)
                destination.parent.mkdir(parents=True, exist_ok=True)
                staged = readers.enter_context(TemporaryDirectory(prefix=".ocr-text-", dir=destination.parent))
                text_writer = OcrTextWriter(Path(staged), destination)
            engine = LocalOcr(work_dir=work_dir, check=check_ocr, word_positions=bool(margin_table))
            _append_rows(store, main_table, [], columns, create=True)
            if text_table:
                _append_rows(store, text_table, [], text_columns, create=True)
            if margin_table:
                _append_rows(store, margin_table, [], margin_columns, create=True, logical_types=OCR_TEXT_MARGIN_TYPES)
            if orientation_table:
                _append_rows(store, orientation_table, [], orientation_columns, create=True,
                             logical_types=OCR_TEXT_ORIENTATION_TYPES)
            primary: list[dict] = []
            texts: list[dict] = []
            margins: list[dict] = []
            orientations: list[dict] = []
            documents = rows_written = 0
            text_rows_written = 0
            margin_rows_written = 0
            orientation_rows_written = 0
            preview_done = False
            if parallel:
                sources = readers.enter_context(closing(self._ocr_parallel_documents(
                    paths, settings, engine, work_dir, stopped, check_ocr, total_documents, progress,
                    report_completed=text_writer is None,
                )))
            else:
                sequential_sources = readers.enter_context(closing(self._ocr_documents(paths)))
                sources = ((source, problem, perf_counter()) for source, problem in sequential_sources)

            for source, work, document_started in sources:
                self._check_cancelled()
                documents += 1
                document_number = f"{documents}/{total_documents}" if total_documents else str(documents)
                document_label = f"Textsuche: Dokument {document_number} ({source.name})"
                selected_pages = processed_pages = 0

                def report_pages(selected: int, activity: str = "") -> None:
                    nonlocal selected_pages
                    selected_pages = selected
                    label = document_label
                    if selected_pages:
                        label += f" | {processed_pages}/{selected_pages} Seiten bearbeitet"
                        if total_documents == 1:
                            progress.update(pages_completed=processed_pages, pages_total=selected_pages)
                    if activity:
                        label += f" | {activity}"
                    current, total = (processed_pages, selected_pages) if total_documents == 1 else (documents - 1, total_documents)
                    self._report_task_progress(current, total, label)

                if parallel:
                    pages = work
                else:
                    if total_documents == 1:
                        progress["current_document"] = source.name
                    report_pages(0, "Wird geöffnet")
                    page_limit = remaining_preview_pages
                    if page_limit is not None and (not by_occurrence or not rules):
                        rows_per_page = max(1, len(rules))
                        used_rows = (max(text_rows_written, margin_rows_written, orientation_rows_written)
                                     if by_occurrence else rows_written)
                        rows_left = max(1, preview_row_limit - used_rows)
                        page_limit = min(page_limit, (rows_left + rows_per_page - 1) // rows_per_page)

                    def read(path, extension):
                        return read_document(path, extension, settings, engine, work_dir, check_ocr,
                                             progress=report_pages, page_limit=page_limit)

                    pages = current_document.enter_context(closing(self._ocr_document_input(source, work, read)))
                first_problem = ""
                document_pages = pdf_pages = ocr_pages = size_skips = hits = truncated_pages = 0
                for document in pages:
                    self._check_cancelled()
                    result = document.result
                    text = page_text(result) if rules or text_table or text_writer is not None else ""
                    if document.number is not None:
                        document_pages += 1
                        if remaining_preview_pages is not None:
                            remaining_preview_pages -= 1
                        ocr_pages += document.used_raster
                        pdf_pages += not document.used_raster and result.source == "PDF-Textschicht"
                        size_skips += document.size_skipped
                        if text_writer is not None:
                            text_writer.write_page(document.number, document.page_count, text)
                    if not first_problem and not document.size_skipped:
                        first_problem = result.message or document.margin_message
                    shared = {DATEINAME: source.name, VOLLSTAENDIGER_PFAD: source.path, SEITENANZAHL: document.page_count,
                              SEITE: document.number, TEXTQUELLE: result.source, OCR_SPRACHE: result.language,
                              FEHLERMELDUNG: result.message}
                    if size_columns:
                        shared.update({PDF_PAGE_CM_SIZE: document.page_size, PDF_PAGE_FORMAT: document.page_format})
                    if text_table and not self._preview_limit_reached(text_rows_written):
                        truncated_pages += len(text) > OCR_PAGE_TEXT_CELL_LIMIT
                        text_rows_written += 1
                        texts.append({**shared, SEITENTEXT: text[:OCR_PAGE_TEXT_CELL_LIMIT], LESESTATUS: result.status or "Geprüft"})
                        if len(texts) >= self.chunk_size:
                            _append_rows(store, text_table, texts, text_columns, create=False)
                            texts.clear()
                    if margin_table and not self._preview_limit_reached(margin_rows_written):
                        margins.append(_margin_row(document, shared, margin_limit, self._check_cancelled))
                        margin_rows_written += 1
                        if len(margins) >= self.chunk_size:
                            _append_rows(store, margin_table, margins, margin_columns, create=False,
                                         logical_types=OCR_TEXT_MARGIN_TYPES)
                            margins.clear()
                    if orientation_table and not self._preview_limit_reached(orientation_rows_written):
                        orientations.append(_orientation_row(document, shared))
                        orientation_rows_written += 1
                        if len(orientations) >= self.chunk_size:
                            _append_rows(store, orientation_table, orientations, orientation_columns,
                                         create=False, logical_types=OCR_TEXT_ORIENTATION_TYPES)
                            orientations.clear()
                    for row in self._ocr_search_rows(shared, text, result.status, rules, by_occurrence,
                                                     context_before, context_after):
                        hits += row[ANZAHL_TREFFER] or 0
                        primary.append(row)
                        rows_written += 1
                        if len(primary) >= self.chunk_size:
                            _append_rows(store, main_table, primary, columns, create=False)
                            primary.clear()
                        if self._preview_limit_reached(rows_written):
                            break
                    if not parallel and document.number is not None and selected_pages:
                        processed_pages += 1
                        report_pages(selected_pages)
                    preview_done = remaining_preview_pages == 0 or self._preview_limit_reached(rows_written) or (
                        not rules and self._preview_limit_reached(max(text_rows_written, margin_rows_written, orientation_rows_written))
                    )
                    if preview_done:
                        break
                current_document.close()
                if truncated_pages:
                    truncate_warning = f"Seitentext auf {OCR_PAGE_TEXT_CELL_LIMIT} Zeichen gekürzt ({truncated_pages} Seite(n))"
                    first_problem = " | ".join(part for part in (first_problem, truncate_warning) if part)
                if first_problem and documents <= 25:
                    self._warn(f"{source.name}: {first_problem}")
                if not preview_done or processed_pages >= selected_pages:
                    txt_pages = 0
                    if text_writer is not None:
                        self._check_cancelled()
                        txt_pages = text_writer.publish_document(source.name)
                        if txt_pages:
                            self._register_published_ocr_txt_output(text_writer.destination, step.get("id"))
                    if self._active_run is not None:
                        receipt = {
                            "name": source.name, "pages": document_pages, "pdf_pages": pdf_pages, "ocr_pages": ocr_pages,
                            "size_skipped": size_skips, "hits": hits, "txt_pages": txt_pages,
                            "truncated_pages": truncated_pages, "warning": first_problem,
                            "documents_total": total_documents or None,
                            "seconds": round(perf_counter() - document_started, 3),
                        }
                        summaries.append(receipt)
                        self._notify_ocr_file_summary(receipt)
                    if not parallel or text_writer is not None:
                        progress.update(documents_completed=documents, last_document=source.name)
                        if total_documents != 1:
                            self._report_task_progress(documents, total_documents, f"{document_label} | Bearbeitung abgeschlossen")
                if preview_done or self._preview_file_limit_reached(documents):
                    break
            else:
                if contains_whole_zip:
                    progress["documents_total"] = documents
            self._check_cancelled()
            self._report_task_progress(0, 0, OCR_SAVING_LABEL)
            if primary:
                _append_rows(store, main_table, primary, columns, create=False)
            if texts:
                _append_rows(store, text_table, texts, text_columns, create=False)
            if margins:
                _append_rows(store, margin_table, margins, margin_columns, create=False, logical_types=OCR_TEXT_MARGIN_TYPES)
            if orientations:
                _append_rows(store, orientation_table, orientations, orientation_columns, create=False,
                             logical_types=OCR_TEXT_ORIENTATION_TYPES)
            self._check_cancelled()
            self._report_task_progress(documents, documents, "Textsuche abgeschlossen")
            extras = {name: store.ref(table) for name, table in (
                (text_output, text_table), (margin_output, margin_table), (orientation_output, orientation_table)
            ) if table}
            primary_result = store.ref(main_table)
            return StepOutcome(primary_result, extras=extras) if extras else primary_result
