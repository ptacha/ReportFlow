from __future__ import annotations

from typing import Any

import pandas as pd

from ..core.types import coerce_scalar_to_logical_type, normalize_logical_type
from ..core.numeric_comparison import numeric_equality_mask
from ..disk_table import DiskTableRef
from ..texts_de import MSG_REPLACEMENT_RULE_REQUIRED


class ReplacementTaskRuntimeMixin:
    @staticmethod
    def _replacement_bool_value(text: str) -> bool | None:
        normalized = str(text).strip().casefold()
        if normalized in {"1", "true", "wahr", "yes", "ja"}:
            return True
        if normalized in {"0", "false", "falsch", "no", "nein"}:
            return False
        return None

    @classmethod
    def _replacement_value_for_series(cls, series: pd.Series, text: str) -> tuple[Any, bool]:
        raw = str(text)
        if pd.api.types.is_bool_dtype(series.dtype):
            value = cls._replacement_bool_value(raw)
            return value, value is not None
        if pd.api.types.is_integer_dtype(series.dtype):
            try:
                value = int(raw.strip())
            except (TypeError, ValueError):
                return raw, False
            return value, True
        if pd.api.types.is_float_dtype(series.dtype):
            try:
                value = float(raw.strip().replace(",", "."))
            except (TypeError, ValueError):
                return raw, False
            return value, True
        if pd.api.types.is_datetime64_any_dtype(series.dtype):
            try:
                value = pd.to_datetime(raw, errors="raise")
            except Exception:
                return raw, False
            return value, True
        return raw, True


    @staticmethod
    def _replace_text_literal(value: Any, old_text: str, new_text: str, *, case_sensitive: bool) -> Any:
        if pd.isna(value):
            return pd.NA
        text = str(value)
        if not old_text:
            return text
        if case_sensitive:
            return text.replace(old_text, new_text)

        needle = old_text.casefold()
        if not needle:
            return text

        folded_parts: list[str] = []
        boundaries: dict[int, int] = {0: 0}
        offset = 0
        for index, char in enumerate(text):
            folded = char.casefold()
            folded_parts.append(folded)
            offset += len(folded)
            boundaries[offset] = index + 1
        folded_text = "".join(folded_parts)

        result: list[str] = []
        original_cursor = 0
        search_from = 0
        while True:
            start = folded_text.find(needle, search_from)
            if start < 0:
                break
            end = start + len(needle)
            if start not in boundaries or end not in boundaries:
                search_from = start + 1
                continue
            original_start = boundaries[start]
            original_end = boundaries[end]
            result.append(text[original_cursor:original_start])
            result.append(new_text)
            original_cursor = original_end
            search_from = end
        if not result:
            return text
        result.append(text[original_cursor:])
        return "".join(result)

    @classmethod
    def _replacement_value_for_logical_type(
        cls, logical_kind: str, series: pd.Series, text: str
    ) -> tuple[Any, bool]:
        raw = str(text)
        kind = normalize_logical_type(logical_kind)
        if not kind:
            return cls._replacement_value_for_series(series, raw)
        try:
            return coerce_scalar_to_logical_type(raw, kind, decimal_separator="," if kind == "float" and "," in raw else "."), True
        except (TypeError, ValueError):
            return raw, False


    def _replace_column_values(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {}) or {}
        rules = [rule for rule in (settings.get("rules", []) or []) if isinstance(rule, dict) and str(rule.get("column", "")).strip()]
        if not rules:
            raise ValueError(MSG_REPLACEMENT_RULE_REQUIRED)
        for rule in rules:
            match_mode = str(rule.get("match_mode", "whole") or "whole").strip().lower()
            if match_mode not in {"whole", "substring"}:
                raise ValueError(f'Unbekannter Suchmodus: {match_mode}')
            if match_mode == "substring" and not str(rule.get("old_value", "")):
                raise ValueError("Bei Suchmodus Textstelle darf der alte Wert nicht leer sein")
        source = self._table_ref(step)
        for rule in rules:
            self._require_ref_columns(source, [str(rule.get("column", "")).strip()], "Ersetzung von Werten")

        target_sources: dict[str, str] = {}
        output_columns = list(source.columns)
        for rule in rules:
            source_column = str(rule.get("column", "")).strip()
            target_column = str(rule.get("target_column", "")).strip()
            if not target_column or target_column == source_column:
                continue
            if target_column in source.columns:
                raise ValueError(
                    f'Zielspalte "{target_column}" ist bereits vorhanden. Für eine neue Spalte einen anderen Namen verwenden'
                )
            previous_source = target_sources.get(target_column)
            if previous_source and previous_source != source_column:
                raise ValueError(
                    f'Zielspalte "{target_column}" wird aus mehreren Quellspalten befüllt. Für jede Quellspalte eine eigene Zielspalte verwenden'
                )
            target_sources[target_column] = source_column
            if target_column not in output_columns:
                output_columns.append(target_column)

        case_sensitive = bool(settings.get("case_sensitive", True))
        replacement_counts = [0 for _ in rules]
        logical_types = dict(source.logical_types)
        display_formats = dict(source.display_formats)
        for target_column, source_column in target_sources.items():
            if source_column in logical_types:
                logical_types[target_column] = logical_types[source_column]
            if source_column in display_formats:
                display_formats[target_column] = display_formats[source_column]

        # Output storage may need text because of a later replacement, while
        # matching must still use the current (initially source) value type.
        initial_types = dict(logical_types)

        typed_probe = self._store().head(source, 1) if source.row_count else pd.DataFrame(columns=source.columns)
        for rule in rules:
            source_column = str(rule.get("column", "")).strip()
            target_column = str(rule.get("target_column", "")).strip() or source_column
            match_mode = str(rule.get("match_mode", "whole") or "whole").strip().lower()
            if match_mode == "substring":
                logical_types[target_column] = "text"
                continue
            # A whole-value replacement with an empty target clears the cell.
            # NULL is valid for every supported nullable logical type.
            if str(rule.get("new_value", "")) == "":
                continue
            logical_kind = normalize_logical_type(logical_types.get(target_column, logical_types.get(source_column, "")))
            if not logical_kind or source_column not in typed_probe.columns:
                continue
            probe = typed_probe[source_column]
            _value, compatible = self._replacement_value_for_logical_type(
                logical_kind, probe, str(rule.get("new_value", ""))
            )
            if not compatible:
                logical_types[target_column] = "text"

        for rule in rules:
            target_column = str(rule.get("target_column", "")).strip() or str(rule.get("column", "")).strip()
            if logical_types.get(target_column) == "text":
                display_formats.pop(target_column, None)

        def transform(frame: pd.DataFrame, _offset: int) -> pd.DataFrame:
            result = frame.copy()
            current_types = dict(initial_types)
            for target_column, source_column in target_sources.items():
                result[target_column] = result[source_column].copy()

            for index, rule in enumerate(rules):
                source_column = str(rule.get("column", "")).strip()
                target_column = str(rule.get("target_column", "")).strip() or source_column
                old_text = str(rule.get("old_value", ""))
                new_text = str(rule.get("new_value", ""))

                match_mode = str(rule.get("match_mode", "whole") or "whole").strip().lower()
                comparison_series = result[target_column]

                if match_mode == "substring":
                    target_series = comparison_series.astype("string")
                    replaced = target_series.map(
                        lambda value: self._replace_text_literal(
                            value, old_text, new_text, case_sensitive=case_sensitive
                        ),
                        na_action=None,
                    ).astype("string")
                    mask = target_series.notna() & replaced.ne(target_series).fillna(False)
                    matched = int(mask.sum())
                    if not matched:
                        continue
                    replacement_counts[index] += matched
                    result[target_column] = replaced
                    logical_types[target_column] = "text"
                    current_types[target_column] = "text"
                    continue

                comparison_kind = str(current_types.get(target_column, "")).lower()
                if old_text == "":
                    mask = comparison_series.isna() | comparison_series.astype("string").fillna("").eq("")
                elif (pd.api.types.is_numeric_dtype(comparison_series.dtype)
                      and not pd.api.types.is_bool_dtype(comparison_series.dtype)) or comparison_kind in {"integer", "float"}:
                    mask = numeric_equality_mask(comparison_series, old_text)
                elif comparison_kind in {"boolean", "date", "datetime"}:
                    old_value, compatible = self._replacement_value_for_logical_type(
                        comparison_kind, comparison_series, old_text
                    )
                    mask = comparison_series.eq(old_value) if compatible else comparison_series.astype("string").eq(old_text)
                elif pd.api.types.is_bool_dtype(comparison_series.dtype):
                    old_value = self._replacement_bool_value(old_text)
                    mask = comparison_series.eq(old_value) if old_value is not None else comparison_series.astype("string").eq(old_text)
                elif pd.api.types.is_datetime64_any_dtype(comparison_series.dtype):
                    old_value, compatible = self._replacement_value_for_series(comparison_series, old_text)
                    mask = comparison_series.eq(old_value) if compatible else comparison_series.astype("string").eq(old_text)
                else:
                    text_series = comparison_series.astype("string").fillna("")
                    if case_sensitive:
                        mask = text_series.eq(old_text)
                    else:
                        mask = text_series.str.casefold().eq(old_text.casefold())

                matched = int(mask.fillna(False).sum())
                if not matched:
                    continue
                replacement_counts[index] += matched
                target_series = result[target_column]
                target_kind = str(current_types.get(target_column, "")).lower()
                if target_kind == "text":
                    result[target_column] = target_series.astype("string")
                    target_series = result[target_column]
                    current_types[target_column] = "text"
                if new_text == "":
                    replacement: Any = pd.NA
                else:
                    replacement, compatible = self._replacement_value_for_logical_type(
                        target_kind, target_series, new_text
                    )
                    if not compatible:
                        result[target_column] = target_series.astype("string")
                        target_series = result[target_column]
                        replacement = new_text
                        logical_types[target_column] = "text"
                        current_types[target_column] = "text"
                result.loc[mask.fillna(False), target_column] = replacement
            return result

        result = self._transform_table_chunks(
            step, transform, label="replace_values", logical_types=logical_types,
            display_formats=display_formats, output_columns=output_columns
        )
        total_replaced = sum(replacement_counts)
        self._log(f"Werte ersetzt: {total_replaced}")
        if target_sources:
            self._log(f"Neue Spalten erstellt: {', '.join(target_sources)}")
        return result
