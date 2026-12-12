from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from typing import Any

from .columns import clean_column_text, normalize_source_column_names


def prepare_csv_text(text: str, configured_delimiter: str = ";") -> tuple[str, str]:
    text = text.replace("\x00", "").lstrip("\ufeff")
    if not text.strip():
        raise ValueError("Datei ist leer")

    raw_lines = text.splitlines()
    meaningful_index = next(
        (index for index, line in enumerate(raw_lines) if clean_column_text(line)),
        None,
    )
    if meaningful_index is None:
        raise ValueError("Datei enthält keine Daten")

    delimiter = "\t" if configured_delimiter == "\\t" else str(configured_delimiter or ";")
    first_line = clean_column_text(raw_lines[meaningful_index])
    if first_line.lower().startswith("sep=") and len(first_line) >= 5:
        delimiter = first_line[4:5]
        raw_lines = raw_lines[meaningful_index + 1 :]
    else:
        raw_lines = raw_lines[meaningful_index:]

    prepared = "\n".join(raw_lines)
    if not prepared.strip():
        raise ValueError("Nach der Steuerzeile sep= sind keine Daten vorhanden")
    return prepared, delimiter


def detect_csv_columns(
    text: str,
    configured_delimiter: str = ";",
    header_mode: str = "first_row",
    quote_character: str = '"',
    custom_columns: Iterable[Any] | None = None,
    max_rows: int = 25,
) -> tuple[list[str], str]:
    original_configured = "\t" if configured_delimiter == "\\t" else str(configured_delimiter or ";")
    sample_text, prepared_delimiter = prepare_csv_text(text, original_configured)
    directive_delimiter = prepared_delimiter if prepared_delimiter != original_configured else ""
    configured_delimiter = original_configured
    candidates: list[str] = []
    for delimiter in (directive_delimiter, configured_delimiter):
        if delimiter and delimiter not in candidates:
            candidates.append(delimiter)

    try:
        detected = csv.Sniffer().sniff(sample_text[:65536], delimiters=";,|\t").delimiter
        if detected not in candidates:
            candidates.insert(0 if not directive_delimiter else 1, detected)
    except csv.Error:
        pass

    for delimiter in (";", ",", "\t", "|"):
        if delimiter not in candidates:
            candidates.append(delimiter)

    no_header = str(header_mode).lower() in {"no_header", "none", "no"}
    custom_values = list(custom_columns or [])
    best: tuple[tuple[int, float, int, int, int], list[str], str] | None = None
    errors: list[str] = []

    for order, delimiter in enumerate(candidates):
        try:
            reader_kwargs: dict[str, Any] = {"delimiter": delimiter}
            if quote_character:
                reader_kwargs["quotechar"] = str(quote_character)
            else:
                reader_kwargs["quoting"] = csv.QUOTE_NONE

            rows: list[list[str]] = []
            row_limit = max(1, int(max_rows or 1))
            for row in csv.reader(io.StringIO(sample_text), **reader_kwargs):
                if not row:
                    continue
                rows.append(row)
                if len(rows) >= row_limit:
                    break
            if not rows:
                continue

            widths = [len(row) for row in rows]
            most_common_width = max(set(widths), key=widths.count)
            consistency = widths.count(most_common_width) / len(widths)
            width = max(widths)
            if width <= 0:
                continue

            if no_header:
                raw_columns: list[Any] = [""] * width
                for index, value in enumerate(custom_values[:width]):
                    raw_columns[index] = value
            else:
                raw_columns = list(rows[0])
                if len(raw_columns) < width:
                    raw_columns.extend([""] * (width - len(raw_columns)))

            columns = normalize_source_column_names(raw_columns[:width])
            visible_header_count = sum(1 for value in raw_columns[:width] if clean_column_text(value))
            preference = len(candidates) - order
            score = (1 if width > 1 else 0, consistency, width, visible_header_count, preference)
            if best is None or score > best[0]:
                best = (score, columns, delimiter)
        except Exception as exc:
            errors.append(f"{repr(delimiter)}: {exc}")

    if best is None:
        details = "; ".join(errors[:4])
        raise ValueError("Spalten wurden nicht gefunden" + (f": {details}" if details else ""))
    return best[1], best[2]
