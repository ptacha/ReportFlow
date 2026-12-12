"""Preserve external business values as text before tabular type inference."""
from __future__ import annotations

import base64
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from numbers import Integral, Real
from typing import Any, Iterable

import numpy as np
import pandas as pd

from .core.types import is_missing_scalar


def scalar_source_text(value: Any) -> Any:
    """Serialize a reader value without parsing or reformatting source strings.

    Native dates use ISO text independently of Excel display formats. Floating
    point values retain the reader's precision; text cannot recover digits
    already rounded in the source file. Binary MDB fields use marked Base64.
    """
    if isinstance(value, str):
        return value
    if is_missing_scalar(value):
        return pd.NA
    if isinstance(value, np.datetime64):
        value = pd.Timestamp(value)
    elif isinstance(value, np.timedelta64):
        value = pd.Timedelta(value)
    elif isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, Integral):
        return str(int(value))
    if isinstance(value, (Decimal, Real, timedelta)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "base64:" + base64.b64encode(bytes(value)).decode("ascii")
    raise ValueError(f"Nicht unterstützter Werttyp für den Textimport: {type(value).__name__}")


def source_frame_as_text(frame: pd.DataFrame) -> pd.DataFrame:
    """Convert business fields only; call before adding internal provenance."""
    result = frame.copy()
    for position, column in enumerate(frame.columns):
        try:
            values = [scalar_source_text(value) for value in frame.iloc[:, position]]
        except ValueError as exc:
            raise ValueError(f"Textimport, Spalte '{column}': {exc}") from exc
        result.isetitem(position, pd.array(values, dtype="string"))
    return result


def source_rows_as_text_frame(rows: Iterable[Iterable[Any]], columns: Iterable[Any]) -> pd.DataFrame:
    # dtype=object is required here: int + None must never pass through float.
    return source_frame_as_text(pd.DataFrame(rows, columns=list(columns), dtype=object))
