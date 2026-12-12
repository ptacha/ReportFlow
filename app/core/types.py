from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP
from enum import Enum
import math
from numbers import Integral, Number, Real
from typing import Any

import pandas as pd


class LogicalType(str, Enum):
    TEXT = "text"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    DATE = "date"
    DATETIME = "datetime"


VALID_LOGICAL_TYPES = frozenset(item.value for item in LogicalType)

_SQLITE_TYPES = {
    LogicalType.TEXT.value: "TEXT",
    LogicalType.INTEGER.value: "INTEGER",
    LogicalType.FLOAT.value: "REAL",
    LogicalType.BOOLEAN.value: "BOOLEAN",
    LogicalType.DATE.value: "DATE",
    LogicalType.DATETIME.value: "TIMESTAMP",
}


def normalize_logical_type(value: Any) -> str:
    text = str(value.value if isinstance(value, LogicalType) else value or "").strip().lower()
    aliases = {
        "str": "text",
        "string": "text",
        "varchar": "text",
        "int": "integer",
        "int64": "integer",
        "double": "float",
        "real": "float",
        "number": "float",
        "bool": "boolean",
        "timestamp": "datetime",
    }
    text = aliases.get(text, text)
    return text if text in VALID_LOGICAL_TYPES else ""


def sqlite_type_for(value: Any) -> str:
    return _SQLITE_TYPES.get(normalize_logical_type(value), "")


def is_missing_scalar(value: Any) -> bool:
    if value is None or value is pd.NA:
        return True
    try:
        return bool(pd.isna(value))
    except (Exception, ValueError, TypeError):
        return False


def integer_loses_float_precision(value: Any) -> bool:
    if not isinstance(value, Integral) or isinstance(value, bool):
        return False
    try:
        number = float(value)
    except OverflowError:
        return True
    return not math.isfinite(number) or int(number) != int(value)


def infer_series_logical_type(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series.dtype):
        return LogicalType.BOOLEAN.value
    if pd.api.types.is_integer_dtype(series.dtype):
        return LogicalType.INTEGER.value
    if pd.api.types.is_float_dtype(series.dtype):
        return LogicalType.FLOAT.value
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return LogicalType.DATETIME.value
    if pd.api.types.is_string_dtype(series.dtype) and series.dtype != object:
        return LogicalType.TEXT.value
    if series.dtype != object:
        return ""

    kinds: set[str] = set()
    unsafe_integer = False
    for value in series:
        if is_missing_scalar(value):
            continue
        if isinstance(value, bool):
            kind = LogicalType.BOOLEAN.value
        elif isinstance(value, datetime):
            kind = LogicalType.DATETIME.value
        elif isinstance(value, date):
            kind = LogicalType.DATE.value
        elif isinstance(value, str):
            kind = LogicalType.TEXT.value
        elif isinstance(value, Integral):
            kind = LogicalType.INTEGER.value
            unsafe_integer = unsafe_integer or integer_loses_float_precision(value)
        elif isinstance(value, Real):
            kind = LogicalType.FLOAT.value
        else:
            # Unknown values (for example binary cells) keep their existing
            # object storage contract rather than being coerced into text.
            return ""
        kinds.add(kind)
    if kinds == {LogicalType.INTEGER.value, LogicalType.FLOAT.value} and unsafe_integer:
        return LogicalType.TEXT.value
    return merge_logical_types(kinds)


def restore_series_type(series: pd.Series, logical_type: Any) -> pd.Series:
    kind = normalize_logical_type(logical_type)
    if not kind:
        return series
    if kind == LogicalType.BOOLEAN.value:
        mapped = series.map(
            lambda value: pd.NA
            if is_missing_scalar(value)
            else bool(int(value))
            if isinstance(value, (int, float))
            else str(value).strip().casefold() in {"1", "true", "wahr", "yes", "ja"}
        )
        return mapped.astype("boolean")
    if kind == LogicalType.INTEGER.value:
        if pd.api.types.is_integer_dtype(series.dtype) and not pd.api.types.is_unsigned_integer_dtype(series.dtype):
            return series.astype("Int64")
        values: list[Any] = []
        for value in series:
            try:
                parsed = scalar_to_integer(value)
            except (IntegerFractionError, IntegerRangeError):
                raise
            except ValueError:
                parsed = None
            values.append(pd.NA if parsed is None else parsed)
        return pd.Series(values, index=series.index, name=series.name, dtype="Int64")
    if kind == LogicalType.FLOAT.value:
        return pd.to_numeric(series, errors="coerce").astype("Float64")
    if kind == LogicalType.TEXT.value:
        return series.astype("string")
    if kind == LogicalType.DATETIME.value:
        # SQLite serializes native dates as ISO strings. Fractional seconds
        # are optional per cell; inferring one format from the first row would
        # silently turn other valid timestamps into NaT.
        return pd.to_datetime(series, format="ISO8601", errors="coerce")
    if kind == LogicalType.DATE.value:
        parsed = pd.to_datetime(series, format="ISO8601", errors="coerce")
        return parsed.map(lambda value: None if pd.isna(value) else value.date())
    return series


