"""Shared date boundaries and character-count operands for row filters."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
import re
from typing import Any

import pandas as pd

from .date_parsing import parse_datetime_flexible
from .numeric_comparison import exact_numeric, numeric_filter_bounds
from .types import is_missing_scalar, normalize_logical_type


DATE_OPERATORS = frozenset({'equals', 'not_equals', 'in', 'greater', 'greater_equal',
                            'less', 'less_equal', 'between'})
LEGACY_DATE_OPERATORS = {'date_before': 'less', 'date_after': 'greater', 'date_between': 'between'}
LENGTH_OPERATOR_LABELS = {
    'length_equals': 'Zeichenanzahl gleich',
    'length_not_equals': 'Zeichenanzahl ungleich',
    'length_greater': 'Zeichenanzahl größer als',
    'length_greater_equal': 'Zeichenanzahl größer oder gleich',
    'length_less': 'Zeichenanzahl kleiner als',
    'length_less_equal': 'Zeichenanzahl kleiner oder gleich',
    'length_between': 'Zeichenanzahl zwischen',
}
LENGTH_OPERATORS = frozenset(LENGTH_OPERATOR_LABELS)
_OPERATOR_LABELS = {
    'equals': 'Gleich', 'not_equals': 'Ungleich', 'in': 'In Liste (einer der Werte)',
    'greater': 'Größer als', 'greater_equal': 'Größer oder gleich',
    'less': 'Kleiner als', 'less_equal': 'Kleiner oder gleich', 'between': 'Zwischen (einschließlich)',
    'date_before': 'Datum vor', 'date_after': 'Datum nach', 'date_between': 'Datum zwischen',
    'contains': 'Enthält', 'not_contains': 'Enthält nicht', 'starts_with': 'Beginnt mit',
    'ends_with': 'Endet mit', 'empty': 'Leer', 'not_empty': 'Nicht leer', 'regex': 'Regulärer Ausdruck',
    **LENGTH_OPERATOR_LABELS,
}
_BOOLEAN_VALUES = {'1': True, 'true': True, 'wahr': True, 'yes': True, 'ja': True,
                   '0': False, 'false': False, 'falsch': False, 'no': False, 'nein': False}
_DAY_DE = re.compile(r'\d{1,2}\.\d{1,2}\.\d{4}\Z')
_DAY_ISO = re.compile(r'\d{4}-\d{2}-\d{2}\Z')
_STAMP = re.compile(r'(\d{1,2}\.\d{1,2}\.\d{4}|\d{4}-\d{2}-\d{2})[ T]'
                    r'(\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:\d{2})?)\Z')


def _condition_error(operator: str, column: str, message: str) -> ValueError:
    location = f' für Spalte \"{column}\"' if column else ''
    return ValueError(f'Filterung: \"{_OPERATOR_LABELS.get(operator, operator)}\"{location}: {message.removeprefix("Filterung: ")}')


def _filter_literals(operator: str, value: Any) -> list[Any]:
    if operator != 'in':
        return [value]
    if isinstance(value, list):
        return value
    # Retain the legacy comma-delimited scalar list. A literal JSON list never
    # splits decimal commas or punctuation within its members.
    return [item.strip() if item.strip() else item for item in str(value).split(',')]


def numeric_filter_values(operator: str, value: Any, *, column: str = '') -> list[Any]:
    """Parse every numeric equality/list operand; only exact '' means NULL."""
    values = []
    for index, raw in enumerate(_filter_literals(operator, value), 1):
        if isinstance(raw, str) and raw == '':
            values.append(None)
            continue
        parsed = exact_numeric(raw, decimal_comma=True)
        if parsed is None:
            field = f'Listenwert {index}' if operator == 'in' else 'Wert'
            raise _condition_error(operator, column, f'{field} muss eine endliche Zahl sein; nur eine exakt leere Eingabe vergleicht leere Zellen')
        values.append(parsed)
    return values


def boolean_filter_values(operator: str, value: Any, *, column: str = '') -> list[bool | None]:
    """Use the conversion aliases, independently of text case-sensitivity."""
    values = []
    for index, raw in enumerate(_filter_literals(operator, value), 1):
        if isinstance(raw, str) and raw == '':
            values.append(None)
            continue
        parsed = _BOOLEAN_VALUES.get(str(raw).strip().casefold())
        if parsed is None:
            field = f'Listenwert {index}' if operator == 'in' else 'Wert'
            raise _condition_error(operator, column, f'{field} muss ein Boolean-Wert sein (True/False, Ja/Nein, Wahr/Falsch, Yes/No oder 1/0); nur eine exakt leere Eingabe vergleicht leere Zellen')
        values.append(parsed)
    return values


def validate_filter_condition(condition: dict[str, Any], logical_type: Any = '') -> None:
    """Shared UI/runtime preflight; validates operands without reading source rows."""
    operator = str(condition.get('operator', 'equals')).lower()
    column = str(condition.get('column', ''))
    value, value2 = condition.get('value'), condition.get('value2')
    if operator not in _OPERATOR_LABELS:
        raise _condition_error(operator, column, 'Gespeicherte Filterbedingung ist ungültig. Aufgabe erneut konfigurieren')
    if operator in LENGTH_OPERATORS:
        length_filter_bounds(operator, value, value2, column=column)
    elif is_date_filter(operator, logical_type):
        try:
            date_filter_bounds(operator, value, value2, logical_type=logical_type)
        except ValueError as exc:
            raise _condition_error(operator, column, str(exc)) from exc
    elif operator in {'equals', 'not_equals', 'in'}:
        kind = normalize_logical_type(logical_type)
        if kind in {'integer', 'float'}:
            numeric_filter_values(operator, value, column=column)
        elif kind == 'boolean':
            boolean_filter_values(operator, value, column=column)
    elif operator in {'greater', 'greater_equal', 'less', 'less_equal', 'between'}:
        try:
            numeric_filter_bounds(operator, value, value2)
        except ValueError as exc:
            raise _condition_error(operator, column, str(exc)) from exc


def length_filter_bounds(operator: Any, value: Any, value2: Any = None, *, column: str = '') -> list[int]:
    """Validate character counts without changing the legacy float-literal contract."""
    operator = str(operator or '').lower()
    if operator not in LENGTH_OPERATORS:
        raise ValueError('Gespeicherte Filterbedingung ist ungültig. Aufgabe erneut konfigurieren')

    def character_count(raw: Any, field: str) -> int:
        try:
            number = float(raw)
            if not math.isfinite(number) or number < 0 or not number.is_integer():
                raise ValueError
            return int(number)
        except (TypeError, ValueError, OverflowError) as exc:
            location = f' für Spalte \"{column}\"' if column else ''
            message = (f'Filterung: \"{LENGTH_OPERATOR_LABELS[operator]}\"{location}: '
                       f'{field} muss eine nichtnegative ganze Zeichenanzahl sein (z. B. 10).')
            text = raw.strip() if isinstance(raw, str) else ''
            if isinstance(raw, (date, datetime)) or _DAY_DE.fullmatch(text) or _DAY_ISO.fullmatch(text) or _STAMP.fullmatch(text):
                message += ' Für Datumsbereiche die Bedingung \"Zwischen (einschließlich)\" verwenden.'
            raise ValueError(message) from exc

    first = character_count(value, 'Von' if operator == 'length_between' else 'Wert')
    result = [first]
    if operator == 'length_between':
        result.append(character_count(value2, 'Bis'))
    return result


@dataclass(frozen=True)
class DateFilterBound:
    stamp: pd.Timestamp
    day_only: bool


def is_date_filter(operator: Any, logical_type: Any) -> bool:
    operator = str(operator or 'equals').lower()
    return operator in LEGACY_DATE_OPERATORS or (
        normalize_logical_type(logical_type) in {'date', 'datetime'} and operator in DATE_OPERATORS)


def _bound(value: Any, kind: str, label: str, *, legacy: bool = False) -> DateFilterBound:
    try:
        if is_missing_scalar(value):
            raise ValueError
        if isinstance(value, datetime):
            stamp, day_only = pd.Timestamp(value), False
        elif isinstance(value, date):
            stamp, day_only = pd.Timestamp(value), True
        elif isinstance(value, str):
            text = value.strip()
            if _DAY_DE.fullmatch(text):
                stamp, day_only = pd.Timestamp(datetime.strptime(text, '%d.%m.%Y')), True
            elif _DAY_ISO.fullmatch(text):
                stamp, day_only = pd.Timestamp(datetime.strptime(text, '%Y-%m-%d')), True
            elif (match := _STAMP.fullmatch(text)):
                day = datetime.strptime(match[1], '%d.%m.%Y' if '.' in match[1] else '%Y-%m-%d')
                stamp, day_only = pd.Timestamp(day.strftime('%Y-%m-%d') + 'T' + match[2]), False
            elif legacy:
                stamp = parse_datetime_flexible(text)
                if pd.isna(stamp):
                    raise ValueError
                day_only = not bool(re.search(r'\d:\d', text))
            else:
                raise ValueError
        else:
            raise ValueError
        if pd.isna(stamp) or (kind == 'date' and not day_only):
            raise ValueError
        if stamp.nanosecond:
            raise ValueError(f'Filterung: {label} enthält Nanosekunden; maximal sechs Nachkommastellen sind verlustfrei unterstützt')
        return DateFilterBound(stamp, day_only)
    except (TypeError, ValueError, OverflowError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith('Filterung:'):
            raise
        formats = 'TT.MM.JJJJ oder JJJJ-MM-TT'
        if kind == 'datetime':
            formats += '; Uhrzeit optional als HH:MM[:SS[.ffffff]]'
        raise ValueError(f'Filterung: {label} ist kein gültiges Datum ({formats}): {value!r}') from exc


def date_filter_bounds(operator: Any, value: Any, value2: Any = None, *, logical_type: str = 'datetime') -> list[DateFilterBound]:
    original = str(operator or 'equals').lower()
    legacy = original in LEGACY_DATE_OPERATORS
    operator = LEGACY_DATE_OPERATORS.get(original, original)
    kind = normalize_logical_type(logical_type)
    # Legacy date_* predicates accepted timestamp bounds even on DATE/text
    # columns; generic DATE comparisons use the stricter date-only contract.
    kind = kind if not legacy and kind in {'date', 'datetime'} else 'datetime'
    # Keep the existing IN contract: JSON lists are literal items. Only legacy
    # scalar strings are comma-delimited; never split commas within list items.
    values = value if isinstance(value, list) else [item.strip() for item in str(value).split(',')]
    if operator == 'in':
        return [_bound(item, kind, 'Listenwert', legacy=legacy) for item in values]
    result = [_bound(value, kind, 'Vergleichswert', legacy=legacy)]
    if operator == 'between':
        result.append(_bound(value2, kind, 'Zweiter Vergleichswert', legacy=legacy))
        try:
            if result[1].day_only:
                reversed_range = result[0].stamp >= _aligned(result[1], result[0].stamp, next_day=True)
            else:
                reversed_range = result[0].stamp > result[1].stamp
        except TypeError as exc:
            raise ValueError('Filterung: Datumsgrenzen müssen dieselbe Zeitzonenart verwenden') from exc
        if reversed_range:
            raise ValueError('Filterung: Die untere Datumsgrenze liegt nach der oberen Datumsgrenze')
    return result


def _aligned(bound: DateFilterBound, actual: pd.Timestamp, *, next_day: bool = False) -> pd.Timestamp:
    try:
        value = pd.Timestamp(bound.stamp.date() + timedelta(days=1)) if next_day else bound.stamp
    except (OverflowError, ValueError) as exc:
        raise ValueError('Filterung: Die inklusive obere Datumsgrenze liegt außerhalb des unterstützten Datumsbereichs') from exc
    # A date/wall-clock literal without an offset uses the stored timestamp's
    # timezone. Explicit offsets must not be discarded for naive source values.
    if value.tzinfo is None and actual.tzinfo is not None:
        value = value.tz_localize(actual.tzinfo)
    elif value.tzinfo is not None and actual.tzinfo is None:
        raise ValueError('Filterung: Eine Datumsgrenze mit Zeitzone kann nicht mit Werten ohne Zeitzone verglichen werden')
    return value


def date_filter_mask(series: pd.Series, operator: Any, value: Any, value2: Any = None,
                     *, logical_type: str = 'datetime') -> pd.Series:
    original = str(operator or 'equals').lower()
    operator = LEGACY_DATE_OPERATORS.get(original, original)
    bounds = date_filter_bounds(original, value, value2, logical_type=logical_type)
    legacy = original in LEGACY_DATE_OPERATORS

    def timestamp(raw: Any) -> pd.Timestamp | None:
        if is_missing_scalar(raw):
            return None
        if isinstance(raw, (date, datetime, pd.Timestamp)):
            return pd.Timestamp(raw)
        if legacy:
            parsed = parse_datetime_flexible(raw)
            return None if pd.isna(parsed) else pd.Timestamp(parsed)
        try:
            return _bound(raw, logical_type, 'Zellwert').stamp
        except ValueError:
            return None

    def equal(actual: pd.Timestamp, bound: DateFilterBound) -> bool:
        if bound.day_only:
            return actual.date() == bound.stamp.date()
        return actual == _aligned(bound, actual)

    def matches(raw: Any) -> bool:
        actual = timestamp(raw)
        if actual is None:
            # Preserve the existing negative-equality treatment of empty cells.
            return operator == 'not_equals'
        if operator == 'in':
            return any(equal(actual, bound) for bound in bounds)
        first = bounds[0]
        if operator == 'equals':
            return equal(actual, first)
        if operator == 'not_equals':
            return not equal(actual, first)
        lower = _aligned(first, actual)
        if operator == 'greater':
            if first.day_only and not legacy:
                return actual >= _aligned(first, actual, next_day=True)
            return actual > lower
        if operator == 'greater_equal':
            return actual >= lower
        if operator == 'less':
            return actual < lower
        if operator == 'less_equal':
            return actual < _aligned(first, actual, next_day=True) if first.day_only else actual <= lower
        upper = bounds[1]
        below_upper = actual < _aligned(upper, actual, next_day=True) if upper.day_only else actual <= _aligned(upper, actual)
        return actual >= lower and below_upper

    return pd.Series([matches(raw) for raw in series.array], index=series.index, dtype=bool)
