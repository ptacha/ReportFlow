from __future__ import annotations

import csv
import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..core.execution import StepOutcome
from ..core.output_directories import output_path_key
from ..core.resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY
from ..core.types import is_missing_scalar
from ..date_formatting import format_datetime_value
from ..disk_table import DiskTableRef, quote_identifier
from ..provenance import visible_columns, is_internal_provenance_column
from .csv_row_export_runtime import CSV_EXPORT_DELIMITERS


TABLE_GROUP_OPERATIONS = {
    "count_rows": "Anzahl der Zeilen",
    "count_nonempty": "Anzahl nicht leerer Werte",
    "count_distinct": "Anzahl eindeutiger Werte",
    "sum": "Summe",
    "min": "Minimum",
    "max": "Maximum",
}
CSV_TABLE_EXPORT_DEFAULT_NAME = "tabelle_{datetime}.csv"
_WINDOWS_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.IGNORECASE)
_COUNT_OPERATIONS = frozenset({"count_rows", "count_nonempty", "count_distinct"})


@dataclass(frozen=True)
class AggregationSpec:
    operation: str
    column: str
    output: str


def _configured_columns(value: Any, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(column, str) or not column.strip() or is_internal_provenance_column(column)
        for column in value
    ):
        raise ValueError(f"{label}: Ungültige Spaltenauswahl")
    if len(value) != len(set(value)):
        raise ValueError(f"{label}: Dieselbe Spalte ist mehrfach ausgewählt")
    return tuple(value)


def table_group_options(settings: Mapping[str, Any]) -> tuple[tuple[str, ...], tuple[AggregationSpec, ...]]:
    groups = _configured_columns(settings.get("group_columns"), "Gruppierung")
    configured = settings.get("aggregations")
    if not isinstance(configured, (list, tuple)) or not configured:
        raise ValueError("Gruppierung: Mindestens eine Aggregation festlegen")
    outputs = set(groups)
    aggregations: list[AggregationSpec] = []
    for item in configured:
        if not isinstance(item, Mapping):
            raise ValueError("Gruppierung: Ungültige Aggregationsregel")
        operation = str(item.get("operation") or "")
        column = str(item.get("column") or "") if operation != "count_rows" else ""
        output = str(item.get("output") or "").strip()
        if operation not in TABLE_GROUP_OPERATIONS:
            raise ValueError("Gruppierung: Gültige Aggregationsart auswählen")
        if operation != "count_rows" and (not column.strip() or is_internal_provenance_column(column)):
            raise ValueError(f"Gruppierung: Eingabespalte für „{TABLE_GROUP_OPERATIONS[operation]}“ auswählen")
        if not output or is_internal_provenance_column(output) or "\x00" in output:
            raise ValueError("Gruppierung: Gültigen Namen für jede Ergebnisspalte angeben")
        if output in outputs:
            raise ValueError(f"Gruppierung: Ergebnisspalte „{output}“ ist mehrfach vorhanden")
        outputs.add(output)
        aggregations.append(AggregationSpec(operation, column, output))
    return groups, tuple(aggregations)


def table_group_result_columns(settings: Mapping[str, Any]) -> list[str]:
    groups, aggregations = table_group_options(settings)
    return [*groups, *(item.output for item in aggregations)]


def table_group_result_types(settings: Mapping[str, Any], source_types: Mapping[str, str]) -> dict[str, str]:
    groups, aggregations = table_group_options(settings)
    result = {column: source_types[column] for column in groups if source_types.get(column)}
    for item in aggregations:
        kind = "integer" if item.operation in _COUNT_OPERATIONS else source_types.get(item.column)
        if kind:
            result[item.output] = kind
    return result


@dataclass(frozen=True)
class CsvTableExportOptions:
    file_name: str
    encoding: str
    delimiter: str
    include_header: bool
    overwrite: bool
    selected_columns: tuple[str, ...]


def csv_table_export_file_name(value: Any) -> str:
    name = str(value or "").strip()
    literal = name.replace("{datetime}", "20000101_000000")
    if not name or name.endswith(".") or _WINDOWS_INVALID.search(name) or "{" in literal or "}" in literal:
        raise ValueError("CSV-Tabellenexport: Einen Dateinamen ohne Pfad angeben, optional mit {datetime}")
    suffix = Path(name).suffix
    if suffix and suffix.lower() != ".csv":
        raise ValueError("CSV-Tabellenexport: Dateiendung .csv verwenden")
    if _WINDOWS_RESERVED.match(literal) or (suffix and name[:-len(suffix)].strip(" .") == ""):
        raise ValueError("CSV-Tabellenexport: Dieser Dateiname ist unter Windows ungültig oder reserviert")
    if not suffix:
        name += ".csv"
        literal += ".csv"
    if len(literal.encode("utf-8")) > 200:
        raise ValueError("CSV-Tabellenexport: Dateiname ist zu lang")
    return name


