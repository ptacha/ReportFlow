"""Export one selected input row as one UTF-8 BOM CSV, safely and in chunks."""
from __future__ import annotations

import csv
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd

from ..core.execution import StepOutcome
from ..core.record_balance import BALANCE_ROW
from ..date_formatting import format_datetime_value
from ..core.output_directories import (
    CSV_DEFAULT_SUBDIRECTORY, csv_output_directory, normalize_csv_subdirectory,
    unique_csv_directory, publish_new_directory,
)
from ..core.resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY
from ..system_columns import service_column_aliases, service_column_name

CSV_EXPORT_CONFLICT_ACTIONS = frozenset({"number", "overwrite", "abort"})
CSV_EXPORT_DELIMITERS = {"semicolon": ";", "comma": ",", "tab": "\t", "pipe": "|", "custom": None}
_NEWLINE = re.compile(r"(?:\r\n|[\r\n\v\f\x85\u2028\u2029])+", re.UNICODE)
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED_WINDOWS = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.IGNORECASE)


def csv_row_export_options(settings: dict[str, Any]) -> tuple[list[str], str, str, str, str]:
    normalize_csv_subdirectory(settings.get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY))
    selected_values = [str(item) for item in (settings.get("selected_columns") or [])]
    selected = set(selected_values)
    columns = [str(item) for item in (settings.get("selected_columns_order") or selected_values)]
    columns = [name for name in columns if name in selected]
    columns.extend(name for name in selected_values if name not in columns)
    file_column = str(settings.get("filename_column", "") or "").strip()
    conflict = str(settings.get("duplicate_names", "number") or "number")
    mode = str(settings.get("delimiter_mode", "semicolon") or "semicolon")
    delimiter = CSV_EXPORT_DELIMITERS.get(mode)
    if mode == "custom":
        delimiter = str(settings.get("custom_delimiter", ""))
    quote = str(settings.get("quote_character", '"'))
    if not columns or len(columns) != len(set(columns)) or not all(columns):
        raise ValueError("CSV-Export: Mindestens eine eindeutige Ausgabespalte auswählen")
    if not file_column:
        raise ValueError("CSV-Export: Spalte für Dateinamen auswählen")
    if conflict not in CSV_EXPORT_CONFLICT_ACTIONS:
        raise ValueError("CSV-Export: Ungültige Behandlung doppelter Dateinamen")
    if delimiter is None or len(delimiter) != 1 or delimiter in "\r\n\x00":
        raise ValueError("CSV-Export: Trennzeichen muss genau ein gültiges Zeichen sein")
    if quote not in {'"', "'", ""} or (quote and quote == delimiter):
        raise ValueError("CSV-Export: Ungültiges Anführungszeichen für dieses Trennzeichen")
    return columns, file_column, conflict, delimiter, quote


def clean_csv_text(value: Any, fmt: str = "") -> tuple[str, bool]:
    if value is None or value is pd.NA:
        return "", False
    try:
        if bool(pd.isna(value)):
            return "", False
    except (ValueError, TypeError):
        pass
    if fmt and hasattr(value, "strftime"):
        try:
            value = format_datetime_value(value, fmt)
        except (AttributeError, OSError, TypeError, ValueError):
            pass
    text = str(value).replace("\x00", "")
    stripped = _NEWLINE.sub(" ", text)
    return stripped, stripped != text


def safe_csv_basename(value: Any) -> str:
    text, _had_break = clean_csv_text(value)
    name = _INVALID_FILENAME.sub("_", text).strip().rstrip(". ")
    if not name or name in {".", ".."}:
        raise ValueError("CSV-Export: Dateiname darf nicht leer sein")
    if _RESERVED_WINDOWS.match(name):
        name = "_" + name
    # Guard long Windows components, retaining enough room for numbering.
    if len(name.encode("utf-8")) > 200:
        raise ValueError("CSV-Export: Dateiname ist zu lang (maximal 200 UTF-8-Bytes)")
    return name


def csv_row_writer(handle: Any, delimiter: str, quote: str) -> Any:
    if quote:
        return csv.writer(handle, delimiter=delimiter, quotechar=quote, quoting=csv.QUOTE_ALL,
                          doublequote=True, lineterminator="\r\n")
    return csv.writer(handle, delimiter=delimiter, quotechar=None, quoting=csv.QUOTE_NONE,
                      escapechar=None, lineterminator="\r\n")


