from __future__ import annotations

from typing import Mapping


def resolve_physical_column(column_name: str, mapping: Mapping[str, str] | None = None) -> str:
    """Resolve an exact logical column name to its internal SQLite identifier."""
    logical = str(column_name)
    if not mapping:
        return logical
    if logical in mapping:
        return str(mapping[logical])
    # A case-insensitive fallback is allowed only when it is unambiguous.
    matches = [value for key, value in mapping.items() if str(key).casefold() == logical.casefold()]
    if len(matches) == 1:
        return str(matches[0])
    return logical
