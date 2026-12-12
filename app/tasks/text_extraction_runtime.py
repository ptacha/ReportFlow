"""Append text extractions in one bounded pass over the original input columns."""
from __future__ import annotations

from typing import Any

import pandas as pd

from ..core.text_extraction import TASK_LABEL, TextExtractionValueError, extract_text_part, normalize_extraction_rules
from ..core.types import is_missing_scalar, normalize_logical_type
from ..date_formatting import format_datetime_value
from ..disk_table import DiskTableRef
from ..provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW


def extraction_input_text(value: Any, logical_type: str = "", display_format: str = "") -> str | None:
    """Format full stored values, without preview truncation/escaping/cleanup."""
    if is_missing_scalar(value):
        return None
    if isinstance(value, str):
        return value
    if normalize_logical_type(logical_type) in {"date", "datetime"} and display_format:
        return format_datetime_value(value, display_format)
    return str(value)


class TextExtractionTaskRuntimeMixin:
    def _extract_text_parts(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {}) or {}
        source = self._table_ref(step)
        rules = normalize_extraction_rules(settings.get("extractions", []), source.columns,
                                           error_mode=settings.get("error_mode", "empty"),
                                           fixed_value=settings.get("fixed_value", ""))
        logical_types = dict(source.logical_types)
        formats = dict(source.display_formats)
        for rule in rules:
            logical_types[rule["name"]] = "text"
            formats.pop(rule["name"], None)
        columns = [*source.columns, *(rule["name"] for rule in rules)]
        failures = {"empty": 0, "fixed": 0}
        examples: list[str] = []

        def row_context(frame: pd.DataFrame, offset: int, position: int, rule: dict[str, Any]) -> str:
            coordinates = [f'Ergebniszeile {offset + position + 1}', f'Quellspalte \"{rule["column"]}\"',
                           f'Neue Spalte \"{rule["name"]}\"']
            for field, label in [(PROVENANCE_SOURCE_FILE, "Quelldatei"), (PROVENANCE_SOURCE_ROW, "Quellzeile")]:
                if field in frame:
                    value = frame[field].iloc[position]
                    if not is_missing_scalar(value) and str(value) != "":
                        coordinates.append(f'{label} \"{value}\"')
            return ", ".join(coordinates)

        def transform(frame: pd.DataFrame, offset: int) -> pd.DataFrame:
            result = frame.copy()
            # Reuse full, formatted text when several definitions read one input.
            cache: dict[str, list[str | None]] = {}
            for rule in rules:
                column = rule["column"]
                if column not in cache:
                    cache[column] = [extraction_input_text(value, source.logical_types.get(column, ""),
                                                           source.display_formats.get(column, ""))
                                     for value in frame[column].array]
                values: list[str | None] = []

                def record_failure(reason: str) -> None:
                    failures[rule["error_mode"]] += 1
                    if len(examples) < 3:
                        examples.append(f'{row_context(frame, offset, position, rule)}: {reason}')

                for position, text in enumerate(cache[column]):
                    if position % 1000 == 0:
                        self._check_cancelled()
                    try:
                        values.append(extract_text_part(text, rule, on_failure=record_failure))
                    except TextExtractionValueError as exc:
                        raise TextExtractionValueError(f'{TASK_LABEL}: {row_context(frame, offset, position, rule)}: {exc}') from exc
                result[rule["name"]] = pd.Series(values, index=frame.index, dtype="string")
            return result

        result = self._transform_table_chunks(step, transform, label="extract_text_parts",
                                              logical_types=logical_types, display_formats=formats,
                                              output_columns=columns)
        total_failures = sum(failures.values())
        if total_failures:
            self._log(f'{TASK_LABEL}: {total_failures} fehlgeschlagene Extraktion(en); '
                      f'NULL-Ersatz: {failures["empty"]}; fester Ersatzwert: {failures["fixed"]}')
            for example in examples:
                self._log(f'{TASK_LABEL}: Beispiel: {example}')
        self._log(f"{TASK_LABEL}: {len(rules)} neue Textspalte(n); {result.row_count} Zeile(n)")
        return result
