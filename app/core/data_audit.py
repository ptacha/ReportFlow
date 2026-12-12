from __future__ import annotations

"""Shared conditions and evaluation for the non-destructive Datenaudit task."""

import math
import re
import unicodedata
from collections.abc import Mapping
from datetime import date
from typing import Any

import pandas as pd

from ..system_columns import AUDITPROBLEME
from ..date_formatting import format_datetime_value
from .audit_date_format import (
    AUDIT_DATE_FORMAT_PRESETS, audit_date_format_problem, audit_valid_date_problem,
    validate_audit_date_format,
)


# Parameters hold lengths, literal values, allowed lists and strict date masks.
AUDIT_CONDITIONS: tuple[tuple[str, str], ...] = (
    ("Ungültige Windows-Zeichen", "windows_chars"),
    ("Gültiger Windows-Dateiname", "windows_filename"),
    ("Datumsformat prüfen", "date_format"),
    ("Gültiges Datum", "valid_date"),
    ("Buchstaben vorhanden", "letters_present"),
    ("Ziffern vorhanden", "digits_present"),
    ("Mindestlänge", "min_length"),
    ("Maximallänge", "max_length"),
    ("Exakte Länge", "exact_length"),
    ("Nicht leer", "not_empty"),
    ("Festwert", "fixed_value"),
    ("Einfache Anführungszeichen (')", "single_quote"),
    ('Doppelte Anführungszeichen (")', "double_quote"),
    ("Semikolon (;)", "semicolon"),
    ("Komma (,)", "comma"),
    ("Tabulatorzeichen", "tab"),
    ("Rand-Leerzeichen vorhanden", "edge_spaces"),
    ("Zeilenumbrüche vorhanden", "line_break"),
    ("Unsichtbare Zeichen vorhanden", "invisible_chars"),
    ("Nur Ziffern zulässig", "only_digits"),
    ("Nur Buchstaben zulässig", "only_letters"),
    ("Wert aus Liste", "allowed_list"),
    ("Duplikat in Spalte", "duplicate"),
    ("Beginnt mit", "starts_with"),
    ("Endet mit", "ends_with"),
)

# Display labels may change; the codes are persisted in saved scenarios.
AUDIT_LABELS = dict((code, label) for label, code in AUDIT_CONDITIONS)
AUDIT_LENGTH_RULES = frozenset({"min_length", "max_length", "exact_length"})
AUDIT_LITERAL_RULES = frozenset({"fixed_value", "starts_with", "ends_with"})
AUDIT_PARAMETER_RULES = AUDIT_LENGTH_RULES | AUDIT_LITERAL_RULES | {"allowed_list", "date_format"}
AUDIT_RESULT_COLUMN_DEFAULT = AUDITPROBLEME
AUDIT_INVALID_WINDOWS_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_FILENAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}) | frozenset(
    prefix + suffix for prefix in ("COM", "LPT") for suffix in "123456789¹²³"
)


def audit_parameter_text(value: Any) -> str:
    """Retain literal parameter spaces and falsy values such as zero and False."""
    return "" if value is None else str(value)


def audit_allowed_list_values(value: Any) -> list[str]:
    """Read literal list members, retaining legacy semicolon-list semantics."""
    if isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            raise ValueError("Listenwerte müssen Text sein")
        return list(value)
    return [item.strip() for item in audit_parameter_text(value).split(";") if item.strip()]