def value_compatible_with_type(value: Any, logical_type: Any) -> bool:
    kind = normalize_logical_type(logical_type)
    if not kind or is_missing_scalar(value):
        return True
    if kind == LogicalType.TEXT.value:
        return True
    if kind == LogicalType.BOOLEAN.value:
        if isinstance(value, bool):
            return True
        return str(value).strip().casefold() in {"1", "0", "true", "false", "wahr", "falsch", "yes", "no", "ja", "nein"}
    if kind == LogicalType.INTEGER.value:
        if isinstance(value, bool):
            return False
        try:
            int(str(value).strip())
            return str(value).strip() not in {"", "+", "-"}
        except (TypeError, ValueError):
            return False
    if kind == LogicalType.FLOAT.value:
        if isinstance(value, bool):
            return False
        try:
            float(str(value).strip().replace(",", "."))
            return True
        except (TypeError, ValueError):
            return False
    if kind in {LogicalType.DATE.value, LogicalType.DATETIME.value}:
        if isinstance(value, (date, datetime, pd.Timestamp)):
            return True
        text = str(value).strip()
        if not text:
            return False
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y"):
            try:
                datetime.strptime(text, fmt)
                return True
            except ValueError:
                continue
        try:
            parsed = pd.to_datetime(text, errors="raise")
            return not pd.isna(parsed)
        except Exception:
            return False
    return False


def logical_type_for_conversion(operation: Any) -> str:
    mapping = {
        "to_string": LogicalType.TEXT.value,
        "to_integer": LogicalType.INTEGER.value,
        "to_float": LogicalType.FLOAT.value,
        "to_date": LogicalType.DATE.value,
        "to_datetime": LogicalType.DATETIME.value,
        "to_boolean": LogicalType.BOOLEAN.value,
    }
    return mapping.get(str(operation or "").strip().lower(), "")


def merge_logical_types(values: Any) -> str:
    kinds = {normalize_logical_type(value) for value in values or []}
    kinds.discard("")
    if not kinds:
        return ""
    if len(kinds) == 1:
        return next(iter(kinds))
    if kinds <= {LogicalType.INTEGER.value, LogicalType.FLOAT.value}:
        return LogicalType.FLOAT.value
    if kinds <= {LogicalType.DATE.value, LogicalType.DATETIME.value}:
        return LogicalType.DATETIME.value
    return LogicalType.TEXT.value



def infer_frame_logical_types(frame: pd.DataFrame) -> dict[str, str]:
    result: dict[str, str] = {}
    for column in frame.columns:
        kind = infer_series_logical_type(frame[column])
        if kind:
            result[str(column)] = kind
    return result


def scalar_to_text(value: Any) -> Any:
    if is_missing_scalar(value):
        return pd.NA
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, Integral):
        return str(value)
    if isinstance(value, Decimal):
        return str(int(value)) if value.is_finite() and value == value.to_integral_value() else str(value)
    if isinstance(value, Number) and not isinstance(value, bool):
        numeric = float(value)
        if math.isfinite(numeric) and numeric.is_integer():
            return str(int(numeric))
    return str(value)


class IntegerFractionError(ValueError):
    """A decimal fraction rejected by the configured integer conversion."""


class IntegerRangeError(ValueError):
    """A value that cannot be represented by signed 64-bit integer storage."""


