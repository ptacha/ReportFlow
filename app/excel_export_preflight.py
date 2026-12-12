"""Check selected XLSX values before starting write-only serialization."""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from numbers import Integral, Real
from typing import Any

import pandas as pd

EXCEL_ILLEGAL_CHARACTERS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")


def sanitize_excel_text(value: str) -> tuple[str, int]:
    # Excel uses LF for in-cell line breaks.
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    matches = EXCEL_ILLEGAL_CHARACTERS_RE.findall(value)
    return (EXCEL_ILLEGAL_CHARACTERS_RE.sub("", value), len(matches)) if matches else (value, 0)


def validate_excel_value(value: Any, sheet_name: str, cell: str, number_serializer: Any) -> None:
    """Reject values which the XLSX writer would silently shorten or round."""
    try:
        if value is None or value is pd.NA or bool(pd.isna(value)):
            return
    except (TypeError, ValueError):
        pass
    location = f"Tabellenblatt '{sheet_name}', Zelle {cell}"
    if isinstance(value, str):
        safe, _removed = sanitize_excel_text(value)
        if len(safe) > 32767:
            raise ValueError(
                f"{location}: Der Text enthält {len(safe)} Zeichen; Excel erlaubt höchstens 32767 Zeichen "
                "pro Zelle. Inhalt vor dem Export auf mehrere Zellen verteilen"
            )
    elif isinstance(value, (date, datetime, pd.Timestamp)):
        calendar_date = value.date() if isinstance(value, (datetime, pd.Timestamp)) else value
        if calendar_date < date(1900, 1, 1):
            raise ValueError(
                f"{location}: Datumswerte vor dem 01.01.1900 können von Excel nicht zuverlässig "
                "als Datum gespeichert werden. Spalte vor dem Export ausdrücklich in Text umwandeln"
            )
        if isinstance(value, (datetime, pd.Timestamp)):
            if value.tzinfo is not None:
                raise ValueError(
                    f"{location}: Excel unterstützt keine Zeitzonen. Spalte vor dem Export ausdrücklich "
                    "in Text umwandeln oder die Zeitzone in einer eigenen Konvertierung entfernen"
                )
            if value.microsecond % 1000 or getattr(value, "nanosecond", 0):
                raise ValueError(
                    f"{location}: Der Zeitstempel ist genauer als eine Millisekunde und kann von Excel "
                    "nicht verlustfrei gespeichert werden. Spalte vor dem Export ausdrücklich in Text umwandeln"
                )
    elif isinstance(value, Integral) and not isinstance(value, bool):
        if len(str(abs(int(value)))) > 15:
            raise ValueError(
                f"{location}: Die Ganzzahl überschreitet die Excel-Genauigkeit von 15 Ziffern. "
                "Spalte vor dem Export ausdrücklich in Text umwandeln, um alle Ziffern verlustfrei zu speichern"
            )
    elif isinstance(value, Real):
        number = float(value)
        if not math.isfinite(number) or float(number_serializer(value)) != number:
            raise ValueError(
                f"{location}: Die Zahl kann von Excel nicht verlustfrei gespeichert werden "
                "(begrenzte numerische Genauigkeit). Spalte vor dem Export ausdrücklich in Text umwandeln"
            )


def prepare_excel_sheets(runtime: Any, settings: dict[str, Any], sheet_refs: list[Any]) -> tuple[list[Any], set[str]]:
    from openpyxl.compat.strings import safe_string
    from openpyxl.utils import get_column_letter

    used: set[str] = set()
    planned_sheets: list[Any] = []
    for requested_name, _reference, ref, sheet_settings in sheet_refs:
        runtime._check_cancelled()
        sheet_name = runtime._unique_sheet_name(requested_name, used)
        output_columns, output_headers = runtime._excel_output_layout(
            ref, runtime._excel_sheet_layout_settings(settings, sheet_settings),
        )
        safe_headers: list[str] = []
        removed_count = 0
        for index, column in enumerate(output_headers, start=1):
            safe, removed = sanitize_excel_text(str(column))
            validate_excel_value(safe, sheet_name, f"{get_column_letter(index)}1", safe_string)
            safe_headers.append(safe)
            removed_count += removed
        if any(not header for header in safe_headers) or len(set(safe_headers)) != len(safe_headers):
            raise ValueError(
                f"Tabellenblatt '{sheet_name}': Leere oder doppelte Spaltennamen "
                "nach dem Entfernen unzulässiger Excel-Zeichen"
            )
        measured_widths = runtime._excel_measure_widths(
            ref, output_columns, safe_headers, validation_sheet=sheet_name,
        )
        planned_sheets.append((sheet_name, output_columns, safe_headers, removed_count, measured_widths))
    return planned_sheets, used