def csv_table_export_options(settings: Mapping[str, Any]) -> CsvTableExportOptions:
    file_name = csv_table_export_file_name(settings.get("output_file_name", CSV_TABLE_EXPORT_DEFAULT_NAME))
    encoding = str(settings.get("encoding", "utf-8-sig"))
    if encoding not in {"utf-8", "utf-8-sig"}:
        raise ValueError("CSV-Tabellenexport: UTF-8 mit oder ohne BOM auswählen")
    mode = str(settings.get("delimiter_mode", "semicolon"))
    delimiter = settings.get("custom_delimiter") if mode == "custom" else CSV_EXPORT_DELIMITERS.get(mode)
    if not isinstance(delimiter, str) or len(delimiter) != 1 or delimiter in '"\r\n\x00':
        raise ValueError("CSV-Tabellenexport: Ein gültiges Trennzeichen auswählen")
    return CsvTableExportOptions(file_name, encoding, delimiter, bool(settings.get("include_header", True)),
                                 bool(settings.get("overwrite", False)),
                                 _configured_columns(settings.get("selected_columns"), "CSV-Tabellenexport"))


def csv_table_export_path(settings: Mapping[str, Any], base_dir: Path, stamp: str) -> Path:
    options = csv_table_export_options(settings)
    name = csv_table_export_file_name(options.file_name.replace("{datetime}", stamp))
    return Path(os.path.abspath(os.path.normpath(os.fspath(base_dir)))) / name


def _nonempty_value(expression: str) -> str:
    return f"CASE WHEN VALUE_NON_EMPTY({expression}) THEN {expression} END"


def _csv_value(value: Any, display_format: str = "") -> str:
    if is_missing_scalar(value):
        return ""
    if display_format and hasattr(value, "strftime"):
        return format_datetime_value(value, display_format)
    return str(value)


def _publish_csv(staged: Path, destination: Path, *, overwrite: bool) -> None:
    try:
        if overwrite:
            os.replace(staged, destination)
        elif os.name == "nt":
            os.rename(staged, destination)
        else:
            os.link(staged, destination)
    except FileExistsError as exc:
        raise FileExistsError(f"CSV-Tabellenexport: Ausgabedatei ist bereits vorhanden: {destination}") from exc