def scalar_to_integer(
    value: Any,
    *,
    decimal_separator: str = ".",
    thousands_separator: str = "",
    integer_decimal_action: str = "error",
) -> int | None:
    """Parse a signed 64-bit integer without passing exact input through float."""
    if is_missing_scalar(value):
        return None
    if isinstance(value, Integral):
        number = int(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        if not isinstance(value, Number):
            if thousands_separator:
                text = text.replace(str(thousands_separator), "")
            if decimal_separator and decimal_separator != ".":
                text = text.replace(str(decimal_separator), ".")
        try:
            numeric = Decimal.from_float(float(value)) if isinstance(value, Real) else Decimal(text)
        except (InvalidOperation, ValueError):
            raise ValueError(f'Wert kann nicht in Zahl umgewandelt werden: "{scalar_to_text(value)}"') from None
        if not numeric.is_finite():
            raise ValueError(f'Wert kann nicht in Zahl umgewandelt werden: "{scalar_to_text(value)}"')
        action = str(integer_decimal_action or "error").strip().lower()
        rounding = {
            "round": ROUND_HALF_UP, "floor": ROUND_FLOOR,
            "ceil": ROUND_CEILING, "truncate": ROUND_DOWN,
        }.get(action)
        rounded = numeric.to_integral_value(rounding=rounding or ROUND_DOWN)
        if rounded != numeric and rounding is None:
            raise IntegerFractionError(
                f'Dezimalwert kann nicht verlustfrei in Ganzzahl umgewandelt werden: "{scalar_to_text(value)}"'
            )
        if rounded < -(2**63) or rounded > 2**63 - 1:
            raise IntegerRangeError(f'Wert liegt außerhalb des Ganzzahlbereichs (-2^63 bis 2^63-1): "{scalar_to_text(value)}"')
        number = int(rounded)
    if number < -(2**63) or number > 2**63 - 1:
        raise IntegerRangeError(f'Wert liegt außerhalb des Ganzzahlbereichs (-2^63 bis 2^63-1): "{scalar_to_text(value)}"')
    return number


def scalar_to_number(
    value: Any,
    *,
    decimal_separator: str = ".",
    thousands_separator: str = "",
) -> float | None:
    if is_missing_scalar(value):
        return None
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, Number):
        numeric = float(value)
        return numeric if math.isfinite(numeric) else None
    text = str(value).strip()
    if not text:
        return None
    if thousands_separator:
        text = text.replace(str(thousands_separator), "")
    if decimal_separator and decimal_separator != ".":
        text = text.replace(str(decimal_separator), ".")
    try:
        numeric = float(text)
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def coerce_series_to_logical_type(
    series: pd.Series,
    logical_type: Any,
    *,
    decimal_separator: str = ".",
    thousands_separator: str = "",
    date_format: str = "",
    fallback_date_formats: Any = (),
    integer_decimal_action: str = "error",
    errors: str = "coerce",
) -> pd.Series:
    kind = normalize_logical_type(logical_type)
    if not kind:
        raise ValueError(f"Unbekannter Datentyp: {logical_type}")

    if kind == LogicalType.TEXT.value:
        return series.map(scalar_to_text).astype("string")

    if kind == LogicalType.BOOLEAN.value:
        true_values = {"1", "true", "wahr", "yes", "ja"}
        false_values = {"0", "false", "falsch", "no", "nein"}
        def boolean_value(value: Any) -> Any:
            if is_missing_scalar(value):
                return pd.NA
            if isinstance(value, bool):
                return value
            text = str(value).strip().casefold()
            if not text:
                return pd.NA
            if text in true_values:
                return True
            if text in false_values:
                return False
            if errors == "raise":
                raise ValueError(f'Wert kann nicht in Ja/Nein (Boolean) umgewandelt werden: "{value}"')
            return pd.NA
        return series.map(boolean_value).astype("boolean")

    if kind == LogicalType.INTEGER.value:
        if pd.api.types.is_integer_dtype(series.dtype) and not pd.api.types.is_unsigned_integer_dtype(series.dtype):
            return series.astype("Int64")
        values: list[Any] = []
        for value in series:
            try:
                parsed = scalar_to_integer(
                    value, decimal_separator=decimal_separator,
                    thousands_separator=thousands_separator,
                    integer_decimal_action=integer_decimal_action,
                )
            except IntegerFractionError:
                # Fraction rejection is explicit even in the empty-on-error mode.
                raise
            except ValueError:
                if errors == "raise":
                    raise
                parsed = None
            values.append(pd.NA if parsed is None else parsed)
        return pd.Series(values, index=series.index, name=series.name, dtype="Int64")

    if kind == LogicalType.FLOAT.value:
        numeric = series.map(
            lambda value: scalar_to_number(
                value,
                decimal_separator=decimal_separator,
                thousands_separator=thousands_separator,
            )
        )
        numeric = pd.to_numeric(numeric, errors="coerce")
        if errors == "raise":
            invalid = series.notna() & series.astype("string").str.strip().ne("") & numeric.isna()
            if bool(invalid.any()):
                bad = series[invalid].iloc[0]
                raise ValueError(f'Wert kann nicht in Zahl umgewandelt werden: "{bad}"')
        return numeric.astype("Float64")

    if kind in {LogicalType.DATE.value, LogicalType.DATETIME.value}:
        formats: list[str] = []
        # Whitespace is literal mask content, not padding around a setting.
        primary_format = str(date_format or "")
        if primary_format.strip():
            formats.append(primary_format)
        raw_fallbacks = (
            [fallback_date_formats]
            if isinstance(fallback_date_formats, str)
            else list(fallback_date_formats or [])
        )
        for raw_format in raw_fallbacks:
            candidate = str(raw_format or "")
            if candidate.strip() and candidate not in formats:
                formats.append(candidate)

        if formats:
            converted = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
            for candidate in formats:
                parsed = pd.to_datetime(series, format=candidate, errors="coerce")
                converted = converted.where(converted.notna(), parsed)

            # ISO-Werte bleiben als interoperabler Rückfall zulässig. Das ist vor allem
            # für bereits typisierte/serialisierte Datumswerte relevant, die nicht mehr
            # der ursprünglichen Eingabemaske entsprechen.
            unresolved = converted.isna() & series.notna() & series.astype("string").str.strip().ne("")
            if bool(unresolved.any()):
                try:
                    parsed_iso = pd.to_datetime(series.loc[unresolved], format="ISO8601", errors="coerce")
                except (TypeError, ValueError):
                    parsed_iso = pd.to_datetime(series.loc[unresolved], errors="coerce")
                converted.loc[unresolved] = parsed_iso
        else:
            converted = pd.to_datetime(series, errors="coerce")
        if errors == "raise":
            invalid = series.notna() & series.astype("string").str.strip().ne("") & converted.isna()
            if bool(invalid.any()):
                bad = series[invalid].iloc[0]
                raise ValueError(f'Wert kann nicht in Datum umgewandelt werden: "{bad}"')
        if kind == LogicalType.DATE.value:
            return converted.map(lambda value: None if pd.isna(value) else value.date())
        return converted

    return series


