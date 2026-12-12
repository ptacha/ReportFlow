from __future__ import annotations
from ..io_diagnostics import check_excel_destination_before_publish, file_access_error

import getpass
import os
import platform
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
import numpy as np

from ..branding import APP_NAME, APP_VERSION
from ..core.execution import StepOutcome
from ..core.diagnostics import log_ignored_exception
from ..core.scenario_analysis import probe_excel_output_destination
from ..disk_table import DiskTableRef, quote_identifier
from ..excel_cell_factory import make_excel_cell_writer
from ..excel_font_metrics import get_font_metrics
from ..excel_outputs import ensure_excel_passthrough_specs, unique_excel_sheet_name
from ..excel_export_preflight import (
    EXCEL_ILLEGAL_CHARACTERS_RE, prepare_excel_sheets, sanitize_excel_text, validate_excel_value,
)
from ..excel_output_names import validate_excel_output_name
from ..excel_layout import (
    EXCEL_MAX_COLUMN_WIDTH, EXCEL_MAX_ROW_HEIGHT, fitted_column_width,
    row_layout, text_width_units,
)
from ..models import now_iso
from ..provenance import is_internal_provenance_column, visible_columns
from ..texts_de import input_role_label



class ExcelTaskRuntimeMixin:
    @staticmethod
    def _excel_sheet_layout_settings(settings: dict[str, Any], sheet: dict[str, Any] | None = None) -> dict[str, Any]:
        result = dict(settings or {})
        sheet = sheet or {}
        result["selected_columns"] = [str(value) for value in (sheet.get("selected_columns", []) or [])]
        result["rename_columns"] = {str(key): str(value) for key, value in (sheet.get("rename_columns", {}) or {}).items()}
        return result

    def _excel_output_layout(self, ref: DiskTableRef, settings: dict[str, Any]) -> tuple[list[str], list[str]]:
        selected = [
            str(value) for value in (settings.get("selected_columns", []) or [])
            if str(value) and not is_internal_provenance_column(value)
        ]
        source_columns = visible_columns(ref.columns)
        if not selected:
            raise ValueError("Für jedes Tabellenblatt mindestens eine Spalte auswählen")
        output_columns = selected
        missing = [column for column in output_columns if column not in source_columns]
        if missing:
            action = str(settings.get("missing_column_action", "ignore"))
            if action == "ignore":
                output_columns = [column for column in output_columns if column in source_columns]
            else:
                raise KeyError(f"Fehlende Exportspalten: {', '.join(missing)}. Spaltenauswahl prüfen")
        if not output_columns:
            raise ValueError("Keine der ausgewählten Excel-Spalten ist verfügbar. Spaltenauswahl korrigieren")
        rename = {str(key): str(value) for key, value in (settings.get("rename_columns", {}) or {}).items() if str(value).strip()}
        headers = [rename.get(column, column) for column in output_columns]
        if len(set(headers)) != len(headers):
            raise ValueError("Die Excel-Ausgabe enthält doppelte Spaltennamen nach dem Umbenennen")
        return output_columns, headers

    @staticmethod
    def _excel_number_format(display_format: str) -> str:
        result = str(display_format or "")
        replacements = (
            ("%#H", "h"), ("%#M", "m"), ("%#S", "s"), ("%#I", "h"),
            ("%Y", "yyyy"), ("%y", "yy"), ("%m", "mm"), ("%d", "dd"),
            ("%H", "hh"), ("%M", "mm"), ("%S", "ss"), ("%f", "000"),
            ("%I", "hh"), ("%p", "AM/PM"),
        )
        for source, target in replacements:
            result = result.replace(source, target)
        return result or "General"

    @staticmethod
    def _excel_display_width(value: Any, display_format: str = "", *, bold: bool = False) -> float:
        if value is None or value is pd.NA:
            return 0.0
        try:
            if pd.isna(value):
                return 0.0
        except (TypeError, ValueError):
            pass
        if isinstance(value, (bytes, bytearray, memoryview)):
            text = f"<Binärdaten: {len(value)} Byte>"
        elif isinstance(value, (pd.Timestamp, datetime, date)):
            # Size the visible date, not just its raw ISO representation.
            native = value.to_pydatetime() if isinstance(value, pd.Timestamp) else value
            text = native.strftime(display_format.replace("%#", "%")) if display_format else str(native)
        elif isinstance(value, (bool, np.bool_)):
            # Leave room for the localized native Excel boolean as well.
            text = "FALSCH"
        else:
            text = str(value)
        text = EXCEL_ILLEGAL_CHARACTERS_RE.sub("", text)
        return text_width_units(text, bold=bold)

    def _excel_measure_widths(
        self,
        ref: DiskTableRef,
        output_columns: list[str],
        output_headers: list[str],
        *,
        sample_rows: int | None = None,
        validation_sheet: str = "",
    ) -> list[float]:
        if validation_sheet:
            from openpyxl.compat.strings import safe_string
            from openpyxl.utils import get_column_letter

        widths = [self._excel_display_width(value) for value in output_headers]
        if not output_columns or (sample_rows is not None and sample_rows <= 0):
            return widths
        measured = 0
        chunk_size = self.chunk_size if sample_rows is None else min(self.chunk_size, sample_rows)
        display_formats = [str(ref.display_formats.get(column, "") or "") for column in output_columns]
        for chunk in self._store().iter_chunks(ref, columns=output_columns, chunk_size=chunk_size):
            self._check_cancelled()
            for row in chunk.itertuples(index=False, name=None):
                for column_index, value in enumerate(row):
                    if validation_sheet:
                        validate_excel_value(
                            value, validation_sheet, f"{get_column_letter(column_index + 1)}{measured + 2}",
                            safe_string,
                        )
                    if fitted_column_width(widths[column_index]) < EXCEL_MAX_COLUMN_WIDTH:
                        widths[column_index] = max(
                            widths[column_index],
                            self._excel_display_width(value, display_formats[column_index]),
                        )
                measured += 1
                if sample_rows is not None and measured >= sample_rows:
                    return widths
            self._report_task_progress(
                0, max(1, ref.row_count),
                f"Spaltenbreiten bestimmen: {measured}/{ref.row_count} Zeilen",
            )
            if not validation_sheet and all(fitted_column_width(width) >= EXCEL_MAX_COLUMN_WIDTH for width in widths):
                break
        return widths

    @staticmethod
    def _excel_append_sized_row(
        worksheet: Any, cells: list[Any], row_number: int, widths: list[float], *, bold: bool = False,
    ) -> list[int]:
        height, limited_columns = row_layout([cell.value for cell in cells], widths, bold=bold)
        # Write-only mode serializes the row during append, not during save.
        # Assign its height first, then discard the already-serialized dimension
        # to avoid accumulating one Python object for every exported row.
        worksheet.row_dimensions[row_number].height = height
        worksheet.append(cells)
        if worksheet.parent.write_only:
            worksheet.row_dimensions.pop(row_number, None)
        return limited_columns

    def _excel_warn_height_limit(self, sheet_name: str, count: int, examples: list[str]) -> None:
        if count:
            self._warn(
                f"Excel-Export: Im Tabellenblatt '{sheet_name}' überschreiten {count} Zellen "
                f"die berechnete sichtbare Zeilenhöhe von {EXCEL_MAX_ROW_HEIGHT:g} Punkten "
                f"(z. B. {', '.join(examples)}). Der gespeicherte Zellinhalt kann "
                "nicht vollständig innerhalb einer Zeile angezeigt werden. "
                "Inhalt in der Bearbeitungsleiste prüfen oder auf mehrere Zellen verteilen"
            )

    @staticmethod
    def _sysinfo_datetime(value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            parsed = datetime.fromisoformat(text)
            return parsed.strftime("%d.%m.%Y %H:%M:%S")
        except ValueError:
            return text

    def _excel_export(self, step: dict[str, Any]) -> StepOutcome:
        from app.excel_compat import import_openpyxl

        openpyxl = import_openpyxl()
        from openpyxl.compat.strings import safe_string

        Workbook = openpyxl.Workbook
        WriteOnlyCell = openpyxl.cell.WriteOnlyCell
        Alignment = openpyxl.styles.Alignment
        Border = openpyxl.styles.Border
        Font = openpyxl.styles.Font
        PatternFill = openpyxl.styles.PatternFill
        Side = openpyxl.styles.Side
        get_column_letter = openpyxl.utils.get_column_letter

        settings = step.get("settings", {})
        step_type = str(step.get("type", "excel_export") or "excel_export")
        output_path = self._excel_export_output_path(
            settings.get("output_file_name", "ergebnis_{datetime}.xlsx"), str(step.get("id", ""))
        )
        if not self.preview_mode and not settings.get("overwrite", True):
            self._check_excel_destination_before_publish(output_path)
        inputs = step.get("inputs", {})
        configured_sheets = settings.get("sheets", []) or []
        selected_refs: list[tuple[str, str, DiskTableRef, dict[str, Any]]] = []
        if configured_sheets:
            for item in configured_sheets:
                input_name = str(item.get("input", "source"))
                reference = str(inputs.get(input_name, "")).strip()
                value = self._input(step, input_name)
                if isinstance(value, pd.DataFrame):
                    value = self._persist_tabular_value(value, input_name)
                if not isinstance(value, DiskTableRef):
                    raise TypeError(f"{input_role_label(input_name, str(step_type or ""))} für das Tabellenblatt ist keine gültige Tabelle. Exporteinstellungen prüfen")
                selected_refs.append((str(item.get("sheet_name", input_name)), reference, value, dict(item)))
        elif "source" in inputs:
            reference = str(inputs.get("source", "")).strip()
            selected_refs.append((str(settings.get("sheet_name", "Ergebnis")), reference, self._table_ref(step), {}))
        else:
            for input_name, reference_value in inputs.items():
                reference = str(reference_value or "").strip()
                value = self.values.get(reference)
                if isinstance(value, pd.DataFrame):
                    value = self._persist_tabular_value(value, input_name)
                if isinstance(value, DiskTableRef):
                    selected_refs.append((input_name, reference, value, {}))

        # Each configured sheet is an independent view, even if several sheets
        # intentionally read the same source with different selected columns.
        sheet_refs = selected_refs
        if not sheet_refs:
            raise ValueError('Keine zu exportierenden Tabellen vorhanden. Tabellen für den Export auswählen')

        # Validate every selected sheet before opening a write-only workbook,
        # reusing the width scan rather than adding another full source read.
        planned_sheets, used = prepare_excel_sheets(self, settings, sheet_refs)

        info_sheet_name = ""
        info_rows: list[list[Any]] = []
        if settings.get("include_run_info", True):
            info_sheet_name = self._unique_sheet_name("SysInfo", used)
            active_run = getattr(self, "_active_run", None) or {}
            report_started_at = active_run.get("started_at") or self.run_started_at or now_iso()
            operating_system = " ".join(
                part for part in (platform.system(), platform.release()) if str(part).strip()
            )
            info_rows = [
                ["Parameter", "Wert"],
                ["Programm", APP_NAME],
                ["Programmversion", APP_VERSION],
                ["Szenario", self.scenario.get("name", "")],
                ["Python-Version", platform.python_version()],
                ["Betriebssystem", operating_system],
                ["Systemarchitektur", platform.architecture()[0]],
                ["Computername", platform.node()],
                ["Benutzer", getpass.getuser()],
                ["Datum und Uhrzeit der Berichtserstellung", self._sysinfo_datetime(report_started_at)],
                ["Dateiname", output_path.name],
                ["Ausführungs-ID", self.run_id],
            ]
            for row_index, row in enumerate(info_rows, start=1):
                for column_index, value in enumerate(row):
                    safe_value = self._sanitize_excel_text(value)[0] if isinstance(value, str) else value
                    validate_excel_value(
                        safe_value, info_sheet_name, f"{get_column_letter(column_index + 1)}{row_index}", safe_string,
                    )
                    row[column_index] = safe_value

        temporary_path = self._temporary_excel_path(output_path)
        workbook = Workbook(write_only=True)
        if get_font_metrics() is None or get_font_metrics(True) is None:
            self._warn(
                "Excel-Layout: Lokale Calibri-Schriftmetriken sind nicht vollständig verfügbar. "
                "Spaltenbreiten und Zeilenhöhen werden näherungsweise berechnet"
            )
        saved_sheets: list[tuple[str, int]] = []
        saved_display_formats: list[dict[str, str]] = []
        saved_logical_types: list[dict[str, str]] = []
        try:
            for sheet_index, (requested_name, _source_reference, ref, sheet_settings) in enumerate(sheet_refs, start=1):
                self._check_cancelled()
                sheet_name, output_columns, safe_headers, removed_count, measured_widths = planned_sheets[sheet_index - 1]
                worksheet = workbook.create_sheet(sheet_name)
                worksheet.freeze_panes = "A2"
                widths = [fitted_column_width(width) for width in measured_widths]
                for index, width in enumerate(widths, start=1):
                    worksheet.column_dimensions[get_column_letter(index)].width = width
                limited_count = 0
                limited_examples: list[str] = []

                # Alle Ausgabewerte vertikal zentrieren, ohne die automatische
                # horizontale Ausrichtung oder native Zahlenformate zu verändern.
                center_alignment = Alignment(vertical="center")
                style_cell = WriteOnlyCell(worksheet, value=0)
                style_cell.alignment = center_alignment
                center_style = style_cell._style

                wrap_alignment = Alignment(wrap_text=True, vertical="center")
                style_cell = WriteOnlyCell(worksheet, value="")
                style_cell.alignment = wrap_alignment
                wrap_style = style_cell._style

                integer_styles: dict[int, Any] = {}
                date_styles: dict[int, Any] = {}
                for column_index, column in enumerate(output_columns):
                    logical_type = str(ref.logical_types.get(column, "") or "").strip().lower()
                    display_format = str(ref.display_formats.get(column, "") or "")
                    if logical_type == "integer":
                        # Ganzzahlen explizit als ganze Zahl anzeigen. Excel verwendet
                        # andernfalls bei größeren Werten je nach Breite die
                        # wissenschaftliche Schreibweise.
                        style_cell = WriteOnlyCell(worksheet, value=0)
                        style_cell.alignment = center_alignment
                        style_cell.number_format = "0"
                        integer_styles[column_index] = style_cell._style
                    elif display_format:
                        style_cell = WriteOnlyCell(worksheet, value=datetime(2000, 1, 1))
                        style_cell.alignment = center_alignment
                        style_cell.number_format = self._excel_number_format(display_format)
                        date_styles[column_index] = style_cell._style

                marker_table = str(getattr(self, "_excel_row_highlights", {}).get(ref.table_name, "") or "")
                duplicate_fill = PatternFill(fill_type="solid", fgColor="FFFFE3E3") if marker_table else None
                audit_rule = getattr(self, "_audit_highlight_columns", {}).get(ref.table_name)
                audit_column = str(audit_rule[0]) if audit_rule else ""
                audit_active = bool(audit_rule and audit_column in ref.columns)
                read_columns = list(output_columns)
                if audit_active and audit_column not in read_columns:
                    read_columns.append(audit_column)
                audit_index = read_columns.index(audit_column) if audit_active else -1
                audit_error_fill = PatternFill(fill_type="solid", fgColor="FFFFE3E3") if audit_active else None
                audit_success_fill = PatternFill(fill_type="solid", fgColor="FFE4F5E4") if audit_active else None

                excel_cell = make_excel_cell_writer(
                    worksheet, WriteOnlyCell, integer_styles, date_styles,
                    wrap_style, center_style, center_alignment, duplicate_fill,
                )

                limited = self._excel_append_sized_row(
                    worksheet, [excel_cell(value) for value in safe_headers], 1, widths,
                )
                limited_count += len(limited)
                limited_examples.extend(f"{get_column_letter(index + 1)}1" for index in limited[:5])
                written = 0
                for chunk in self._store().iter_chunks(ref, columns=read_columns, chunk_size=self.chunk_size):
                    self._check_cancelled()
                    highlighted_rows: set[int] = set()
                    if marker_table and len(chunk):
                        first_result_row = written + 1
                        last_result_row = written + len(chunk)
                        with self._store().connect() as connection:
                            highlighted_rows = {
                                int(row[0])
                                for row in connection.execute(
                                    f"SELECT row_id FROM {quote_identifier(marker_table)} WHERE row_id BETWEEN ? AND ?",
                                    (first_result_row, last_result_row),
                                ).fetchall()
                            }
                    for row_offset, row in enumerate(chunk.itertuples(index=False, name=None), start=1):
                        result_row_number = written + row_offset
                        highlighted = result_row_number in highlighted_rows
                        row_fill = None
                        if audit_active:
                            raw_issue = row[audit_index]
                            try:
                                missing_issue = bool(pd.isna(raw_issue))
                            except (TypeError, ValueError):
                                missing_issue = False
                            has_issue = (not missing_issue) and bool(str(raw_issue).strip())
                            if has_issue and bool(audit_rule[2]):
                                row_fill = audit_error_fill
                            elif (not has_issue) and bool(audit_rule[1]):
                                row_fill = audit_success_fill
                        safe_row: list[Any] = []
                        for value in row[:len(output_columns)]:
                            try:
                                is_missing = value is pd.NA or pd.isna(value)
                            except (TypeError, ValueError):
                                is_missing = False
                            if is_missing:
                                safe_value = None
                            elif isinstance(value, str):
                                safe_value, removed = self._sanitize_excel_text(value)
                                removed_count += removed
                            elif isinstance(value, (bytes, bytearray, memoryview)):
                                safe_value = f"<Binärdaten: {len(value)} Byte>"
                            elif isinstance(value, (pd.Timestamp, datetime)):
                                safe_value = value.to_pydatetime() if isinstance(value, pd.Timestamp) else value
                            elif isinstance(value, np.bool_):
                                safe_value = bool(value)
                            else:
                                safe_value = value
                            safe_row.append(excel_cell(safe_value, len(safe_row), highlighted=highlighted, row_fill=row_fill))
                        excel_row_number = result_row_number + 1
                        limited = self._excel_append_sized_row(worksheet, safe_row, excel_row_number, widths)
                        limited_count += len(limited)
                        limited_examples.extend(
                            f"{get_column_letter(index + 1)}{excel_row_number}"
                            for index in limited[:max(0, 5 - len(limited_examples))]
                        )
                    written += len(chunk)
                    self._report_task_progress(
                        min(written, ref.row_count), max(1, ref.row_count),
                        f"Tabellenblatt {sheet_index}/{len(sheet_refs)}: {written}/{ref.row_count} Zeilen",
                    )
                if output_columns:
                    worksheet.auto_filter.ref = f"A1:{get_column_letter(len(output_columns))}{ref.row_count + 1}"
                if removed_count:
                    self._log(f"Excel-Export: {removed_count} unzulässige Steuerzeichen im Tabellenblatt '{sheet_name}' entfernt")
                self._excel_warn_height_limit(sheet_name, limited_count, limited_examples)
                saved_sheets.append((sheet_name, written))
                saved_display_formats.append(self._excel_display_mask_hints(ref, output_columns, safe_headers))
                saved_logical_types.append(self._excel_logical_type_hints(ref, output_columns, safe_headers))
                self._log(f"Tabellenblatt geschrieben: {sheet_name}; Zeilen: {written}")
            if settings.get("include_run_info", True):
                info_sheet = workbook.create_sheet(info_sheet_name)
                info_widths: list[float] = []
                for index in range(2):
                    width = max(
                        self._excel_display_width(row[index], bold=(row_index == 0))
                        for row_index, row in enumerate(info_rows)
                    )
                    info_widths.append(fitted_column_width(width))
                    info_sheet.column_dimensions[get_column_letter(index + 1)].width = info_widths[-1]

                thin_black = Side(style="thin", color="000000")
                info_border = Border(left=thin_black, right=thin_black, top=thin_black, bottom=thin_black)
                header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                body_alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
                header_font = Font(name="Calibri", size=11, bold=True)

                def sysinfo_row(values: list[Any], *, header: bool = False) -> list[Any]:
                    result: list[Any] = []
                    for value in values:
                        cell = WriteOnlyCell(info_sheet, value=value)
                        cell.alignment = header_alignment if header else body_alignment
                        cell.border = info_border
                        if header:
                            cell.font = header_font
                        result.append(cell)
                    return result

                info_limited_count = 0
                info_limited_examples: list[str] = []
                for row_number, row in enumerate(info_rows, start=1):
                    header = row_number == 1
                    limited = self._excel_append_sized_row(
                        info_sheet, sysinfo_row(row, header=header), row_number, info_widths, bold=header,
                    )
                    info_limited_count += len(limited)
                    info_limited_examples.extend(
                        f"{get_column_letter(index + 1)}{row_number}"
                        for index in limited[:max(0, 5 - len(info_limited_examples))]
                    )
                self._excel_warn_height_limit(info_sheet.title, info_limited_count, info_limited_examples)
            workbook.save(temporary_path)
            self._check_cancelled()
            if self.preview_mode or settings.get("overwrite", True):
                os.replace(temporary_path, output_path)
            else:
                # A file may have appeared while the workbook was being built.
                # The final publish must never silently replace it. On Windows,
                # os.rename refuses existing targets; POSIX needs atomic link.
                self._check_excel_destination_before_publish(output_path)
                if os.name == "nt":
                    try:
                        os.rename(temporary_path, output_path)
                    except FileExistsError as exc:
                        raise FileExistsError(
                            f"Ausgabedatei ist bereits vorhanden: {output_path}. "
                            "Überschreiben aktivieren oder anderen Dateinamen wählen"
                        ) from exc
                else:
                    try:
                        os.link(temporary_path, output_path)
                    except FileExistsError as exc:
                        raise FileExistsError(
                            f"Ausgabedatei ist bereits vorhanden: {output_path}. "
                            "Überschreiben aktivieren oder anderen Dateinamen wählen"
                        ) from exc
            self._register_published_excel_output(output_path, step.get("id"))
        except PermissionError as exc:
            raise file_access_error(str(output_path), output=True) from exc
        finally:
            try:
                workbook.close()
            except Exception as exc:
                log_ignored_exception("Excel-Datei konnte beim Cleanup nicht geschlossen werden", exc)
            temporary_path.unlink(missing_ok=True)
        label = "Excel-Vorschau erstellt" if self.preview_mode else "Excel-Datei erstellt"
        self._log(f"{label}: {output_path}")
        passthrough_specs = ensure_excel_passthrough_specs(
            step,
            sources=[
                {
                    "input": str(_sheet_settings.get("input", "")).strip() or ("source" if index == 1 else f"sheet_{index}"),
                    "source": source_reference,
                    "sheet_name": requested_name,
                }
                for index, (requested_name, source_reference, _ref, _sheet_settings) in enumerate(sheet_refs, start=1)
            ],
        )
        # Each exposed output is read from the SAVED workbook.  In particular,
        # never expose the pre-export source table or an SQLite VIEW over it:
        # later tasks must see the cells, headers, and row order of the XLSX.
        primary_value: DiskTableRef | None = None
        extras: dict[str, DiskTableRef] = {}
        materialized: list[DiskTableRef] = []
        saved_workbook = None
        try:
            saved_workbook = openpyxl.load_workbook(
                output_path, read_only=True, data_only=True, keep_links=False
            )
            for index, ((sheet_name, written_rows), spec) in enumerate(
                zip(saved_sheets, passthrough_specs), start=1
            ):
                self._check_cancelled()
                if sheet_name not in saved_workbook:
                    raise ValueError(f"Excel-Ausgabeblatt fehlt in der gespeicherten Datei: {sheet_name}")
                sheet_ref = self._excel_materialize_saved_sheet(
                    saved_workbook[sheet_name], index, expected_rows=written_rows,
                    expected_display_formats=saved_display_formats[index - 1],
                    expected_logical_types=saved_logical_types[index - 1])
                materialized.append(sheet_ref)
                output_reference = str(spec.get("output", "")).strip()
                if index == 1:
                    primary_value = sheet_ref
                elif output_reference:
                    extras[output_reference] = sheet_ref
                self._log(f"Excel-Tabellenblatt als Datenquelle geladen: {sheet_name}; Zeilen: {sheet_ref.row_count}")
        except Exception:
            for table in materialized:
                self._store().drop(table.table_name)
            raise
        finally:
            if saved_workbook is not None:
                saved_workbook.close()
        if primary_value is None:
            raise ValueError('Keine Tabelle für die Excel-Weiterverarbeitung vorhanden')
        self._balance_capture_export(step, saved_sheets, sheet_refs, materialized)
        return StepOutcome(primary_value,
            extras=extras,
            message=f"{label}: {output_path}",
            result_file=output_path,
        )

    @staticmethod
    def _check_excel_destination_before_publish(path: Path) -> None:
        check_excel_destination_before_publish(path, probe_excel_output_destination)

    def _excel_export_output_path(self, value: Any, step_id: str = "") -> Path:
        validate_excel_output_name(str(value or "ergebnis_{datetime}.xlsx"))
        configured = str(value or "ergebnis_{datetime}.xlsx").replace("{datetime}", self._run_output_stamp)
        suffix = Path(configured).suffix.lower()
        if suffix and suffix != ".xlsx":
            raise ValueError("Excel-Export unterstützt ausschließlich das Format .xlsx")
        if not suffix:
            configured += ".xlsx"
        if not self.preview_mode:
            planned = self._planned_output_paths.get(str(step_id).strip())
            return self._output_path(planned if planned is not None else configured)
        configured_name = Path(configured).name
        safe_name = self._safe_file_name(configured_name)
        directory = self.repository.cache_dir(self.scenario_id) / self.run_id / "preview_exports"
        directory.mkdir(parents=True, exist_ok=True)
        step_number = max(0, self.current_step_index) + 1
        return Path(os.path.abspath(os.path.normpath(os.fspath(directory / f"{step_number:03d}_Vorschau_{safe_name}"))))

    def _output_path(self, value: Any) -> Path:
        output = Path(value) if isinstance(value, Path) else self._lexical_output_path(value)
        if not output.is_absolute():
            output = self._lexical_output_path(output)
        self._assert_output_is_not_source(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        return output
    def _temporary_excel_path(self, output: Path) -> Path:
        temporary = output.with_name(f".{output.stem}.{uuid4().hex}.tmp.xlsx")
        self.resource_scope.add_temporary_path(temporary)
        return temporary
    @staticmethod
    def _sanitize_excel_text(value: str) -> tuple[str, int]:
        return sanitize_excel_text(value)

    @classmethod
    def _unique_sheet_name(cls, name: str, used: set[str]) -> str:
        return unique_excel_sheet_name(name, used)


    @staticmethod
    def _safe_file_name(value: str) -> str:
        return re.sub(r"[^A-Za-zÄÖÜäöüß0-9_.-]+", "_", value).strip("._") or "result"
