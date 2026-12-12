from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .provenance import INTERNAL_PROVENANCE_PREFIX

_INVISIBLE_TRANSLATION = str.maketrans({
    "\ufeff": "",
    "\u200b": "",
    "\u200c": "",
    "\u200d": "",
    "\u2060": "",
    "\x00": "",
})
_UNNAMED_PATTERN = re.compile(r"^Unnamed:\s*(\d+)(?:_level_\d+)?$", re.IGNORECASE)
_PANDAS_DUPLICATE_PATTERN = re.compile(r"^(.*)\.(\d+)$")


def clean_column_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).translate(_INVISIBLE_TRANSLATION)
    text = " ".join(text.replace("\r", " ").replace("\n", " ").split()).strip()
    for marker in ("ï»¿", "ÿþ", "þÿ"):
        if text.startswith(marker):
            text = text[len(marker):].lstrip()
            break
    return text


def normalize_column_names(values: Iterable[Any], *, existing: Iterable[Any] | None = None) -> list[str]:
    """Normalize headers, optionally continuing the numbering after known columns.

    Streaming Excel rows can be wider than their header row, so newly found
    columns must be named after the last existing position without collisions.
    """
    previous = [clean_column_text(name) for name in existing] if existing is not None else []
    result: list[str] = []
    used: set[str] = set(previous)

    for index, value in enumerate(values, start=len(previous) + 1):
        text = clean_column_text(value)
        unnamed = _UNNAMED_PATTERN.match(text)
        if not text or unnamed:
            text = f"Spalte_{index}"
        else:
            pandas_duplicate = _PANDAS_DUPLICATE_PATTERN.match(text)
            if pandas_duplicate and pandas_duplicate.group(1) in used:
                text = f"{pandas_duplicate.group(1)}_{int(pandas_duplicate.group(2)) + 1}"

        candidate = text
        duplicate_index = 2
        while candidate in used:
            candidate = f"{text}_{duplicate_index}"
            duplicate_index += 1

        used.add(candidate)
        result.append(candidate)

    return result


def protect_source_column_names(values: Iterable[Any], *, source_columns: Iterable[Any] = ()) -> list[str]:
    """Keep external headers outside the private provenance namespace.

    Reserve literal public headers first, so an existing ``Quelle_...`` field
    cannot be overwritten by the alias of a private-looking source field.
    Internal transformations must continue to use ``normalize_column_names``.
    """
    names = [str(value) for value in values]
    context = list(dict.fromkeys([*(str(value) for value in source_columns), *names]))
    private_prefix = INTERNAL_PROVENANCE_PREFIX.casefold()
    used = {name.casefold() for name in context if not name.casefold().startswith(private_prefix)}
    mapping: dict[str, str] = {}
    # Discovery samples and full imports may enumerate headers in a different
    # order; allocate aliases deterministically while keeping output order.
    for name in sorted(context, key=lambda value: (value.casefold(), value)):
        candidate = name
        if name.casefold().startswith(private_prefix):
            stem = "Quelle_" + name
            candidate = stem
            number = 2
            while candidate.casefold() in used:
                candidate = f"{stem}_{number}"
                number += 1
        used.add(candidate.casefold())
        mapping[name] = candidate
    return [mapping[name] for name in names]


def normalize_source_column_names(values: Iterable[Any], *, source_columns: Iterable[Any] = ()) -> list[str]:
    """Normalize a complete external header before adding internal fields."""
    return protect_source_column_names(normalize_column_names(values), source_columns=source_columns)


def source_column_references(values: Iterable[Any], known_columns: Iterable[Any] = ()) -> list[str]:
    """Resolve legacy raw source selections against the complete source header."""
    known = [str(value) for value in known_columns]
    mapping = dict(zip(known, protect_source_column_names(known)))
    return [mapping.get(str(value), protect_source_column_names([value])[0]) for value in values]


def merge_column_order(available: Iterable[Any], preferred: Iterable[Any] | None = None) -> list[str]:
    normalized_available = normalize_column_names(available)
    available_set = set(normalized_available)
    result: list[str] = []
    used: set[str] = set()

    for value in preferred or []:
        column = clean_column_text(value)
        if column and column in available_set and column not in used:
            result.append(column)
            used.add(column)

    for column in normalized_available:
        if column not in used:
            result.append(column)
            used.add(column)

    return result


def unique_join_right_names(
    left_columns: Iterable[Any],
    right_columns: Iterable[Any],
    suffix: str = "_right",
) -> dict[str, str]:
    safe_suffix = str(suffix or "_right")
    used = {str(value) for value in left_columns}
    mapping: dict[str, str] = {}

    for value in right_columns:
        original = str(value)
        candidate = original
        if candidate in used:
            base = f"{original}{safe_suffix}"
            candidate = base
            counter = 2
            while candidate in used:
                candidate = f"{base}_{counter}"
                counter += 1
        mapping[original] = candidate
        used.add(candidate)

    return mapping


def merged_join_columns(
    left_columns: Iterable[Any],
    right_columns: Iterable[Any],
    suffix: str = "_right",
) -> list[str]:
    left = [str(value) for value in left_columns]
    mapping = unique_join_right_names(left, right_columns, suffix)
    return left + list(mapping.values())


def row_is_blank(values: Iterable[Any]) -> bool:
    invisible_markers = ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\x00")
    for value in values:
        if value is None:
            continue
        if not isinstance(value, str):
            return False
        if not value:
            continue
        if not value.isspace() and not any(marker in value for marker in invisible_markers):
            return False
        if clean_column_text(value):
            return False
    return True
