from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from numbers import Integral
from typing import Any

import pandas as pd
import numpy as np

from .date_formatting import format_datetime_value
from .provenance import drop_internal_provenance

MAX_PREVIEW_ROWS = 100
MAX_PREVIEW_CELL_CHARS = 1200


def _bounded_text(value: str, *, max_chars: int = MAX_PREVIEW_CELL_CHARS) -> str:
    text = value.replace("\x00", "")
    text = text.replace("\r\n", " ↵ ").replace("\r", " ↵ ").replace("\n", " ↵ ")
    limit = max(80, int(max_chars))
    if len(text) > limit:
        return f"{text[:limit]} … [gekürzt; {len(text)} Zeichen]"
    return text


def preview_safe_value(value: Any, *, max_chars: int = MAX_PREVIEW_CELL_CHARS) -> Any:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<Binärdaten: {len(value)} Byte>"
    if isinstance(value, str):
        return _bounded_text(value, max_chars=max_chars)
    # Missing numeric and datetime scalars also satisfy the native scalar
    # checks below. Normalize them before returning printable values so the
    # preview agrees with the empty cells written by the exporters.
    try:
        if value is pd.NA or pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, Integral) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, (bool, float, Decimal, date, datetime, pd.Timestamp)):
        return value
    return _bounded_text(str(value), max_chars=max_chars)


def preview_cell_text(value: Any, *, max_chars: int = MAX_PREVIEW_CELL_CHARS) -> str:
    safe = preview_safe_value(value, max_chars=max_chars)
    return "" if safe is None else str(safe)


def _is_missing_preview_value(value: Any) -> bool:
    if value is None or value is pd.NA:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def apply_preview_display_formats(
    frame: pd.DataFrame,
    display_formats: dict[str, str] | None,
) -> pd.DataFrame:
    """Return a copy with persisted date/time display formats applied for UI previews.

    Logical date and datetime values remain typed in the pipeline. Formatting happens only
    when a frame is prepared for presentation, so sorting, filtering and Excel export keep
    using the original values.
    """
    result = frame.copy()
    for column, display_format in (display_formats or {}).items():
        fmt = str(display_format or "")
        if column not in result.columns or not fmt.strip():
            continue

        def render(value: Any, *, _fmt: str = fmt) -> str:
            if _is_missing_preview_value(value):
                return ""
            if hasattr(value, "strftime"):
                try:
                    return format_datetime_value(value, _fmt)
                except (AttributeError, OSError, OverflowError, TypeError, ValueError):
                    return str(value)
            return str(value)

        result[column] = result[column].map(render)
    return result


def prepare_preview_frame(
    frame: pd.DataFrame,
    limit: int = 100,
    *,
    display_formats: dict[str, str] | None = None,
) -> pd.DataFrame:
    row_limit = min(MAX_PREVIEW_ROWS, max(1, int(limit)))
    preview = drop_internal_provenance(frame.head(row_limit).copy())
    preview = apply_preview_display_formats(preview, display_formats)
    for column in preview.columns:
        # Series.map() infers float64 from integers mixed with missing values,
        # silently turning Barcode-Nr. / Seite 1 into 1.0. A preview is only
        # for presentation: keep Python scalar values and blanks unchanged.
        preview[column] = pd.Series(
            [preview_safe_value(value) for value in preview[column]],
            index=preview.index,
            dtype=object,
        )
    return preview
