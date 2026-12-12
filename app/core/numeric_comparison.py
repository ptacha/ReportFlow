"""Compare numeric filter/replacement values without float promotion."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from numbers import Integral, Real
import re
from typing import Any

import pandas as pd
import numpy as np

from .types import is_missing_scalar


_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")


def exact_numeric(value: Any, *, decimal_comma: bool = False) -> Decimal | None:
    """Keep native integer digits and the canonical value of a stored float.

    Numeric source strings intentionally follow pandas' decimal-point syntax.
    Configured values may additionally use the German decimal comma, as the
    editor historically converted those to numbers before invoking a task.
    """
    if is_missing_scalar(value):
        return None
    if isinstance(value, np.bool_):
        return Decimal(int(value))
    if isinstance(value, Integral):
        return Decimal(int(value))
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, Real):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
        if decimal_comma:
            text = text.replace(",", ".")
    else:
        return None
    if not _NUMBER.fullmatch(text):
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _threshold(value: Any, label: str) -> Decimal:
    result = exact_numeric(value, decimal_comma=True)
    if result is None:
        raise ValueError(f"Filterung: {label} muss eine endliche Zahl sein")
    return result


def numeric_filter_bounds(operator: str, value: Any, value2: Any = None) -> tuple[Decimal, Decimal | None]:
    first = _threshold(value, "Vergleichswert")
    second = _threshold(value2, "Zweiter Vergleichswert") if operator == "between" else None
    if second is not None and first > second:
        raise ValueError("Filterung: Die untere Zahlengrenze liegt nach der oberen Zahlengrenze")
    return first, second


def numeric_filter_mask(series: pd.Series, operator: str, value: Any, value2: Any = None) -> pd.Series:
    first, second = numeric_filter_bounds(operator, value, value2)

    def matches(raw: Any) -> bool:
        number = exact_numeric(raw)
        if number is None:
            return False
        if operator == "greater":
            return number > first
        if operator == "greater_equal":
            return number >= first
        if operator == "less":
            return number < first
        if operator == "less_equal":
            return number <= first
        return first <= number <= second

    # ExtensionArray.map can promote a nullable Int64 array to float before
    # calling the function. Iterate its native scalars to retain every digit.
    return pd.Series([matches(raw) for raw in series.array], index=series.index, dtype=bool)


def numeric_equality_mask(series: pd.Series, value: Any) -> pd.Series:
    expected = exact_numeric(value, decimal_comma=True)
    if expected is None:
        return pd.Series(False, index=series.index, dtype=bool)
    return pd.Series([(number := exact_numeric(raw)) is not None and number == expected
                      for raw in series.array], index=series.index, dtype=bool)
