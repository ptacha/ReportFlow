from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pandas as pd

_GERMAN_FORMATS = (
    "%d.%m.%Y %H:%M:%S.%f",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y",
)
_ISO_FORMATS = (
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
)


def _parse_scalar(value: Any, source_format: str | None = None):
    if value is None or value is pd.NaT:
        return pd.NaT
    try:
        if pd.isna(value):
            return pd.NaT
    except (TypeError, ValueError):
        pass
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return pd.Timestamp(value)
    text = str(value).strip()
    if not text:
        return pd.NaT

    formats = []
    if source_format:
        formats.append(source_format)
    formats.extend(_GERMAN_FORMATS)
    formats.extend(_ISO_FORMATS)
    seen = set()
    for fmt in formats:
        if not fmt or fmt in seen:
            continue
        seen.add(fmt)
        try:
            return pd.Timestamp(datetime.strptime(text, fmt))
        except (TypeError, ValueError, OverflowError):
            pass

    # The fallback is intentionally day-first. Explicit formats above handle
    # all ambiguous ReportFlow defaults deterministically.
    try:
        return pd.to_datetime(text, errors="coerce", dayfirst=True)
    except (TypeError, ValueError, OverflowError):
        return pd.NaT


def parse_datetime_flexible(value: Any, source_format: str | None = None):
    """Parse a scalar, Series or Index with German/ISO deterministic priority."""
    if isinstance(value, pd.Series):
        return value.map(lambda item: _parse_scalar(item, source_format=source_format))
    if isinstance(value, pd.Index):
        return pd.DatetimeIndex([_parse_scalar(item, source_format=source_format) for item in value])
    if isinstance(value, (list, tuple)):
        return pd.Series([_parse_scalar(item, source_format=source_format) for item in value])
    return _parse_scalar(value, source_format=source_format)
