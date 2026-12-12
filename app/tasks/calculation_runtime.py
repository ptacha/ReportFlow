from __future__ import annotations

from typing import Any

import pandas as pd

from ..disk_table import DiskTableRef
from ..calculation_numeric import checked_operation, checked_result, numeric_operand
from ..provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW


class CalculationTaskRuntimeMixin:
    def _calculated_or_conditional_columns(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {}) or {}
        calculations = [item for item in (settings.get("calculations", []) or []) if isinstance(item, dict)]
        if not calculations:
            raise ValueError("Berechnung von Spaltenwerten: Mindestens eine Berechnung konfigurieren")

        source = self._table_ref(step)

        allowed_operations = {"add", "sub", "mul", "div"}
        prepared: list[tuple[str, list[dict[str, Any]], str]] = []
        new_names: set[str] = set()

        for definition in calculations:
            name = str(definition.get("name", "")).strip()
            if not name:
                raise ValueError("Name der neuen Spalte fehlt. Spaltenname angeben")
            if name in new_names:
                raise ValueError(f"Neue Spalte ist mehrfach definiert: {name}")
            if name in source.columns:
                raise ValueError(f"Spalte ist bereits vorhanden: {name}")
            new_names.add(name)

            rows = [item for item in (definition.get("rows", []) or []) if isinstance(item, dict)]
            if not rows:
                raise ValueError(f"Neue Spalte {name}: Mindestens einen Wert angeben")

            normalized_rows: list[dict[str, Any]] = []
            result_logical_type = "integer"
            for index, row in enumerate(rows):
                kind = str(row.get("kind", "")).strip().lower()
                normalized: dict[str, Any]
                if kind == "constant":
                    try:
                        constant_value = numeric_operand(row.get("value", ""), constant=True)
                    except ValueError as exc:
                        raise ValueError(f"Neue Spalte '{name}': {exc}") from exc
                    normalized = {
                        "kind": "constant",
                        "value": constant_value,
                        "integer_operand": isinstance(constant_value, int),
                    }
                    if not normalized["integer_operand"]:
                        result_logical_type = "float"
                elif kind == "column":
                    column = str(row.get("column", "")).strip()
                    if not column:
                        raise ValueError(f"Neue Spalte {name}: Spalte für einen Wert auswählen")
                    self._require_ref_columns(source, [column], f"Neue Spalte {name}")
                    integer_operand = str(source.logical_types.get(column, "")).strip().lower() == "integer"
                    normalized = {"kind": "column", "column": column, "integer_operand": integer_operand}
                    if not integer_operand:
                        result_logical_type = "float"
                else:
                    raise ValueError(f"Neue Spalte {name}: Gespeicherter Wert ist ungültig")

                operation = str(row.get("operation", "")).strip().lower()
                if index < len(rows) - 1:
                    if operation not in allowed_operations:
                        raise ValueError(f"Neue Spalte {name}: Vor dem nächsten Wert muss ein Operator gewählt werden")
                    normalized["operation"] = operation
                    if operation == "div":
                        result_logical_type = "float"
                else:
                    if operation:
                        raise ValueError(f"Neue Spalte {name}: Die letzte Zeile darf keinen Operator enthalten")
                    normalized["operation"] = ""
                normalized_rows.append(normalized)
            prepared.append((name, normalized_rows, result_logical_type))

        def transform(frame: pd.DataFrame, row_offset: int) -> pd.DataFrame:
            result = frame.copy()
            unparsed = object()
            raw_columns: dict[str, list[Any]] = {}
            parsed_columns: dict[str, list[Any]] = {}

            def operand_at(row: dict[str, Any], position: int) -> int | float | None:
                if row["kind"] == "constant":
                    return row["value"]
                column = str(row["column"])
                if column not in raw_columns:
                    raw_columns[column] = frame[column].tolist()
                    parsed_columns[column] = [unparsed] * len(frame)
                if parsed_columns[column][position] is unparsed:
                    parsed_columns[column][position] = numeric_operand(raw_columns[column][position])
                return parsed_columns[column][position]

            def error_context(name: str, position: int) -> str:
                context = f"Neue Spalte '{name}', Zeile {row_offset + position + 1} der Eingabetabelle"
                coordinates = []
                if PROVENANCE_SOURCE_FILE in frame:
                    source_file = frame[PROVENANCE_SOURCE_FILE].iloc[position]
                    if not pd.isna(source_file) and str(source_file).strip():
                        coordinates.append(f"Quelldatei '{source_file}'")
                if PROVENANCE_SOURCE_ROW in frame:
                    source_row = frame[PROVENANCE_SOURCE_ROW].iloc[position]
                    if not pd.isna(source_row):
                        coordinates.append(f"Quellzeile {source_row}")
                return context + (" (" + ", ".join(coordinates) + ")" if coordinates else "")

            for name, rows, result_logical_type in prepared:
                values = []
                for position in range(len(frame)):
                    try:
                        operands = [operand_at(row, position) for row in rows]
                        current = operands[0]
                        for index in range(1, len(rows)):
                            current = checked_operation(current, operands[index], str(rows[index - 1]["operation"]))
                        values.append(checked_result(current, result_logical_type))
                    except ValueError as exc:
                        raise ValueError(f"{error_context(name, position)}: {exc}") from exc
                result[name] = pd.Series(values, index=result.index,
                                         dtype="Int64" if result_logical_type == "integer" else "Float64")
            return result

        logical_types = dict(source.logical_types)
        logical_types.update({name: result_type for name, _rows, result_type in prepared})
        return self._transform_table_chunks(
            step, transform, label="calculated_columns", logical_types=logical_types,
            output_columns=[*list(source.columns), *[name for name, _rows, _result_type in prepared]],
        )
