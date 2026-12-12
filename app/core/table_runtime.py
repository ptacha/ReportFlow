from __future__ import annotations

from typing import Any, Iterable

import pandas as pd

from ..disk_table import DiskTableRef, quote_identifier
from ..preview_data import MAX_PREVIEW_ROWS, prepare_preview_frame
from ..provenance import PROVENANCE_SOURCE_SHEET
from ..system_columns import QUELLBLATT, find_column
from ..texts_de import input_role_label


class TableRuntimeMixin:
    def _persist_tabular_value(self, value: Any, label: Any) -> Any:
        if isinstance(value, DiskTableRef):
            return value
        if isinstance(value, pd.DataFrame):
            return self._store().from_frame(value, self._safe_file_name(str(label or "table")))
        return value

    def _table_ref(self, step: dict[str, Any], name: str = "source") -> DiskTableRef:
        value = self._input(step, name)
        if isinstance(value, pd.DataFrame):
            value = self._persist_tabular_value(value, f"input_{name}")
        if not isinstance(value, DiskTableRef):
            raise TypeError(f"{input_role_label(name)} ist keine gültige Tabelle. Vorherige Aufgabe und Eingabeauswahl prüfen")
        return value

    def _source_display_label(self, reference: str) -> tuple[str, str]:
        """Resolve a source output to its user-visible producer name and type."""
        for producer in self.scenario.get("steps", []) or []:
            if str(producer.get("output", "")).strip() == reference:
                name = str(producer.get("name", "")).strip()
                return name or reference, str(producer.get("type", ""))
        # Some callers pass temporary tables not registered in scenario steps.
        return reference, ""

    def _source_display_sql(self, source: DiskTableRef, reference: str, alias: str = "") -> str:
        """SQL value for the source-proof column (Excel sheet name where known).

        Excel imports attach the real sheet name to *each row*. Never expose the
        internal output IDs (often containing `_copy`) as source labels. The
        hidden provenance works even when the user disabled the visible
        'Quellblatt' column during import, and survives row transformations.
        """
        name, producer_type = self._source_display_label(reference)
        escaped = name.replace("'", "''")
        fallback = f"'{escaped}'"
        available = set(source.columns)
        sheet_column = (
            PROVENANCE_SOURCE_SHEET if PROVENANCE_SOURCE_SHEET in available
            else find_column(available, QUELLBLATT) if producer_type == "excel_load"
            else None
        )
        if sheet_column is None:
            return fallback
        sheet_sql = self._quoted_ref_column(source, sheet_column, alias)
        # Preserve the precise worksheet name; only empty values use fallback.
        return f"COALESCE(NULLIF({sheet_sql}, ''), {fallback})"

    def _table_head(self, value: Any, limit: int = 100) -> pd.DataFrame:
        bounded_limit = min(MAX_PREVIEW_ROWS, max(1, int(limit)))
        if isinstance(value, DiskTableRef):
            frame = self._store().head(value, bounded_limit)
        elif isinstance(value, pd.DataFrame):
            frame = value.head(bounded_limit).copy()
        else:
            raise TypeError("Eingabe ist keine gültige Tabelle. Vorherige Aufgabe prüfen")
        display_formats = value.display_formats if isinstance(value, DiskTableRef) else None
        return prepare_preview_frame(frame, bounded_limit, display_formats=display_formats)

    def _table_columns(self, value: Any) -> list[str]:
        if isinstance(value, DiskTableRef):
            return list(value.columns)
        if isinstance(value, pd.DataFrame):
            return [str(column) for column in value.columns]
        return []

    def _require_ref_columns(self, ref: DiskTableRef, columns: Iterable[str], context: str) -> None:
        required = [str(column) for column in columns if str(column)]
        missing = [column for column in required if column not in ref.columns]
        if missing:
            available = ", ".join(ref.columns)
            raise KeyError(f"{context}: Fehlende Spalten: {', '.join(missing)}. Verfügbar: {available}")

    def _physical_column(self, ref: DiskTableRef, logical_name: str) -> str:
        return ref.physical_column(str(logical_name))

    def _quoted_ref_column(self, ref: DiskTableRef, logical_name: str, alias: str = "") -> str:
        prefix = f"{alias}." if alias else ""
        return prefix + quote_identifier(self._physical_column(ref, logical_name))

    def _iter_table_rows(self, ref: DiskTableRef, columns: list[str]) -> Iterable[tuple[Any, ...]]:
        for chunk in self._store().iter_chunks(ref, columns=columns):
            for row in chunk.itertuples(index=False, name=None):
                self._check_cancelled()
                yield row

    @staticmethod
    def _require_columns(frame: pd.DataFrame, columns: Iterable[str], context: str) -> None:
        required = [column for column in columns if column]
        missing = [column for column in required if column not in frame.columns]
        if missing:
            available = ", ".join(str(column) for column in frame.columns)
            raise KeyError(f"{context}: Fehlende Spalten: {', '.join(missing)}. Verfügbar: {available}")

    @staticmethod
    def _row_count(value: Any) -> int | None:
        if isinstance(value, DiskTableRef):
            return value.row_count
        if isinstance(value, pd.DataFrame):
            return len(value)
        if isinstance(value, (list, tuple, set, dict)):
            return len(value)
        return None

