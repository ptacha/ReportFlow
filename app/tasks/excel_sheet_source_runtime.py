from __future__ import annotations

from datetime import date, datetime, time as clock_time, timedelta
from typing import Any

import pandas as pd

from ..disk_table import DiskTableRef, quote_identifier
from ..core.types import integer_loses_float_precision, normalize_logical_type


class ExcelSheetSourceRuntimeMixin:
    """Saved workbook worksheets are the sole source of Excel-export task outputs."""

    @staticmethod
    def _excel_saved_cell_value(value: Any) -> tuple[Any, str]:
        """Convert an openpyxl cell to a SQLite scalar without changing Excel's value.

        The output tables use columns without SQLite type affinity so that a text
        cell such as '00123' is never silently converted into the number 123.
        """
        if value is None:
            return None, ""
        if isinstance(value, bool):
            return int(value), "boolean"
        if isinstance(value, datetime):
            return value.isoformat(sep=" "), "datetime"
        if isinstance(value, date):
            return value.isoformat(), "date"
        if isinstance(value, (clock_time, timedelta)):
            return str(value), "text"
        if isinstance(value, str):
            return value, "text"
        if isinstance(value, int):
            return value, "integer"
        if isinstance(value, float):
            return value, "float"
        raise TypeError(f"Excel enthält einen nicht unterstützten Zellwert: {type(value).__name__}")

    @staticmethod
    def _excel_display_mask_hints(
        ref: DiskTableRef, columns: list[str], headers: list[str]
    ) -> dict[str, str]:
        return {
            header: ref.display_formats[source]
            for source, header in zip(columns, headers)
            if source in ref.display_formats
        }

    @staticmethod
    def _excel_logical_type_hints(
        ref: DiskTableRef, columns: list[str], headers: list[str]
    ) -> dict[str, str]:
        return {
            header: ref.logical_types[source]
            for source, header in zip(columns, headers)
            if source in ref.logical_types
        }

    @staticmethod
    def _excel_saved_value_matches_hint(value: Any, observed_type: str, hint: str) -> bool:
        if value is None:
            return True
        if hint == observed_type:
            return True
        if hint == "float" and observed_type == "integer":
            return not integer_loses_float_precision(value)
        if hint == "datetime" and observed_type == "date":
            return True
        if hint == "date" and observed_type == "datetime":
            return value.time() == clock_time(0)
        return False

    def _excel_materialize_saved_sheet(
        self, worksheet: Any, sheet_index: int, *, expected_rows: int,
        expected_display_formats: dict[str, str] | None = None,
        expected_logical_types: dict[str, str] | None = None,
    ) -> DiskTableRef:
        """Stream exactly one SAVED XLSX sheet into a physical SQLite table.

        Column aliases retain the sheet's real headers; neutral physical names
        guarantee an unshadowed SQLite rowid even for an Excel column named
        'rowid', 'oid' or '_rowid_'.  This is necessary for deduplication and
        consolidation, both of which rely on a deterministic row order.
        """
        # Read the saved workbook's cells, not the original input table.  We
        # also inspect their number formats to retain *verified* display masks.
        rows = iter(worksheet.iter_rows(values_only=False))
        raw_headers = next(rows, None)
        if raw_headers is None:
            raise ValueError(f"Excel-Tabellenblatt '{worksheet.title}' enthält keine Kopfzeile")
        headers = [str(cell.value) if cell.value is not None else "" for cell in raw_headers]
        if not headers or any(not name for name in headers) or len(set(headers)) != len(headers):
            raise ValueError(
                f"Excel-Tabellenblatt '{worksheet.title}' hat leere oder doppelte Spaltennamen"
            )
        physical_columns = [f"__rf_excel_col_{index}" for index in range(1, len(headers) + 1)]
        table_name = self._store().new_name(f"excel_export_sheet_{sheet_index}")
        definitions = ", ".join(f"{quote_identifier(column)} BLOB" for column in physical_columns)
        placeholders = ", ".join("?" for _ in physical_columns)
        insert_sql = f"INSERT INTO {quote_identifier(table_name)} VALUES ({placeholders})"
        observed_types: list[set[str]] = [set() for _ in headers]
        # Excel has one numeric cell type and reads date cells as datetimes.
        # Retain the declared logical type only when every SAVED value confirms
        # it; values and row order still come exclusively from the workbook.
        compatible_hints = {
            header: kind
            for header, raw_kind in (expected_logical_types or {}).items()
            if header in headers and (kind := normalize_logical_type(raw_kind))
        }
        # The source hint identifies the requested date/time display mask; the
        # actual saved XLSX cell style must confirm it before we persist it.
        expected_styles = {
            header: (str(fmt), self._excel_number_format(str(fmt)))
            for header, fmt in (expected_display_formats or {}).items()
            if header in headers and str(fmt).strip()
        }
        verified_formats: set[str] = set()
        differing_formats: set[str] = set()
        inserted = 0
        batch: list[tuple[Any, ...]] = []
        self._check_cancelled()
        try:
            with self._store().connect() as connection:
                connection.execute(f"CREATE TABLE {quote_identifier(table_name)} ({definitions})")
                self._store()._set_column_aliases(connection, table_name, physical_columns, headers)
                for excel_row in rows:
                    if inserted % 256 == 0:
                        self._check_cancelled()
                    if len(excel_row) > len(headers) and any(
                        cell.value is not None for cell in excel_row[len(headers):]
                    ):
                        raise ValueError(
                            f"Excel-Tabellenblatt '{worksheet.title}' enthält Werte außerhalb der Kopfzeile"
                        )
                    values: list[Any] = []
                    for column_index in range(len(headers)):
                        cell = excel_row[column_index] if column_index < len(excel_row) else None
                        value = cell.value if cell is not None else None
                        header = headers[column_index]
                        # An explicit empty string is serialized as an empty
                        # inlineStr cell; a genuinely blank cell has type 'n'.
                        if value is None and cell is not None and cell.data_type in {"s", "inlineStr"}:
                            value = ""
                        if value is not None and header in expected_styles:
                            _requested, expected_style = expected_styles[header]
                            if str(cell.number_format) == expected_style:
                                verified_formats.add(header)
                            else:
                                differing_formats.add(header)
                        sqlite_value, logical_type = self._excel_saved_cell_value(value)
                        hint = compatible_hints.get(header)
                        if hint and not self._excel_saved_value_matches_hint(value, logical_type, hint):
                            compatible_hints.pop(header)
                        values.append(sqlite_value)
                        if logical_type:
                            observed_types[column_index].add(logical_type)
                    batch.append(tuple(values))
                    inserted += 1
                    if len(batch) >= self.chunk_size:
                        connection.executemany(insert_sql, batch)
                        batch.clear()
                        self._report_task_progress(
                            min(inserted, max(1, expected_rows)), max(1, expected_rows),
                            f"Excel-Blatt '{worksheet.title}' einlesen: {inserted}/{expected_rows} Zeilen",
                        )
                if batch:
                    connection.executemany(insert_sql, batch)
                if inserted != expected_rows:
                    raise ValueError(
                        f"Excel-Tabellenblatt '{worksheet.title}': {expected_rows} Zeilen geschrieben, "
                        f"aber {inserted} Zeilen aus der gespeicherten Datei gelesen"
                    )
                logical_types: dict[str, str] = {}
                for header, kinds in zip(headers, observed_types):
                    if header in compatible_hints:
                        logical_types[header] = compatible_hints[header]
                    elif len(kinds) == 1:
                        logical_types[header] = next(iter(kinds))
                    elif kinds == {"integer", "float"}:
                        logical_types[header] = "float"
                    elif kinds == {"date", "datetime"}:
                        logical_types[header] = "datetime"
                    # Mixed Excel cell types stay native: coercing to TEXT
                    # would otherwise silently change numeric/boolean cells.
                self._store()._set_logical_types(connection, table_name, logical_types)
                confirmed_formats = {
                    header: requested
                    for header, (requested, _style) in expected_styles.items()
                    if header in verified_formats and header not in differing_formats
                }
                self._store()._set_display_formats(connection, table_name, confirmed_formats)
        except Exception:
            # A failed or cancelled import must not expose a half-filled table.
            self._store().drop(table_name)
            raise
        return self._store().ref(table_name)

    def _excel_passthrough_view(
        self, value: DiskTableRef, settings: dict[str, Any], label: str = "excel_export_preview"
    ) -> DiskTableRef:
        output_columns, output_headers = self._excel_output_layout(value, settings)
        # Legacy preview helper (not used for exported sheet outputs).  Keep
        # previews physical too, rather than creating another rowid-less VIEW.
        select_parts = [
            f"{quote_identifier(value.physical_column(source))} AS {quote_identifier(header)}"
            for source, header in zip(output_columns, output_headers)
        ]
        renamed_types = {
            header: value.logical_types[source]
            for source, header in zip(output_columns, output_headers)
            if source in value.logical_types
        }
        renamed_formats = {
            header: value.display_formats[source]
            for source, header in zip(output_columns, output_headers)
            if source in value.display_formats
        }
        return self._store().create_as_select(
            label,
            f"SELECT {', '.join(select_parts)} FROM {quote_identifier(value.table_name)}",
            logical_types=renamed_types,
            logical_columns=output_headers,
            display_formats=renamed_formats,
        )

    def _export_preview_frame(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {}) or {}
        inputs = step.get("inputs", {}) or {}
        configured_sheets = settings.get("sheets", []) or []
        preview_sheet: dict[str, Any] = {}
        if configured_sheets:
            preview_sheet = dict(configured_sheets[0]) if isinstance(configured_sheets[0], dict) else {}
            input_name = str(preview_sheet.get("input", "source"))
            value = self._input(step, input_name)
        elif "source" in inputs:
            value = self._input(step, "source")
        else:
            value = next((self.values.get(reference) for reference in inputs.values() if reference), None)
        if isinstance(value, pd.DataFrame):
            value = self._persist_tabular_value(value, "export_preview")
        if not isinstance(value, DiskTableRef):
            raise ValueError('Keine Tabelle für die Exportvorschau vorhanden. Tabellen für den Export auswählen')
        layout_settings = self._excel_sheet_layout_settings(settings, preview_sheet)
        return self._excel_passthrough_view(value, layout_settings, "excel_export_preview")


