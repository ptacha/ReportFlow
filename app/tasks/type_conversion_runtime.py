from __future__ import annotations

import math
from datetime import date, datetime
from numbers import Number
from typing import Any

import pandas as pd

from ..date_formatting import normalize_datetime_parse_format, validate_datetime_format
from ..core.execution import StepOutcome
from ..core.record_balance import BALANCE_ROW
from ..core.types import (
    coerce_series_to_logical_type, logical_type_for_conversion, scalar_to_integer, scalar_to_text,
)
from ..conversion_errors import (
    CONVERSION_ERROR_MODE_SEPARATE,
    conversion_error_diagnostic_columns,
    conversion_error_output,
    conversion_error_schema,
)
from ..disk_table import DiskTableRef, quote_identifier
from ..core.task_diagnostics import diagnostic_value, format_row_context, require_visible_columns
from ..provenance import (
    PROVENANCE_PUBLIC_NAMES, PROVENANCE_SOURCE_ROW,
    expose_provenance_record, provenance_public_columns, visible_columns,
)


class TypeConversionTaskRuntimeMixin:
    @staticmethod
    def _require_clean_operations(step: dict[str, Any], allowed: set[str], task_name: str, require_single: bool = False) -> None:
        for rule in step.get("settings", {}).get("rules", []):
            operations = [str(value) for value in rule.get("operations", []) if str(value)]
            invalid = sorted(set(operations) - allowed)
            if invalid:
                raise ValueError(f"{task_name}: Gespeicherte Operation ist ungültig. Aufgabe erneut konfigurieren")
            if require_single and len(operations) != 1:
                raise ValueError(f"{task_name}: Pro Spalte muss genau ein Zieltyp gewählt werden")

    @staticmethod
    def _is_missing_scalar(value: Any) -> bool:
        if value is None or value is pd.NA:
            return True
        try:
            missing = pd.isna(value)
            return bool(missing)
        except (Exception, ValueError, TypeError):
            return False

    @classmethod
    def _text_value(cls, value: Any) -> str:
        return "" if cls._is_missing_scalar(value) else str(scalar_to_text(value))

    @classmethod
    def _numeric_value(cls, value: Any, decimal_separator: str, thousands_separator: str) -> float | None:
        if cls._is_missing_scalar(value):
            return None
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        if isinstance(value, Number):
            numeric = float(value)
            return numeric if math.isfinite(numeric) else None
        text = str(value).strip()
        if not text:
            return None
        if thousands_separator:
            text = text.replace(thousands_separator, "")
        if decimal_separator == ",":
            text = text.replace(",", ".")
        try:
            numeric = float(text)
        except (TypeError, ValueError):
            return None
        return numeric if math.isfinite(numeric) else None

    @staticmethod
    def _round_half_away_from_zero(value: float) -> int:
        if value >= 0:
            return math.floor(value + 0.5)
        return math.ceil(value - 0.5)

    @classmethod
    def _date_value(cls, value: Any, parse_format: str, *, date_only: bool) -> date | datetime | None:
        if cls._is_missing_scalar(value):
            return None
        if isinstance(value, pd.Timestamp):
            parsed = value.to_pydatetime()
        elif isinstance(value, datetime):
            parsed = value
        elif isinstance(value, date):
            parsed = datetime.combine(value, datetime.min.time())
        else:
            text = str(value).strip()
            if not text:
                return None
            try:
                parsed = datetime.strptime(text, parse_format)
            except (TypeError, ValueError):
                try:
                    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
                except (TypeError, ValueError):
                    return None
        return parsed.date() if date_only else parsed

    @staticmethod
    def _conversion_target_label(logical_type: str) -> str:
        return {
            "text": "Text",
            "integer": "Ganzzahl",
            "float": "Dezimalzahl",
            "boolean": "Ja/Nein (Boolean)",
            "date": "Datum",
            "datetime": "Datum und Uhrzeit",
        }.get(str(logical_type), str(logical_type))

    @classmethod
    def _coerce_with_invalid_mask(
        cls,
        series: pd.Series,
        logical_type: str,
        *,
        decimal_separator: str,
        thousands_separator: str,
        parse_format: str,
        fallback_formats: tuple[str, ...],
        integer_action: str,
    ) -> tuple[pd.Series, pd.Series, dict[int, str]]:
        """Convert one column and identify invalid non-empty values without aborting.

        The returned message dictionary is indexed by positional row number inside
        the current chunk.  It is deliberately independent from the DataFrame index
        because SQLite chunk readers restart their RangeIndex for every chunk.
        """
        non_empty = series.notna() & series.astype("string").str.strip().ne("")
        messages: dict[int, str] = {}

        if logical_type == "integer":
            values: list[Any] = []
            invalid = pd.Series(False, index=series.index)
            for position, value in enumerate(series):
                try:
                    parsed = scalar_to_integer(
                        value, decimal_separator=decimal_separator,
                        thousands_separator=thousands_separator,
                        integer_decimal_action=integer_action,
                    )
                except ValueError as exc:
                    parsed = None
                    invalid.iloc[position] = bool(non_empty.iloc[position])
                    messages[position] = str(exc)
                values.append(pd.NA if parsed is None else parsed)
            converted = pd.Series(values, index=series.index, name=series.name, dtype="Int64")
            return converted, invalid, messages

        converted = coerce_series_to_logical_type(
            series,
            logical_type,
            decimal_separator=decimal_separator,
            thousands_separator=thousands_separator,
            date_format=parse_format,
            fallback_date_formats=fallback_formats,
            integer_decimal_action=integer_action,
            errors="coerce",
        )
        invalid = non_empty & converted.isna()
        for position, is_invalid in enumerate(invalid.to_numpy(dtype=bool)):
            if not is_invalid:
                continue
            value = cls._text_value(series.iloc[position])
            if logical_type == "boolean":
                messages[position] = f'Wert kann nicht in Ja/Nein (Boolean) umgewandelt werden: "{value}"'
            elif logical_type in {"date", "datetime"}:
                messages[position] = f'Wert kann nicht in Datum umgewandelt werden: "{value}"'
            else:
                messages[position] = f'Wert kann nicht in Zahl umgewandelt werden: "{value}"'
        return converted, invalid, messages

    def _convert_data_types(self, step: dict[str, Any]) -> DiskTableRef | StepOutcome:
        self._require_clean_operations(
            step,
            {"to_string", "to_integer", "to_float", "to_boolean", "to_date", "to_datetime"},
            "Konvertierung von Spaltentypen",
            require_single=True,
        )
        settings = step.get("settings", {}) or {}
        rules = [rule for rule in settings.get("rules", []) if isinstance(rule, dict)]
        source = self._table_ref(step)
        for rule in rules:
            require_visible_columns(self, source, [str(rule.get("column", ""))], "Typkonvertierung")

        decimal_separator = str(settings.get("decimal_separator", ",") or ",")
        thousands_separator = str(settings.get("thousands_separator", "") or "")
        if thousands_separator and thousands_separator == decimal_separator:
            raise ValueError("Dezimal- und Tausendertrennzeichen dürfen nicht identisch sein")
        error_mode = str(settings.get("conversion_error_mode", "error") or "error")
        if error_mode not in {"error", "empty", CONVERSION_ERROR_MODE_SEPARATE}:
            raise ValueError("Ungültige Fehlerbehandlung für Typkonvertierung")
        error_output = conversion_error_output(settings)
        if error_mode == CONVERSION_ERROR_MODE_SEPARATE and not error_output:
            raise ValueError("Ausgabetabelle für ausgesonderte Konvertierungsfehler fehlt")

        source_date_format = str(
            settings.get("source_date_format", settings.get("date_format_mode", "%d.%m.%Y")) or "%d.%m.%Y"
        )
        target_date_format = str(settings.get("target_date_format", "%d.%m.%Y") or "%d.%m.%Y")
        source_time_format = str(
            settings.get("source_time_format", settings.get("time_format", "%H:%M:%S")) or "%H:%M:%S"
        )
        target_time_format = str(settings.get("target_time_format", "%H:%M:%S") or "%H:%M:%S")

        for format_value, label in (
            (source_date_format, "Quellformat Datum"),
            (target_date_format, "Zielformat Datum"),
            (source_time_format, "Quellformat Zeit"),
            (target_time_format, "Zielformat Zeit"),
        ):
            validate_datetime_format(format_value, label)

        integer_action = str(settings.get("integer_decimal_action", "error") or "error")

        target_types: dict[str, str] = {}
        display_formats = dict(source.display_formats)
        prepared_rules: list[tuple[str, str, str, tuple[str, ...]]] = []
        for rule in rules:
            column = str(rule.get("column", ""))
            operation = str((rule.get("operations", []) or [""])[0]).lower()
            logical_type = logical_type_for_conversion(operation)
            if not logical_type:
                raise ValueError("Gespeicherte Typkonvertierung ist ungültig. Aufgabe erneut konfigurieren")
            source_date_contains_time = any(
                token in source_date_format
                for token in ("%H", "%M", "%S", "%f", "%I", "%p", "%#H", "%#M", "%#S", "%#I")
            )
            parse_format = (
                source_date_format
                if operation == "to_date"
                else source_date_format
                if operation == "to_datetime" and source_date_contains_time
                else f"{source_date_format} {source_time_format}"
                if operation == "to_datetime"
                else ""
            )
            parse_format = normalize_datetime_parse_format(parse_format) if parse_format else parse_format
            target_parse_format = (
                target_date_format
                if operation == "to_date"
                else target_date_format
                if operation == "to_datetime" and any(
                    token in target_date_format
                    for token in ("%H", "%M", "%S", "%f", "%I", "%p", "%#H", "%#M", "%#S", "%#I")
                )
                else f"{target_date_format} {target_time_format}"
                if operation == "to_datetime"
                else ""
            )
            target_parse_format = (
                normalize_datetime_parse_format(target_parse_format)
                if target_parse_format
                else target_parse_format
            )
            fallback_formats = (
                (target_parse_format,)
                if target_parse_format and target_parse_format != parse_format
                else ()
            )
            prepared_rules.append((column, logical_type, parse_format, fallback_formats))
            target_types[column] = logical_type
            if operation == "to_date":
                display_formats[column] = target_date_format
            elif operation == "to_datetime":
                target_date_contains_time = any(
                    token in target_date_format
                    for token in ("%H", "%M", "%S", "%f", "%I", "%p", "%#H", "%#M", "%#S", "%#I")
                )
                display_formats[column] = (
                    target_date_format if target_date_contains_time else f"{target_date_format} {target_time_format}"
                )
            else:
                display_formats.pop(column, None)

        def transform(frame: pd.DataFrame, row_offset: int) -> pd.DataFrame:
            result = frame.copy()
            for column, logical_type, parse_format, fallback_formats in prepared_rules:
                try:
                    result[column] = coerce_series_to_logical_type(
                        result[column],
                        logical_type,
                        decimal_separator=decimal_separator,
                        thousands_separator=thousands_separator,
                        date_format=parse_format,
                        fallback_date_formats=fallback_formats,
                        integer_decimal_action=integer_action,
                        errors="raise" if error_mode == "error" else "coerce",
                    )
                except ValueError as exc:
                    position = None
                    try:
                        _converted, invalid, _messages = self._coerce_with_invalid_mask(
                            frame[column], logical_type,
                            decimal_separator=decimal_separator, thousands_separator=thousands_separator,
                            parse_format=parse_format, fallback_formats=fallback_formats,
                            integer_action=integer_action,
                        )
                        position = next((index for index, bad in enumerate(invalid) if bad), None)
                    except (ValueError, TypeError):
                        # Configuration errors retain their original explanation.
                        pass
                    context = ""
                    if position is not None:
                        record = {name: frame[name].iloc[position] for name in frame.columns}
                        context = ", " + format_row_context(record, row_offset + position + 1)
                        context += f", Wert {diagnostic_value(record[column])}"
                    raise ValueError(
                        f"Spalte {diagnostic_value(column)}{context}: {exc}. "
                        "Quelldaten korrigieren oder die Fehlerbehandlung "
                        "\"Fehlerhafte Zeilen aussondern\" beziehungsweise \"Leerer Wert\" ausdrücklich auswählen"
                    ) from exc
            return result

        logical_types = dict(source.logical_types)
        logical_types.update(target_types)
        if error_mode != CONVERSION_ERROR_MODE_SEPARATE:
            return self._transform_table_chunks(
                step, transform, label="type_conversion", logical_types=logical_types, display_formats=display_formats
            )

        store = self._store()
        result_table = store.new_name(str(step.get("output") or "type_conversion"))
        error_table = store.new_name(error_output)
        public_source_columns = [*visible_columns(source.columns), *provenance_public_columns(source.columns)]
        diagnostics = conversion_error_diagnostic_columns(public_source_columns)
        error_columns = conversion_error_schema(source.columns)
        balance_enabled = (not self.preview_mode and hasattr(self, '_balance_tables')
                           and not self._balance_error and BALANCE_ROW in source.columns)
        if balance_enabled:
            error_columns.append(BALANCE_ROW)
            try:
                expected_table = store.new_name('balance_conversion_kept')
                with store.connect() as connection:
                    connection.execute(f'CREATE TABLE {quote_identifier(expected_table)} '
                                       '(row_id INTEGER PRIMARY KEY)')
            except Exception as audit_exc:
                self._balance_error = f'Konvertierungsbilanz nicht abgeschlossen: {audit_exc}'
                balance_enabled = False
        error_logical_types = {
            column: kind for column, kind in source.logical_types.items()
            if column in error_columns
        }
        for provenance_column in provenance_public_columns(source.columns):
            error_logical_types[provenance_column] = (
                "integer" if provenance_column.startswith(PROVENANCE_PUBLIC_NAMES[PROVENANCE_SOURCE_ROW]) else "text"
            )
        error_logical_types[diagnostics["row"]] = "integer"
        for key in ("column", "value", "target_type", "message"):
            error_logical_types[diagnostics[key]] = "text"

        result_created = False
        error_created = False
        processed = 0
        rejected_rows = 0
        error_records_count = 0
        sample_messages: list[str] = []
        total = source.row_count

        for chunk in store.iter_chunks(source, chunk_size=self.chunk_size):
            self._check_cancelled()
            original = chunk.astype(object)
            converted_frame = chunk.copy()
            rejected_mask = pd.Series(False, index=chunk.index, dtype=bool)
            chunk_errors: list[dict[str, Any]] = []

            for column, logical_type, parse_format, fallback_formats in prepared_rules:
                converted, invalid, messages = self._coerce_with_invalid_mask(
                    converted_frame[column],
                    logical_type,
                    decimal_separator=decimal_separator,
                    thousands_separator=thousands_separator,
                    parse_format=parse_format,
                    fallback_formats=fallback_formats,
                    integer_action=integer_action,
                )
                converted_frame[column] = converted
                rejected_mask = rejected_mask | invalid
                invalid_positions = [position for position, flag in enumerate(invalid.to_numpy(dtype=bool)) if flag]
                for position in invalid_positions:
                    source_row = expose_provenance_record({
                        name: original[name].iloc[position] for name in original.columns
                    })
                    source_row[diagnostics["row"]] = processed + position + 1
                    source_row[diagnostics["column"]] = column
                    source_row[diagnostics["value"]] = self._text_value(original[column].iloc[position])
                    source_row[diagnostics["target_type"]] = self._conversion_target_label(logical_type)
                    source_row[diagnostics["message"]] = messages.get(position, "Konvertierungsfehler")
                    chunk_errors.append(source_row)
                    if len(sample_messages) < 10:
                        sample_messages.append(
                            f'Eingabezeile {processed + position + 1}, Spalte "{column}", '
                            f'Wert "{self._text_value(original[column].iloc[position])}": '
                            f'{messages.get(position, "Konvertierungsfehler")}'
                        )

            clean = converted_frame.loc[~rejected_mask].copy()
            if balance_enabled:
                try:
                    with store.connect() as connection:
                        connection.executemany(
                            f'INSERT OR IGNORE INTO {quote_identifier(expected_table)} (row_id) VALUES (?)',
                            ((int(row_id),) for row_id in clean[BALANCE_ROW]),
                        )
                except Exception as audit_exc:
                    self._balance_error = f'Konvertierungsbilanz nicht abgeschlossen: {audit_exc}'
                    balance_enabled = False
            store.append_frame(
                result_table,
                clean,
                create=not result_created,
                logical_types=logical_types,
                display_formats=display_formats,
            )
            result_created = True

            if chunk_errors:
                error_frame = pd.DataFrame(chunk_errors, columns=error_columns, dtype=object)
                error_frame = error_frame.sort_values(diagnostics["row"], kind="stable").reset_index(drop=True)
                store.append_frame(
                    error_table,
                    error_frame,
                    create=not error_created,
                    logical_types=error_logical_types,
                    display_formats=source.display_formats,
                )
                error_created = True

            rejected_rows += int(rejected_mask.sum())
            error_records_count += len(chunk_errors)
            processed += len(chunk)
            self._report_task_progress(
                min(processed, total),
                max(1, total),
                f"Zeilen verarbeitet: {min(processed, total)}/{total}",
            )

        if not result_created:
            store.append_frame(
                result_table,
                pd.DataFrame(columns=list(source.columns)),
                create=True,
                logical_types=logical_types,
                display_formats=display_formats,
            )
        if not error_created:
            store.append_frame(
                error_table,
                pd.DataFrame(columns=error_columns),
                create=True,
                logical_types=error_logical_types,
                display_formats=source.display_formats,
            )

        result_ref = store.ref(result_table)
        error_ref = store.ref(error_table)
        if balance_enabled:
            self._balance_expectations[result_ref.table_name] = expected_table
        message = ""
        if rejected_rows:
            message = (
                f"{rejected_rows} fehlerhafte Zeile(n) ausgesondert; "
                f"{error_records_count} Konvertierungsfehler in '{error_output}'"
            )
            self._warn(message)
            for sample in sample_messages:
                self._log(f"Konvertierungsfehler: {sample}")
            if error_records_count > len(sample_messages):
                self._log(
                    f"Weitere Konvertierungsfehler: {error_records_count - len(sample_messages)}. "
                    f"Vollständige Details stehen in der Ergebnistabelle '{error_output}'"
                )
            if not provenance_public_columns(source.columns):
                self._log(
                    "Hinweis: Für diese Eingabetabelle stehen keine internen Herkunftsdaten zur Verfügung. "
                    "Neu eingelesene CSV-, Excel- und MDB-Zeilen erhalten ihre genaue Herkunft automatisch"
                )
        return StepOutcome(result_ref, {error_output: error_ref}, message)

