from __future__ import annotations

from typing import Any


def format_duration_hms(value: Any, *, empty: str = "") -> str:
    if value in ("", None):
        return empty
    try:
        total_seconds = max(0, int(float(value)))
    except (TypeError, ValueError):
        return str(value or empty)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