def _check_unquoted_values(values: list[str], columns: list[str], delimiter: str, row: int | None) -> None:
    for column, value in zip(columns, values):
        if delimiter in value:
            location = f'Datensatz {row}, Spalte "{column}"' if row is not None else f'Spaltenüberschrift "{column}"'
            separator = "Tabulator" if delimiter == "\t" else repr(delimiter)
            raise ValueError(
                f"CSV-Export: {location} enthält das gewählte Trennzeichen {separator}. "
                "Ohne Anführungszeichen ist keine eindeutige Ausgabe möglich. "
                "Anführungszeichen oder ein anderes Trennzeichen auswählen. Keine Dateien veröffentlicht"
            )
    if len(values) == 1 and values[0] == "":
        raise ValueError(
            f"CSV-Export: Datensatz {row} enthält nur ein leeres Feld. "
            "Ohne Anführungszeichen wäre die Datenzeile nicht von einer Leerzeile unterscheidbar. "
            "Anführungszeichen auswählen. Keine Dateien veröffentlicht"
        )


def _unique_csv_name(basename: str, conflict: str, occupied: set[str], folder: Path) -> str:
    initial = f"{basename}.csv"
    candidate = initial
    number = 2
    while candidate.casefold() in occupied:
        if conflict == "abort":
            raise FileExistsError(f'CSV-Export: Doppelter Dateiname "{candidate}". Export abgebrochen')
        if conflict == "overwrite":
            break
        candidate = f"{basename}_{number}.csv"
        number += 1
    occupied.add(candidate.casefold())
    return candidate


