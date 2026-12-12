"""Typed scalar distinctness for explicit consolidation value policies."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .core.types import normalize_logical_type


def _non_empty(value: Any) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def resolve_output_types(
    columns: Iterable[str], actual_type_row: Iterable[Any] | None,
    fallback_types: Mapping[str, Iterable[Any]],
) -> dict[str, str]:
    """Keep actual winner types and reject columns requiring implicit coercion."""
    type_names = {
        "integer": "Ganzzahl", "real": "Dezimalzahl", "text": "Text",
        "boolean": "Wahrheitswert", "date": "Datum", "datetime": "Datum und Uhrzeit",
        "blob": "Binärdaten",
    }
    summaries = list(actual_type_row or [])
    result: dict[str, str] = {}
    mixed_columns: list[str] = []
    for index, column in enumerate(columns):
        summary = summaries[index] if index < len(summaries) else None
        actual_types = set(str(summary).split(",")) if summary else set()
        if len(actual_types) > 1:
            labels = ", ".join(type_names.get(kind, kind) for kind in sorted(actual_types))
            mixed_columns.append(f"'{column}' ({labels})")
            continue
        if actual_types:
            actual_kind = next(iter(actual_types))
            kind = "float" if actual_kind == "real" else normalize_logical_type(actual_kind)
        else:
            # All-null/no-result columns retain their declared semantic type
            # when all known source declarations agree.
            source_kinds = {normalize_logical_type(value) for value in fallback_types.get(column, ())}
            source_kinds.discard("")
            kind = next(iter(source_kinds)) if len(source_kinds) == 1 else ""
        if kind:
            result[column] = kind
    if mixed_columns:
        raise ValueError(
            "Konsolidierung: Unterschiedliche Datentypen in Ergebnisspalte(n): "
            + "; ".join(mixed_columns)
            + ". 'Alle Spalten mit Quellnamen ausgeben' aktivieren und gegebenenfalls "
            "die Zusammenführung der Schlüsselspalten deaktivieren oder die Spaltentypen "
            "vorher ausdrücklich konvertieren. Es wurden keine Datentypen automatisch geändert"
        )
    return result


class DistinctNonEmptyTypedCount:
    def __init__(self) -> None:
        self.values: set[tuple[str, Any]] = set()

    def step(self, value: Any, value_type: Any) -> None:
        # Conflict checks only need to distinguish zero/one/multiple values.
        if len(self.values) < 2 and _non_empty(value):
            self.values.add((str(value_type), value))

    def finalize(self) -> int:
        return len(self.values)


class JoinUniqueTypedOrdered:
    def __init__(self) -> None:
        self.values: dict[tuple[str, Any], tuple[tuple[int, int], str]] = {}
        self.separator = "\n"

    def step(self, value: Any, value_type: Any, source_order: Any,
             row_order: Any, separator: Any) -> None:
        if not _non_empty(value):
            return
        if separator is not None:
            self.separator = str(separator)
        key = (str(value_type), value)
        order = (int(source_order or 0), int(row_order or 0))
        previous = self.values.get(key)
        if previous is None or order < previous[0]:
            # Joining is an explicitly selected text operation. Distinctness
            # is checked before rendering, so integer 1 and text '1' both stay.
            self.values[key] = (order, str(value))

    def finalize(self) -> Any:
        if not self.values:
            return None
        return self.separator.join(text for _order, text in sorted(self.values.values()))
