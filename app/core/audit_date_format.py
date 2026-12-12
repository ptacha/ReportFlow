"""Strict preset date checks without converting source table values."""
from __future__ import annotations

from datetime import date, datetime
from functools import lru_cache
import json
import re


_PRESET_PARTS: dict[str, tuple[tuple[str, ...], str]] = {
    "TT.MM.JJJJ": (("day", "month", "year"), "."),
    "TT/MM/JJJJ": (("day", "month", "year"), "/"),
    "TT-MM-JJJJ": (("day", "month", "year"), "-"),
    "MM/TT/JJJJ": (("month", "day", "year"), "/"),
    "MM-TT-JJJJ": (("month", "day", "year"), "-"),
    "JJJJ-MM-TT": (("year", "month", "day"), "-"),
    "JJJJ/MM/TT": (("year", "month", "day"), "/"),
    "JJJJ.MM.TT": (("year", "month", "day"), "."),
}
AUDIT_DATE_FORMAT_PRESETS: tuple[str, ...] = tuple(_PRESET_PARTS)
_FORMAT_SELECTION_ERROR = "Nur vorgegebene Datumsformate sind zulässig; Format aus Liste auswählen"
_ISO_DATETIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?(?:[+-](?P<offset_hour>[0-9]{2}):(?P<offset_minute>[0-9]{2}))?"
)


def _quoted(value: str, limit: int = 160) -> str:
    """Keep row diagnostics bounded and escape control characters and surrogates."""
    rendered = json.dumps(value, ensure_ascii=True)
    if len(rendered) <= limit:
        return rendered
    shortened = value[:limit]
    while len(json.dumps(shortened + "...", ensure_ascii=True)) > limit:
        shortened = shortened[:-1]
    return json.dumps(shortened + "...", ensure_ascii=True)


@lru_cache(maxsize=8)
def _compile_audit_date_format(mask: str) -> re.Pattern[str]:
    try:
        fields, separator = _PRESET_PARTS[mask]
    except KeyError:
        raise ValueError(_FORMAT_SELECTION_ERROR) from None
    parts = [f"(?P<{field}>[0-9]{{{4 if field == 'year' else 2}}})" for field in fields]
    return re.compile(re.escape(separator).join(parts))


def validate_audit_date_format(mask: str) -> str:
    """Accept only exact preset values, including when settings came from JSON."""
    return "" if isinstance(mask, str) and mask in _PRESET_PARTS else _FORMAT_SELECTION_ERROR


def audit_date_format_problem(text: str, mask: str) -> str:
    """Require a listed format and a valid Gregorian date; empty values pass.

    Empty cells can be checked separately by ``not_empty``. Source whitespace is
    significant. Unlisted masks are rejected even when the source cell is empty.
    """
    problem = validate_audit_date_format(mask)
    if problem:
        return f"Datumsformat prüfen - ungültige Maske {_quoted(str(mask))}: {problem}"
    compiled = _compile_audit_date_format(mask)
    if text == "":
        return ""
    match = compiled.fullmatch(text)
    if match is None:
        return f"Datumsformat prüfen - anderes Format; erwartet {_quoted(mask)}; Wert {_quoted(text)}"
    year, month, day = (int(match.group(field)) for field in ("year", "month", "day"))
    try:
        date(year, month, day)
    except ValueError:
        return f"Datumsformat prüfen - ungültiges Kalenderdatum; erwartet {_quoted(mask)}; Wert {_quoted(text)}"
    return ""


@lru_cache(maxsize=8)
def _compile_calendar_date_format(mask: str) -> re.Pattern[str]:
    fields, separator = _PRESET_PARTS[mask]
    parts = [f"(?P<{field}>[0-9]{{{4 if field == 'year' else '1,2'}}})" for field in fields]
    return re.compile(re.escape(separator).join(parts))


def audit_valid_date_problem(text: str) -> str:
    """Check calendar validity without assigning a type or interpreting a locale.

    One- or two-digit day/month fields are accepted in the eight supported
    layouts. Ambiguous text passes if at least one layout describes a real
    date; no particular interpretation is selected or written to the table.
    Canonical ISO datetimes emitted by text import include a space, seconds,
    optional fractional seconds and an optional numeric UTC offset. A supplied
    time or offset must be valid as well. Empty cells use ``not_empty`` instead.
    """
    if text == "":
        return ""
    matched_calendar_layout = False
    for mask in AUDIT_DATE_FORMAT_PRESETS:
        match = _compile_calendar_date_format(mask).fullmatch(text)
        if match is None:
            continue
        matched_calendar_layout = True
        year, month, day = (int(match.group(field)) for field in ("year", "month", "day"))
        try:
            date(year, month, day)
        except ValueError:
            continue
        return ""
    if matched_calendar_layout:
        return f"Gültiges Datum - ungültiges Kalenderdatum; Wert {_quoted(text)}"
    iso_match = _ISO_DATETIME.fullmatch(text)
    if iso_match:
        if iso_match.group("offset_hour") is not None and (
            int(iso_match.group("offset_hour")) > 23 or int(iso_match.group("offset_minute")) > 59
        ):
            return f"Gültiges Datum - ungültiger UTC-Versatz; Wert {_quoted(text)}"
        try:
            datetime.fromisoformat(text)
        except ValueError:
            return f"Gültiges Datum - ungültiges Datum oder ungültige Uhrzeit; Wert {_quoted(text)}"
        return ""
    return f"Gültiges Datum - kein unterstütztes Datumsformat; Wert {_quoted(text)}"
