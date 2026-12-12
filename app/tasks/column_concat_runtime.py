"""Ordered concatenation of table column values, without changing input rows."""
from __future__ import annotations

from typing import Any
import pandas as pd
from ..disk_table import DiskTableRef

SEPARATORS = {
    "backslash": "\\", "slash": "/", "underscore": "_", "hyphen": "-",
    "space": " ", "none": "",
}


def selected_separator(settings: dict[str, Any]) -> str:
    mode = str(settings.get("separator_mode", "backslash"))
    if mode == "custom":
        return str(settings.get("custom_separator", ""))
    if mode not in SEPARATORS:
        raise ValueError("Zusammenführung von Spaltenwerten: Ungültiges Trennzeichen")
    return SEPARATORS[mode]


def concat_columns_options(settings: dict[str, Any]) -> tuple[list[str], str, str, bool, str]:
    columns = [str(value).strip() for value in (settings.get("columns", []) or [])]
    target = str(settings.get("target_column", "") or "").strip()
    if len(columns) < 2 or any(not name for name in columns) or len(set(columns)) != len(columns):
        raise ValueError("Mindestens zwei unterschiedliche Quellspalten in der gewünschten Reihenfolge auswählen")
    if not target or target in columns:
        raise ValueError("Eine eigene, neue Zielspalte angeben")
    empty_mode = str(settings.get("empty_value_mode", "skip"))
    if empty_mode not in {"skip", "keep"}:
        raise ValueError("Ungültige Behandlung leerer Werte")
    return columns, target, selected_separator(settings), bool(settings.get("keep_source_columns", True)), empty_mode


class ColumnConcatTaskRuntimeMixin:
    def _concat_column_values(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {}) or {}
        columns, target, separator, keep, empty_mode = concat_columns_options(settings)
        source = self._table_ref(step)
        self._require_ref_columns(source, columns, "Zusammenführung von Spaltenwerten")
        if target in source.columns:
            raise ValueError(f'Zielspalte "{target}" ist bereits vorhanden')
        keep_columns = list(source.columns) if keep else [name for name in source.columns if name not in columns]
        result_columns = keep_columns + [target]
        types = {column: kind for column, kind in source.logical_types.items() if column in keep_columns}
        types[target] = "text"
        formats = {column: fmt for column, fmt in source.display_formats.items() if column in keep_columns}

        def text_value(value: Any) -> str:
            if value is None or value is pd.NA:
                return ""
            try:
                if bool(pd.isna(value)):
                    return ""
            except (ValueError, TypeError):
                pass
            return str(value)

        def transform(frame: pd.DataFrame, _offset: int) -> pd.DataFrame:
            values = frame[columns].itertuples(index=False, name=None)
            result = frame[keep_columns].copy()
            result[target] = [
                separator.join(
                    [text for text in (text_value(value) for value in row)
                     if empty_mode == "keep" or text.strip()]
                ) for row in values
            ]
            return result

        ref = self._transform_table_chunks(
            step, transform, label="concat_column_values", logical_types=types,
            display_formats=formats, output_columns=result_columns,
        )
        self._log(f"Spaltenwerte zusammengeführt: {', '.join(columns)} -> {target}; {ref.row_count} Zeile(n)")
        return ref
