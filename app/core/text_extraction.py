"""Validated, literal substring operations shared by runtime and task editor."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from numbers import Integral
import re
from typing import Any

TASK_LABEL = "Extraktion von Teiltexten"
FUNCTIONS = frozenset({"left", "right", "position", "delimiter"})
ERROR_MODES = frozenset({"empty", "fixed", "abort"})
_INTEGER = re.compile(r"[+-]?[0-9]+\Z")
_PRIVATE_PREFIX = "__reportflow_herkunft_"


class TextExtractionValueError(ValueError):
    """A particular nonempty row cannot supply the requested delimiter part."""


def _integer(value: Any, label: str, minimum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{label} muss eine ganze Zahl ab {minimum} sein")
    if isinstance(value, Integral):
        number = int(value)
    elif isinstance(value, str) and _INTEGER.fullmatch(value.strip()):
        try:
            number = int(value.strip())
        except ValueError as exc:
            raise ValueError(f"{label} muss eine ganze Zahl ab {minimum} sein") from exc
    else:
        raise ValueError(f"{label} muss eine ganze Zahl ab {minimum} sein")
    if number < minimum:
        raise ValueError(f"{label} muss eine ganze Zahl ab {minimum} sein")
    return number


def normalize_extraction_rules(
    raw_rules: Any, source_columns: Iterable[Any] | None = None,
    *, error_mode: str = "empty", fixed_value: str = "",
) -> list[dict[str, Any]]:
    """Validate all rules before reading rows and discard inactive parameters.

    Source references are exact; output-name uniqueness is case-insensitive.
    Text literals are never stripped, parsed as numbers or otherwise normalized.
    Only parameters of the selected function/error policy participate in validity.
    The task-global error policy is injected into internal normalized rules;
    policy fields in raw rule objects are ignored and cannot override the task.
    """
    if not isinstance(error_mode, str) or error_mode not in ERROR_MODES:
        raise ValueError(f"{TASK_LABEL}: Ungültige Fehlerbehandlung für die Aufgabe")
    if error_mode == "fixed" and not isinstance(fixed_value, str):
        raise ValueError(f"{TASK_LABEL}: Der feste Ersatzwert für die Aufgabe muss Text sein")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError(f"{TASK_LABEL}: Mindestens eine Extraktion konfigurieren")
    available = None if source_columns is None else [str(column) for column in source_columns]
    existing = {column.casefold() for column in (available or [])}
    created: set[str] = set()
    result = []
    for index, raw in enumerate(raw_rules, 1):
        name = raw.get("name", "") if isinstance(raw, Mapping) else ""
        label = f'{TASK_LABEL}: Regel {index}' + (f' (\"{name.strip()}\")' if isinstance(name, str) and name.strip() else "")
        try:
            if not isinstance(raw, Mapping):
                raise ValueError("Die Extraktion muss ein Objekt sein")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Name der neuen Spalte fehlt")
            name = name.strip()
            if name.casefold().startswith(_PRIVATE_PREFIX):
                raise ValueError("Der Name der neuen Spalte ist für interne Herkunftsdaten reserviert")
            if "\x00" in name:
                raise ValueError("Der Name der neuen Spalte enthält ein unzulässiges Nullzeichen")
            if name.casefold() in existing:
                raise ValueError(f'Neue Spalte \"{name}\" ist bereits in der Eingabetabelle vorhanden')
            if name.casefold() in created:
                raise ValueError(f'Neue Spalte \"{name}\" ist mehrfach definiert')
            column = raw.get("column", "")
            if not isinstance(column, str) or not column:
                raise ValueError("Quellspalte auswählen")
            if available is not None and column not in available:
                raise ValueError(f'Quellspalte \"{column}\" ist nicht in der Eingabetabelle vorhanden')
            function = raw.get("function", "left")
            if not isinstance(function, str) or function not in FUNCTIONS:
                raise ValueError("Ungültige Extraktionsfunktion")
            rule: dict[str, Any] = {"name": name, "column": column, "function": function, "error_mode": error_mode}
            if function in {"left", "right", "position"}:
                rule["count"] = _integer(raw.get("count", 1), "Zeichenanzahl", 0)
            if function == "position":
                rule["start"] = _integer(raw.get("start", 1), "Startposition", 1)
            if function == "delimiter":
                delimiter = raw.get("delimiter", "")
                if not isinstance(delimiter, str) or not delimiter:
                    raise ValueError("Das Trennzeichen darf nicht leer sein")
                rule["delimiter"] = delimiter
                rule["part_number"] = _integer(raw.get("part_number", 1), "Teilnummer", 1)
            if error_mode == "fixed":
                rule["fixed_value"] = fixed_value
            created.add(name.casefold())
            result.append(rule)
        except ValueError as exc:
            raise ValueError(f"{label}: {exc}") from exc
    return result


def _row_failure(rule: Mapping[str, Any], message: str,
                 on_failure: Callable[[str], None] | None = None) -> str | None:
    mode = rule.get("error_mode", "empty")
    if mode in {"empty", "fixed"} and on_failure is not None:
        on_failure(message)
    if mode == "empty":
        return None
    if mode == "fixed":
        return rule.get("fixed_value", "")
    if mode == "abort":
        raise TextExtractionValueError(message)
    raise ValueError(f"{TASK_LABEL}: Ungültige Fehlerbehandlung")


def extract_text_part(text: str | None, rule: Mapping[str, Any], *,
                      on_failure: Callable[[str], None] | None = None) -> str | None:
    """Apply a normalized rule to full text, using Unicode code-point positions.

    Call ``normalize_extraction_rules`` before processing a collection of rows.
    NULL and the empty string are ordinary inputs, independently of row-failure
    policy. Delimiters are literal and split preserves empty segments.
    """
    if text is None or text == "":
        return text
    if not isinstance(text, str):
        raise TypeError(f"{TASK_LABEL}: Der zu extrahierende Wert muss Text oder NULL sein")
    function = rule.get("function", "left")
    if function == "left":
        return text[:rule.get("count", 1)]
    if function == "right":
        count = rule.get("count", 1)
        return text[-count:] if count else ""
    if function == "position":
        # A huge configured offset is a normal empty result, not an overflow.
        start = rule.get("start", 1) - 1
        return text[start:start + rule.get("count", 1)]
    if function == "delimiter":
        delimiter = rule.get("delimiter", "")
        if not isinstance(delimiter, str) or not delimiter:
            raise ValueError(f"{TASK_LABEL}: Das Trennzeichen darf nicht leer sein")
        if delimiter not in text:
            return _row_failure(rule, f"Trennzeichen {delimiter!r} wurde nicht gefunden", on_failure)
        part = rule.get("part_number", 1)
        # Locate only the requested literal segment, without allocating a list
        # of every part of a large source cell. Leading/trailing empties count.
        start = 0
        for _index in range(part - 1):
            boundary = text.find(delimiter, start)
            if boundary < 0:
                return _row_failure(rule, f"Teilnummer {part} liegt außerhalb der vorhandenen Textteile", on_failure)
            start = boundary + len(delimiter)
        boundary = text.find(delimiter, start)
        return text[start:] if boundary < 0 else text[start:boundary]
    raise ValueError(f"{TASK_LABEL}: Ungültige Extraktionsfunktion")