def normalize_audit_rule(rule: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize stored rule codes and parameters without changing column names."""
    normalized = dict(rule)
    normalized["condition"] = audit_parameter_text(rule.get("condition", "")).strip()
    value = rule.get("value", "")
    normalized["value"] = (
        list(value) if normalized["condition"] == "allowed_list" and isinstance(value, list)
        else audit_parameter_text(value)
    )
    return normalized


def _windows_filename_problem(text: str) -> str:
    """Validate one Win32 filename component, not a destination path or existence."""
    if not text:
        return "Windows-Dateiname fehlt"
    if text in {".", ".."}:
        return 'Ungültiger Windows-Dateiname ("." und ".." sind nicht zulässig)'
    bad = list(dict.fromkeys(char for char in text if char in AUDIT_INVALID_WINDOWS_CHARS or ord(char) < 32))
    if bad:
        rendered = ", ".join(repr(char) if ord(char) < 32 else char for char in bad)
        return f"Ungültiger Windows-Dateiname (unzulässige Zeichen: {rendered})"
    if text.endswith((".", " ")):
        return "Ungültiger Windows-Dateiname (endet mit Punkt oder Leerzeichen)"
    stem = text.partition(".")[0].rstrip(" ").upper()
    if stem in _WINDOWS_RESERVED_FILENAMES:
        return f'Ungültiger Windows-Dateiname (reservierter Gerätename "{stem}")'
    # Supplementary characters occupy two UTF-16 units. Counting code points
    # avoids encoding failures on a lone surrogate in externally supplied text.
    units = sum(2 if ord(char) > 0xFFFF else 1 for char in text)
    if units > 255:
        return f"Ungültiger Windows-Dateiname ({units} UTF-16-Einheiten, maximal 255)"
    return ""


def _edge_whitespace_problem(text: str) -> str:
    if not text or text == text.strip():
        return ""
    leading = text[:len(text) - len(text.lstrip())]
    trailing = text[len(text.rstrip()):]
    characters = list(dict.fromkeys(leading + trailing))
    if characters == [" "]:
        return "Rand-Leerzeichen vorhanden"
    labels = {
        " ": "Leerzeichen", "\t": "Tabulator", "\r": "Wagenrücklauf",
        "\n": "Zeilenumbruch", "\u00a0": "Geschütztes Leerzeichen",
        "\u2007": "Ziffern-Leerzeichen", "\u202f": "Schmales geschütztes Leerzeichen",
    }
    rendered = ", ".join(
        f"{labels.get(char, unicodedata.name(char, 'Unicode-Leerraum'))} (U+{ord(char):04X})"
        for char in characters
    )
    return f"Rand-Leerzeichen vorhanden ({rendered})"


def _invisible_characters_problem(text: str) -> str:
    """Describe hidden controls, formatting and special spaces without emitting them."""
    characters = []
    for char in dict.fromkeys(text):
        codepoint = ord(char)
        category = unicodedata.category(char)
        if (
            category in {"Cc", "Cf", "Zl", "Zp"}
            or (category == "Zs" and char != " ")
            or codepoint == 0x034F
            or 0x180B <= codepoint <= 0x180F
            or 0xFE00 <= codepoint <= 0xFE0F
            or 0xE0100 <= codepoint <= 0xE01EF
        ):
            characters.append(char)
    if not characters:
        return ""
    labels = {
        "\0": "Nullzeichen", "\t": "Tabulator (TAB)",
        "\n": "Zeilenumbruch (LF)", "\r": "Wagenrücklauf (CR)",
        "\v": "Vertikaler Tabulator", "\f": "Seitenumbruch",
        "\x85": "Nächste Zeile (NEL)",
        "\u00a0": "Geschütztes Leerzeichen",
        "\u00ad": "Bedingter Trennstrich",
        "\u034f": "Unsichtbarer Graphemverbinder",
        "\u2007": "Ziffern-Leerzeichen",
        "\u200b": "Leerzeichen ohne Breite",
        "\u200c": "Verbindungshemmer ohne Breite",
        "\u200d": "Verbinder ohne Breite",
        "\u2028": "Unicode-Zeilentrenner",
        "\u2029": "Unicode-Absatztrenner",
        "\u202f": "Schmales geschütztes Leerzeichen",
        "\u2060": "Wortverbinder ohne Breite",
        "\ufeff": "Byte Order Mark (BOM)",
    }
    rendered = ", ".join(
        f"{labels.get(char, unicodedata.name(char, 'Steuerzeichen'))} (U+{ord(char):04X})"
        for char in characters
    )
    return f"Unsichtbare Zeichen vorhanden ({rendered})"


def audit_text(value: Any) -> str:
    try:
        if value is None or value is pd.NA or bool(pd.isna(value)):
            return ""
    except (TypeError, ValueError):
        pass
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return str(int(value))
    return str(value)


def validate_audit_settings(settings: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    result_column = str(settings.get("result_column", "") or "").strip()
    if not result_column:
        errors.append("Name der Audit-Ergebnisspalte fehlt")
    rules = settings.get("rules", [])
    if not isinstance(rules, list) or not rules:
        return [*errors, "Mindestens eine Prüfregel hinzufügen"]
    for index, rule in enumerate(rules, 1):
        if not isinstance(rule, dict):
            errors.append(f"Prüfregel {index}: Ungültige Regel")
            continue
        normalized = normalize_audit_rule(rule)
        column = audit_parameter_text(normalized.get("column", ""))
        condition = normalized["condition"]
        value = normalized["value"]
        if not column.strip():
            errors.append(f"Prüfregel {index}: Spalte fehlt")
        if condition not in AUDIT_LABELS:
            errors.append(f"Prüfregel {index}: Ungültige Prüfbedingung")
        elif condition in AUDIT_LENGTH_RULES:
            try:
                if not value.strip().isdigit() or int(value.strip()) < 0:
                    raise ValueError
            except ValueError:
                errors.append(f"Prüfregel {index}: Wert muss eine nicht negative ganze Zahl sein")
        elif condition == "date_format":
            problem = validate_audit_date_format(value)
            if problem:
                errors.append(f"Prüfregel {index}: {problem}")
        elif condition == "allowed_list":
            try:
                values = audit_allowed_list_values(value)
            except ValueError as exc:
                errors.append(f"Prüfregel {index}: {exc}")
            else:
                if not values:
                    errors.append(f"Prüfregel {index}: Mindestens einen Listenwert angeben")
        elif condition in AUDIT_PARAMETER_RULES and not value:
            errors.append(f"Prüfregel {index}: Wert für {AUDIT_LABELS[condition]} fehlt")
    return errors


def audit_problem(column: str, condition: str, expected: str | list[str], text: str, *, duplicate: bool = False) -> str:
    """Return a self-contained German sentence without a final full stop, or empty."""
    prefix = f"{column}: "
    if condition == "windows_chars":
        bad = list(dict.fromkeys(char for char in text if char in AUDIT_INVALID_WINDOWS_CHARS or ord(char) < 32))
        if bad:
            rendered = ", ".join(repr(char) if ord(char) < 32 else char for char in bad)
            return prefix + f"Ungültige Windows-Zeichen ({rendered})"
    elif condition == "windows_filename":
        problem = _windows_filename_problem(text)
        if problem:
            return prefix + problem
    elif condition == "date_format":
        problem = audit_date_format_problem(text, expected)
        if problem:
            return prefix + problem
    elif condition == "valid_date":
        problem = audit_valid_date_problem(text)
        if problem:
            return prefix + problem
    elif condition == "letters_present" and any(char.isalpha() for char in text):
        return prefix + "Buchstaben vorhanden"
    elif condition == "digits_present" and any(char.isdigit() for char in text):
        return prefix + "Ziffern vorhanden"
    elif condition == "min_length" and len(text) < int(expected):
        return prefix + f"Mindestlänge {expected} unterschritten"
    elif condition == "max_length" and len(text) > int(expected):
        return prefix + f"Maximallänge {expected} überschritten"
    elif condition == "exact_length" and len(text) != int(expected):
        return prefix + f"Exakte Länge {expected} nicht eingehalten"
    elif condition == "not_empty" and not text.strip():
        return prefix + "Wert fehlt"
    elif condition == "fixed_value" and text != expected:
        return prefix + f'Festwert "{expected}" erwartet'
    elif condition == "starts_with" and not text.startswith(expected):
        return prefix + f'Beginnt nicht mit "{expected}"'
    elif condition == "ends_with" and not text.endswith(expected):
        return prefix + f'Endet nicht mit "{expected}"'
    elif condition == "single_quote" and "'" in text:
        return prefix + "Einfache Anführungszeichen (') vorhanden"
    elif condition == "double_quote" and '"' in text:
        return prefix + 'Doppelte Anführungszeichen (") vorhanden'
    elif condition == "semicolon" and ";" in text:
        return prefix + "Semikolon (;) vorhanden"
    elif condition == "comma" and "," in text:
        return prefix + "Komma (,) vorhanden"
    elif condition == "tab" and "\t" in text:
        return prefix + "Tabulatorzeichen vorhanden"
    elif condition == "edge_spaces":
        problem = _edge_whitespace_problem(text)
        if problem:
            return prefix + problem
    elif condition == "line_break" and ("\r" in text or "\n" in text):
        return prefix + "Zeilenumbruch vorhanden"
    elif condition == "invisible_chars":
        problem = _invisible_characters_problem(text)
        if problem:
            return prefix + problem
    elif condition == "only_digits" and text.strip() and not all(char.isdigit() for char in text):
        return prefix + "Nicht ausschließlich Ziffern"
    elif condition == "only_letters" and text.strip() and not all(char.isalpha() for char in text):
        return prefix + "Nicht ausschließlich Buchstaben"
    elif condition == "allowed_list" and text not in set(audit_allowed_list_values(expected)):
        return prefix + "Wert nicht in erlaubter Liste"
    elif condition == "duplicate" and duplicate and text.strip():
        return prefix + "Duplikat in Spalte"
    return ""


def audit_frame(
    frame: pd.DataFrame,
    rules: list[dict[str, Any]],
    result_column: str,
    duplicates: Mapping[str, set[str]] | None = None,
    *,
    display_formats: Mapping[str, str] | None = None,
) -> pd.DataFrame:
    """Audit every source row without changing its values, order or count."""
    result = frame.copy()
    duplicates = duplicates or {}
    display_formats = display_formats or {}
    compiled = [(str(rule["column"]), rule["condition"], rule["value"])
                for rule in (normalize_audit_rule(item) for item in rules)]
    report: list[str] = []
    for row in result.itertuples(index=False, name=None):
        by_column = dict(zip(result.columns, row))
        messages: list[str] = []
        for column, condition, expected in compiled:
            value = by_column[column]
            text = audit_text(value)
            # Only strict format checks use the current presentation of a typed
            # date. Source strings stay exact, even if a stale display format
            # is present. Other audit rules retain their raw-value semantics.
            display_format = str(display_formats.get(column, "") or "")
            if condition == "date_format" and text and isinstance(value, date) and display_format:
                try:
                    text = format_datetime_value(value, display_format)
                except (AttributeError, OSError, OverflowError, TypeError, ValueError):
                    text = audit_text(value)
            if condition == "duplicate":
                issue = audit_problem(column, condition, expected, text, duplicate=text in duplicates.get(column, set()))
            else:
                issue = audit_problem(column, condition, expected, text)
            if issue:
                messages.append(issue)
        report.append("; ".join(messages))
    result[result_column] = pd.Series(report, index=result.index, dtype="string")
    return result