def coerce_scalar_to_logical_type(
    value: Any,
    logical_type: Any,
    *,
    decimal_separator: str = ".",
    thousands_separator: str = "",
    date_format: str = "",
    integer_decimal_action: str = "error",
) -> Any:
    kind = normalize_logical_type(logical_type)
    if not kind:
        raise ValueError(f"Unbekannter Datentyp: {logical_type}")
    if is_missing_scalar(value):
        return pd.NA
    if kind in {LogicalType.DATE.value, LogicalType.DATETIME.value} and not str(date_format or "").strip():
        text = str(value).strip()
        formats = (
            "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
            "%d.%m.%Y %H:%M:%S", "%d.%m.%Y",
        )
        for fmt in formats:
            try:
                parsed = datetime.strptime(text, fmt)
                return parsed.date() if kind == LogicalType.DATE.value else pd.Timestamp(parsed)
            except ValueError:
                continue
    converted = coerce_series_to_logical_type(
        pd.Series([value]),
        kind,
        decimal_separator=decimal_separator,
        thousands_separator=thousands_separator,
        date_format=date_format,
        integer_decimal_action=integer_decimal_action,
        errors="raise",
    )
    result = converted.iloc[0]
    if is_missing_scalar(result) and not is_missing_scalar(value):
        raise ValueError(f'Wert kann nicht in {kind} umgewandelt werden: "{value}"')
    if kind == LogicalType.BOOLEAN.value:
        return bool(result)
    if kind == LogicalType.INTEGER.value:
        return int(result)
    if kind == LogicalType.FLOAT.value:
        return float(result)
    if kind == LogicalType.TEXT.value:
        return str(result)
    if kind == LogicalType.DATETIME.value and isinstance(result, pd.Timestamp):
        return result
    return result