class TableAggregationRuntimeMixin:
    def _table_group(self, step: dict[str, Any]) -> StepOutcome:
        settings = step.get("settings", {}) or {}
        groups, aggregations = table_group_options(settings)
        source = self._table_ref(step)
        self._require_ref_columns(source, [*groups, *(item.column for item in aggregations)], "Gruppierung")
        store = self._store()
        source_sql = quote_identifier(source.table_name)
        keys = [_nonempty_value(self._quoted_ref_column(source, column, "src")) for column in groups]
        outputs = [*keys]
        formats = {column: source.display_formats[column] for column in groups if column in source.display_formats}
        untyped_sums: set[str] = set()
        for item in aggregations:
            if item.operation == "count_rows":
                outputs.append("COUNT(*)")
                continue
            value = self._quoted_ref_column(source, item.column, "src")
            nonempty = _nonempty_value(value)
            if item.operation == "count_nonempty":
                outputs.append(f"COUNT({nonempty})")
            elif item.operation == "count_distinct":
                outputs.append(f"COUNT(DISTINCT {nonempty})")
            elif item.operation == "sum":
                kind = source.logical_types.get(item.column, "")
                if kind and kind not in {"integer", "float"}:
                    raise ValueError(f"Gruppierung: Spalte „{item.column}“ vor der Summenbildung in Zahlen umwandeln")
                if not kind:
                    untyped_sums.add(item.column)
                outputs.append(f"SUM({nonempty})")
            else:
                outputs.append(f"{item.operation.upper()}({nonempty})")
                if item.column in source.display_formats:
                    formats[item.output] = source.display_formats[item.column]
        if untyped_sums:
            with store.connect() as connection:
                for column in sorted(untyped_sums):
                    value = self._quoted_ref_column(source, column)
                    self._check_cancelled()
                    invalid = connection.execute(
                        f"SELECT 1 FROM {source_sql} WHERE VALUE_NON_EMPTY({value}) "
                        f"AND TYPEOF({value}) NOT IN ('integer', 'real') LIMIT 1"
                    ).fetchone()
                    if invalid is not None:
                        raise ValueError(f"Gruppierung: Spalte „{column}“ vor der Summenbildung in Zahlen umwandeln")
        select = f"SELECT {', '.join(f'{expr} AS rf_{index}' for index, expr in enumerate(outputs))} FROM {source_sql} AS src"
        if keys:
            select += f" GROUP BY {', '.join(keys)} ORDER BY MIN(src.rowid)"
        columns = [*groups, *(item.output for item in aggregations)]
        try:
            result = store.create_as_select(
                str(step.get("output") or "gruppierung"), select, logical_columns=columns,
                logical_types=table_group_result_types(settings, source.logical_types),
                display_formats=formats, check_cancelled=self._check_cancelled,
            )
        except sqlite3.OperationalError as exc:
            if "integer overflow" not in str(exc).lower():
                raise
            raise ValueError("Gruppierung: Eine Ganzzahlsumme überschreitet den unterstützten Zahlenbereich") from exc
        if not self.preview_mode and source.table_name in getattr(self, "_balance_tables", {}) and not self._balance_error:
            self._link_group_source(source, result, groups, keys)
        return StepOutcome(result, message=f"{source.row_count} Datensätze in {result.row_count} Gruppen zusammengefasst")

    def _link_group_source(self, source: DiskTableRef, result: DiskTableRef, groups: tuple[str, ...], keys: list[str]) -> None:
        store = self._store()
        link_table = store.new_name("balance_group_links")
        condition = " AND ".join(
            f"{self._quoted_ref_column(result, column, 'dest')} IS {source_key}"
            for column, source_key in zip(groups, keys)
        ) or "1=1"
        with store.connect() as connection:
            cancelled = []

            def check() -> int:
                try:
                    self._check_cancelled()
                except Exception as exc:
                    cancelled.append(exc)
                    return 1
                return 0

            self._check_cancelled()
            connection.set_progress_handler(check, 10_000)
            try:
                connection.execute(
                    f"CREATE TABLE {quote_identifier(link_table)} AS "
                    f"SELECT dest.rowid AS out_row, 0 AS src_index, src.rowid AS src_row "
                    f"FROM {quote_identifier(source.table_name)} src "
                    f"JOIN {quote_identifier(result.table_name)} dest ON {condition}"
                )
            except sqlite3.Error:
                if cancelled:
                    raise cancelled[0]
                raise
            finally:
                connection.set_progress_handler(None, 0)
        self._balance_pending_links[result.table_name] = {
            "type": "group", "table": link_table, "allow_empty_summary": not groups and source.row_count == 0,
        }

    def _csv_table_export(self, step: dict[str, Any]) -> StepOutcome:
        settings = step.get("settings", {}) or {}
        options = csv_table_export_options(settings)
        source = self._table_ref(step)
        columns = list(options.selected_columns or visible_columns(source.columns))
        if not columns:
            raise ValueError("CSV-Tabellenexport: Keine Ausgabespalten vorhanden")
        self._require_ref_columns(source, columns, "CSV-Tabellenexport")
        store = self._store()
        if self.preview_mode:
            frame = store.head(source, self.preview_row_limit).loc[:, columns]
            return StepOutcome(frame, message=f"Vorschau: {len(frame)} Datensätze")

        target = csv_table_export_path(settings, self.repository.results_dir(self.scenario_id), self._run_output_stamp)
        key = str(step.get("id") or "").strip() or str(step.get("name", "Aufgabe"))
        planned = self._planned_output_paths
        if any(output_path_key(path) == output_path_key(target) for other, path in planned.items() if other != key):
            raise ValueError(f"CSV-Tabellenexport: Mehrere Aufgaben schreiben in {target}")
        if key in planned and output_path_key(planned[key]) != output_path_key(target):
            raise ValueError(f"CSV-Tabellenexport: Geplanter Ausgabepfad stimmt nicht überein: {target}")
        self._assert_output_is_not_source(target)
        GLOBAL_OUTPUT_RESOURCE_REGISTRY.reserve(
            self.resource_owner_id, [target], owner_label=str(self.scenario.get("name", "Szenario")),
        )
        if not self._registry_release_registered:
            self.resource_scope.add_closer(lambda owner=self.resource_owner_id: GLOBAL_OUTPUT_RESOURCE_REGISTRY.release_owner(owner))
            self._registry_release_registered = True
        planned[key] = target
        if target.is_dir() or (not options.overwrite and os.path.lexists(target)):
            raise FileExistsError(f"CSV-Tabellenexport: Ausgabedatei ist bereits vorhanden: {target}")
        self._check_cancelled()
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = 0
        staged: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding=options.encoding, newline="", prefix=".rf_csv_table_", suffix=".tmp",
                dir=target.parent, delete=False,
            ) as handle:
                staged = Path(handle.name)
                # Emit the chosen encoding marker even for an empty, headerless table.
                handle.write("")
                writer = csv.writer(handle, delimiter=options.delimiter, lineterminator="\r\n")
                if options.include_header:
                    writer.writerow(columns)
                formats = [source.display_formats.get(column, "") for column in columns]
                for chunk in store.iter_chunks(source, columns=columns, chunk_size=self.chunk_size):
                    for row in chunk.itertuples(index=False, name=None):
                        self._check_cancelled()
                        writer.writerow([_csv_value(value, fmt) for value, fmt in zip(row, formats)])
                        rows += 1
                    self._report_task_progress(rows, source.row_count, f"CSV-Tabelle vorbereitet: {rows}/{source.row_count}")
            if rows != source.row_count:
                raise RuntimeError("CSV-Tabellenexport: Zeilenzahl hat sich während des Exports geändert")
            self._check_cancelled()
            self._assert_output_is_not_source(target)
            _publish_csv(staged, target, overwrite=options.overwrite)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
        return StepOutcome(source, message=f"{rows} Datensätze nach CSV exportiert", result_file=target)