class CsvRowExportRuntimeMixin:
    def _csv_row_export(self, step: dict[str, Any]) -> StepOutcome:
        settings = step.get("settings", {}) or {}
        columns, filename_column, conflict, delimiter, quote = csv_row_export_options(settings)
        source = self._table_ref(step)
        self._require_ref_columns(source, [*columns, filename_column], "CSV-Export")
        # Never accept a destination from task settings, including legacy
        # scenarios: each task can only publish under its own scenario results.
        base_dir = self.repository.results_dir(self.scenario_id)
        base_dir = Path(os.path.abspath(os.path.normpath(os.fspath(base_dir))))
        proposed = csv_output_directory(settings, base_dir, self._run_output_stamp)
        target = proposed
        self._csv_created_directory = False
        if not self.preview_mode:
            key = str(step.get("id", "") or step.get("name", ""))
            planned = self._planned_output_paths.get(key)
            published = getattr(self, "_csv_published_paths", set())
            if planned is None or planned in published:
                target = unique_csv_directory(proposed, self._planned_output_paths.values())
                GLOBAL_OUTPUT_RESOURCE_REGISTRY.reserve(
                    self.resource_owner_id, [target], directory_paths=[target],
                    owner_label=str(self.scenario.get("name", "Szenario")),
                )
                if not self._registry_release_registered:
                    self.resource_scope.add_closer(
                        lambda owner=self.resource_owner_id: GLOBAL_OUTPUT_RESOURCE_REGISTRY.release_owner(owner)
                    )
                    self._registry_release_registered = True
                self._planned_output_paths[key] = target
                if target != proposed:
                    self._log(f"CSV-Ausgabeordner bereits vergeben. Automatisch zugewiesen: {target}")
            else:
                target = planned
            if target.parent != base_dir:
                raise ValueError(f"CSV-Export: Geplanter Ausgabeordner liegt außerhalb des Zielverzeichnisses: {target}")
            if os.path.lexists(target):
                raise FileExistsError(
                    f"CSV-Export: Geplanter Ausgabeordner ist inzwischen belegt: {target}. "
                    "Export erneut starten; vorhandene Daten bleiben unverändert"
                )
        self._log(f"CSV-Export: Zielverzeichnis {target}; {source.row_count} Datensätze")
        track_balance = (not self.preview_mode and not getattr(self, "_balance_error", "")
                         and source.table_name in getattr(self, "_balance_tables", {})
                         and BALANCE_ROW in source.columns)
        all_columns = list(dict.fromkeys([*columns, filename_column, *([BALANCE_ROW] if track_balance else [])]))
        retained_source_rows: dict[str, int] = {}
        formats = source.display_formats
        used_names: set[str] = set()
        seen_counts: dict[str, int] = {}
        existing_case: dict[str, str] = {}
        cleaned_cells = 0
        cleaned_rows = 0
        produced = 0
        samples: list[dict[str, Any]] = []
        preview_filename_column = service_column_aliases(
            columns, [service_column_name("CSV-Dateiname")],
        )[service_column_name("CSV-Dateiname")]
        headers = [clean_csv_text(column)[0] for column in columns]
        if not quote:
            _check_unquoted_values(headers, columns, delimiter, None)
        if not self.preview_mode:
            base_dir.mkdir(parents=True, exist_ok=True)
            staged = Path(tempfile.mkdtemp(prefix=".rf_csv_export_", dir=base_dir))
        else:
            staged = None
        try:
            for chunk in self._store().iter_chunks(source, columns=all_columns, chunk_size=self.chunk_size):
                for row in chunk.itertuples(index=False, name=None):
                    self._check_cancelled()
                    record = dict(zip(all_columns, row))
                    _, filename_had_break = clean_csv_text(record[filename_column])
                    try:
                        basename = safe_csv_basename(record[filename_column])
                    except ValueError as exc:
                        reason = str(exc).removeprefix("CSV-Export: ")
                        raise ValueError(
                            f'CSV-Export: Datensatz {produced + 1}, Spalte "{filename_column}": {reason}. '
                            'Dateinamenspalte prüfen. Keine Dateien veröffentlicht'
                        ) from exc
                    if conflict == "overwrite":
                        proposed = f"{basename}.csv"
                        filename = existing_case.setdefault(proposed.casefold(), proposed)
                        used_names.add(filename.casefold())
                    else:
                        filename = _unique_csv_name(basename, conflict, used_names, target)
                    seen_counts[filename.casefold()] = seen_counts.get(filename.casefold(), 0) + 1
                    if track_balance:
                        # An overwritten CSV contains only the LAST matching source
                        # row; count the actual published files, not attempted writes.
                        retained_source_rows[filename.casefold()] = int(record[BALANCE_ROW])
                    row_had_break = filename_had_break
                    if filename_had_break and filename_column not in columns:
                        cleaned_cells += 1
                    values = []
                    for column in columns:
                        text, replaced = clean_csv_text(record[column], formats.get(column, ""))
                        cleaned_cells += int(replaced)
                        row_had_break |= replaced
                        values.append(text)
                    headers = []
                    for column in columns:
                        text, replaced = clean_csv_text(column)
                        cleaned_cells += int(replaced)
                        row_had_break |= replaced
                        headers.append(text)
                    cleaned_rows += int(row_had_break)
                    if not quote:
                        _check_unquoted_values(values, columns, delimiter, produced + 1)
                    if self.preview_mode:
                        samples.append({preview_filename_column: filename, **dict(zip(columns, values))})
                        if len(samples) >= self.preview_row_limit:
                            break
                    else:
                        with (staged / filename).open("w", encoding="utf-8-sig", newline="") as handle:
                            writer = csv_row_writer(handle, delimiter, quote)
                            writer.writerow(headers)
                            writer.writerow(values)
                    produced += 1
                    if self._is_progress_checkpoint(produced, source.row_count, interval=50):
                        self._report_task_progress(produced, source.row_count, f"CSV-Dateien vorbereitet: {produced}/{source.row_count}")
                if self.preview_mode and len(samples) >= self.preview_row_limit:
                    break
            if cleaned_cells:
                self._warn(f"CSV-Export: Zeilenumbrüche in {cleaned_cells} Zelle(n) aus {cleaned_rows} Datensatz/Datensätzen durch Leerzeichen ersetzt")
            if self.preview_mode:
                return StepOutcome(value=pd.DataFrame(samples, columns=[preview_filename_column, *columns]),
                                   message=f"Vorschau: {len(samples)} CSV-Dateien; keine Dateien geschrieben")
            self._check_cancelled()
            # Никакого слияния/замены файлов в существующем каталоге.
            # Одна атомарная публикация; даже чужой пустой каталог не заменяется.
            publish_new_directory(staged, target)
            staged = None
            self._csv_created_directory = True
            published = set(getattr(self, "_csv_published_paths", set()))
            published.add(target)
            self._csv_published_paths = published
            self._log(f"CSV-Export abgeschlossen: {produced} Datensätze, {len(seen_counts)} CSV-Dateien, Ordner: {target}")
            if track_balance:
                self._balance_pending_export[str(step.get('id', ''))] = {
                    'csv_source': source.table_name,
                    'csv_retained_rows': tuple(retained_source_rows.values()),
                    'csv_processed_rows': produced,
                    'csv_files': len(seen_counts),
                }
            return StepOutcome(value=source, result_file=target,
                               message=f"{produced} Datensätze nach CSV exportiert")
        finally:
            if staged is not None:
                shutil.rmtree(staged, ignore_errors=True)
