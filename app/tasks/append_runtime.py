from __future__ import annotations

from typing import Any

from ..core.execution import StepOutcome
from ..core.types import merge_logical_types
from ..disk_table import DiskTableRef, quote_identifier
from ..provenance import provenance_columns, visible_columns
from ..system_columns import QUELLTABELLE, service_column_aliases
from ..texts_de import MSG_APPEND_SOURCES_REQUIRED, MSG_APPEND_STRICT_SCHEMA


class AppendTaskRuntimeMixin:
    def _validate_append_float_promotion(self, column: str, sources: list[tuple[str, DiskTableRef]]) -> None:
        # Float promotion is compatible only when every native integer remains
        # exact. SQLite preserves these integers, but a nullable float reader
        # would otherwise round them before the next task sees the result.
        with self._store().connect() as connection:
            for _reference, source in sources:
                expression = self._quoted_ref_column(source, column)
                cursor = connection.execute(
                    f'SELECT {expression} FROM {quote_identifier(source.table_name)} '
                    f"WHERE TYPEOF({expression}) = 'integer' "
                    f'AND ({expression} > 9007199254740992 OR {expression} < -9007199254740992)'
                )
                while rows := cursor.fetchmany(self.chunk_size):
                    self._check_cancelled()
                    for (value,) in rows:
                        if int(float(value)) != value:
                            raise ValueError(
                                f"Spalte '{column}': Ganzzahl und Dezimalzahl können nicht verlustfrei "
                                "zusammengeführt werden (begrenzte Float-Genauigkeit). Spalten vor dem "
                                "Zusammenführen ausdrücklich in Text umwandeln, um alle Ziffern zu erhalten"
                            )

    def _append_tables(self, step: dict[str, Any]) -> StepOutcome:
        inputs = step.get("inputs", {}) or {}
        source_items = [(str(name), str(reference)) for name, reference in inputs.items() if str(reference).strip()]
        distinct_references = list(dict.fromkeys(reference for _name, reference in source_items))
        if len(source_items) < 2 or len(distinct_references) != len(source_items):
            raise ValueError(MSG_APPEND_SOURCES_REQUIRED)

        source_pairs: list[tuple[str, DiskTableRef]] = [
            (reference, self._table_ref(step, input_name))
            for input_name, reference in source_items
        ]
        selected_source_count = len(source_pairs)
        settings = step.get("settings", {}) or {}
        mode = str(settings.get("column_structure_mode", "flexible") or "flexible").strip().lower()
        if mode not in {"flexible", "strict"}:
            raise ValueError("Unbekannter Modus für Tabellenzusammenführung")
        empty_action = str(settings.get("empty_table_action", "skip") or "skip").lower()
        if empty_action not in {"skip", "error"}:
            raise ValueError("Ungültige Einstellung für leere Tabellen")
        empty_source_count = sum(1 for _name, ref in source_pairs if ref.row_count == 0)
        if empty_action == "error" and empty_source_count:
            raise ValueError("Mindestens eine ausgewählte Tabelle ist leer")
        populated_sources = [(name, ref) for name, ref in source_pairs if ref.row_count > 0]
        # An empty source contributes its structure even when it contributes no
        # rows. This keeps runtime columns consistent with the scenario schema.
        # When all sources are empty, retain their declared types as well.

        first_columns = visible_columns(source_pairs[0][1].columns)
        if mode == "strict":
            mismatches: list[str] = []
            for index, (_name, source) in enumerate(source_pairs[1:], start=2):
                current = visible_columns(source.columns)
                if current != first_columns:
                    mismatches.append(f"Datenquelle {index}: {', '.join(current) or '(keine Spalten)'}")
            if mismatches:
                expected = ", ".join(first_columns) or "(keine Spalten)"
                raise ValueError(f"{MSG_APPEND_STRICT_SCHEMA}. Erwartet: {expected}. Abweichend: {'; '.join(mismatches)}")
            visible_result_columns = list(first_columns)
        else:
            visible_result_columns: list[str] = []
            for _name, source in source_pairs:
                for column in visible_columns(source.columns):
                    text = str(column)
                    if text not in visible_result_columns:
                        visible_result_columns.append(text)

        # Interne Herkunftskoordinaten werden unabhängig von der fachlichen
        # Strukturauswahl mitgeführt. Im strengen Modus beeinflussen sie den
        # Strukturvergleich nicht, weil Tabellen mit und ohne Herkunftsdaten
        # fachlich dieselbe Spaltenstruktur besitzen können.
        hidden_result_columns: list[str] = []
        for _name, source in source_pairs:
            for column in provenance_columns(source.columns):
                if column not in hidden_result_columns:
                    hidden_result_columns.append(column)
        result_columns = [*visible_result_columns, *hidden_result_columns]

        if not visible_result_columns:
            raise ValueError("Die ausgewählten Tabellen enthalten keine Spalten")
        add_source = bool(settings.get("add_source_table_column", False))
        source_column = service_column_aliases(result_columns, [QUELLTABELLE])[QUELLTABELLE]

        selects: list[str] = []
        for reference, source in source_pairs:
            available = {str(column) for column in source.columns}
            expressions = [
                (
                    f"+({self._quoted_ref_column(source, column)}) AS {quote_identifier(column)}"
                    if column in available
                    else f"NULL AS {quote_identifier(column)}"
                )
                for column in result_columns
            ]
            if add_source:
                source_sql = self._source_display_sql(source, reference)
                expressions.append(f"{source_sql} AS {quote_identifier(source_column)}")
            selects.append(f"SELECT {', '.join(expressions)} FROM {quote_identifier(source.table_name)}")

        append_logical_types: dict[str, str] = {}
        for column in result_columns:
            column_sources = [item for item in populated_sources if column in item[1].columns]
            if not column_sources:
                column_sources = [item for item in source_pairs if column in item[1].columns]
            kind = merge_logical_types(
                source.logical_types.get(column)
                for _reference, source in column_sources
            )
            if kind:
                if kind == "float":
                    self._validate_append_float_promotion(column, column_sources)
                append_logical_types[column] = kind
        if add_source:
            append_logical_types[source_column] = "text"
        append_columns = [*result_columns, *([source_column] if add_source else [])]
        append_display_formats: dict[str, str] = {}
        for column in result_columns:
            column_sources = [item for item in populated_sources if column in item[1].columns]
            if not column_sources:
                column_sources = [item for item in source_pairs if column in item[1].columns]
            formats = {
                source.display_formats.get(column, "")
                for _reference, source in column_sources
                if source.display_formats.get(column, "")
            }
            if len(formats) == 1:
                append_display_formats[column] = next(iter(formats))
        result = self._store().create_as_select(
            "append_tables", " UNION ALL ".join(selects), logical_types=append_logical_types,
            logical_columns=append_columns, display_formats=append_display_formats,
        )
        mode_label = "Streng" if mode == "strict" else "Flexibel"
        skipped_text = (
            f", {empty_source_count} leere Tabelle übersprungen"
            if empty_source_count == 1 and empty_action == "skip"
            else f", {empty_source_count} leere Tabellen übersprungen"
            if empty_source_count > 1 and empty_action == "skip"
            else ""
        )
        return StepOutcome(
            result,
            message=(
                f"{len(populated_sources)} von {selected_source_count} Tabellen untereinander zusammengeführt "
                f"({mode_label}){skipped_text}, {result.row_count} Zeilen"
            ),
        )
