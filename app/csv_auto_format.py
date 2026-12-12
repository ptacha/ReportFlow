"""Shared, multi-record CSV format detection for preview and execution.

Automatic detection deliberately fails on ambiguous input instead of silently
misreading columns or guessing whether the first record is a header.
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .text_encoding import decode_text_bytes

CSV_AUTO_SAMPLE_BYTES = 256 * 1024
CSV_AUTO_SAMPLE_RECORDS = 50
CSV_FORMAT_AUTO = 'automatic'
CSV_FORMAT_MANUAL = 'manual'


@dataclass(frozen=True)
class AutoCsvFormat:
    encoding: str
    delimiter: str
    quote_character: str
    header_mode: str
    sampled_records: int
    columns: int
    leading_blank: int
    sep_directive: bool


def csv_format_mode(settings: dict[str, Any]) -> str:
    # Older stored scenarios have no mode and must retain their manual format.
    return CSV_FORMAT_AUTO if settings.get('csv_format_mode') == CSV_FORMAT_AUTO else CSV_FORMAT_MANUAL


def _decode_sample(raw: bytes, label: str, *, truncated: bool = False) -> tuple[str, str]:
    # Не отрезать фиксированное число байтов: это могло разорвать UTF-символ
    # и ошибочно переключить автоимпорт на однобайтовую кодировку.
    probe = raw
    text, encoding = decode_text_bytes(probe, 'utf-8-sig', label, allow_incomplete_tail=truncated)
    if encoding in {'cp1252', 'latin-1', 'cp1251'}:
        try:
            cyrillic = probe.decode('cp1251')
        except UnicodeDecodeError:
            cyrillic = ''
        high_count = sum(byte >= 128 for byte in probe)
        cyrillic_count = sum('\u0400' <= char <= '\u052f' for char in cyrillic)
        runs = re.findall(r'[А-Яа-яЁё]{2,}', cyrillic)
        longest_cyrillic_word = max(map(len, runs), default=0)
        if high_count >= 3 and cyrillic_count / high_count >= 0.75:
            if longest_cyrillic_word >= 4:
                return cyrillic, 'cp1251'
            if longest_cyrillic_word >= 3:
                raise ValueError(
                    f'{label}: CP1251 oder Windows-1252 sind nicht sicher zu unterscheiden. '
                    'Bitte Kodierung unter Manuell wählen'
                )
        if encoding == 'latin-1' and high_count:
            raise ValueError(
                f'{label}: Die Kodierung kann nicht zuverlässig erkannt werden. '
                'Bitte Manuell wählen'
            )
    return text, encoding


def _split_control_lines(text: str) -> tuple[str, int, str | None]:
    lines = text.replace('\x00', '').lstrip('\ufeff').splitlines(keepends=True)
    first = next((n for n, line in enumerate(lines) if line.strip()), None)
    if first is None:
        raise ValueError('Die CSV-Datei ist leer')
    marker = lines[first].strip()
    directive = marker[4:5] if marker.lower().startswith('sep=') and len(marker) == 5 else None
    start = first + bool(directive)
    return ''.join(lines[start:]), first, directive


def _sample_records(text: str, delimiter: str, quote: str, *, truncated: bool = False,
                    max_records: int | None = None) -> list[list[str]]:
    return _sample_records_with_prefix(text, delimiter, quote, truncated=truncated, max_records=max_records)[0]


def _sample_records_with_prefix(text: str, delimiter: str, quote: str, *, truncated: bool = False,
                                max_records: int | None = None) -> tuple[list[list[str]], str]:
    kwargs: dict[str, Any] = {'delimiter': delimiter, 'strict': True}
    if quote:
        kwargs['quotechar'] = quote
    else:
        kwargs['quoting'] = csv.QUOTE_NONE
    rows: list[list[str]] = []
    record_limit = None if max_records is None else max(0, min(CSV_AUTO_SAMPLE_RECORDS, int(max_records)))
    if record_limit == 0:
        return rows, ''
    records_read = 0
    stream = io.StringIO(text, newline='')
    try:
        for row in csv.reader(stream, **kwargs):
            records_read += 1
            if row:
                rows.append(row)
            if len(rows) >= CSV_AUTO_SAMPLE_RECORDS or (record_limit is not None and records_read >= record_limit):
                break
    except csv.Error as exc:
        # На границе ограниченного образца не учитывать незаконченную запись
        # в кавычках. Полный файл затем читается и проверяется без этого допущения.
        if not (truncated and len(rows) >= 2 and "unexpected end of data" in str(exc)):
            raise
    return rows, text[:stream.tell()]


def _header_kind(value: str) -> str:
    value = value.strip()
    if not value:
        return 'empty'
    if re.fullmatch(r'[+-]?(?:\d+(?:[.,]\d+)?|\d{1,4}[./-]\d{1,2}[./-]\d{2,4})', value):
        return 'number'
    return 'text'


_HEADER_WORDS = {
    'id', 'nr', 'nummer', 'name', 'vorname', 'nachname', 'titel', 'datum', 'dateiname',
    'dateipfad', 'pfad', 'datei', 'quelle', 'wert', 'betrag', 'preis', 'text',
    'beschreibung', 'status', 'typ', 'type', 'code', 'barcode', 'aktenbarcode',
    'kartonbarcode', 'scan', 'scandatum', 'zeit', 'uhrzeit', 'ort', 'stadt',
    'city', 'country', 'land', 'alter', 'age', 'menge', 'anzahl', 'spalte',
    'column', 'first', 'last', 'email', 'kunde', 'kundenname', 'adresse',
}


def _infer_header(rows: list[list[str]], label: str) -> bool:
    first = rows[0]
    if len(rows) < 2:
        raise ValueError(f'{label}: Kopfzeile lässt sich anhand einer einzigen CSV-Zeile nicht erkennen. Bitte Manuell wählen')
    # Numeric/date values in the first record, repeated in subsequent rows,
    # are strong evidence that it is data rather than column names.
    if any(
        _header_kind(value) == 'number' and all(
            index < len(row) and _header_kind(row[index]) == 'number' for row in rows[1:]
        )
        for index, value in enumerate(first)
    ):
        return False
    first_clean = [str(value).strip() for value in first]
    # A CSV may intentionally contain distinct case-sensitive headers (abc, ABC).
    # They are valid column names in ReportFlow and must not be read as data.
    # Exact duplicate names are ambiguous; ask for a manual choice instead of
    # silently discarding the header and generating Spalte_1, Spalte_2, ...
    case_collision = len({value.casefold() for value in first_clean}) != len(first_clean)
    hits = sum(
        value.casefold().replace(' ', '').replace('_', '').replace('-', '') in _HEADER_WORDS
        or bool(re.fullmatch(r'(?:spalte|column|feld|field|header)\s*\d+', value, flags=re.I))
        for value in first_clean
    )
    if case_collision:
        if (len(set(first_clean)) == len(first_clean) and hits >= 2
                and all(_header_kind(v) == 'text' for v in first_clean)):
            return True
        raise ValueError(
            f'{label}: Ob die erste CSV-Zeile eine Kopfzeile ist, kann wegen '
            'ähnlicher Spaltennamen nicht sicher erkannt werden. Bitte Manuell wählen'
        )
    if hits >= 1 and all(_header_kind(v) != 'number' for v in first_clean):
        return True
    if all(_header_kind(v) == 'text' for v in first_clean) and any(
        _header_kind(row[index]) == 'number'
        for row in rows[1:] for index in range(min(len(first), len(row)))
    ):
        return True
    # A header often contains field-like words, not values/paths/dates.
    if (all(_header_kind(v) == 'text' for v in first_clean)
            and all(re.fullmatch(r'[\wÄÖÜäöüß][\wÄÖÜäöüß -]{0,59}', v) for v in first_clean)
            and any(any(('\\' in v or '/' in v or len(v) > 55) for v in row) for row in rows[1:])):
        return True
    raise ValueError(
        f'{label}: Ob die erste CSV-Zeile eine Kopfzeile ist, kann nicht sicher erkannt werden. '
        'Bitte Manuell wählen'
    )


def detect_auto_csv_format(raw: bytes, label: str = 'CSV-Datei', *, truncated: bool = False,
                           max_records: int | None = None) -> AutoCsvFormat:
    text, encoding = _decode_sample(raw, label, truncated=truncated)
    source, blank, directive = _split_control_lines(text)
    if truncated:
        # Do not validate or infer structure from an incomplete trailing record.
        last_end = max(source.rfind('\n'), source.rfind('\r'))
        if last_end >= 0:
            source = source[:last_end + 1]
    if not source.strip():
        raise ValueError(f'{label}: CSV-Struktur wurde nicht gefunden')
    separators = [directive] if directive else [';', ',', '\t', '|']
    choices: list[tuple[tuple[float, int, int, int], str, str, list[list[str]]]] = []
    for delimiter in separators:
        if not delimiter or len(delimiter) != 1:
            continue
        for quote in ('"', "'", ''):
            try:
                rows, sampled_text = _sample_records_with_prefix(source, delimiter, quote, truncated=truncated, max_records=max_records)
            except (csv.Error, UnicodeError):
                continue
            if len(rows) < 2:
                continue
            widths = [len(row) for row in rows]
            mode_width, count = Counter(widths).most_common(1)[0]
            consistency = count / len(widths)
            if mode_width <= 1 or consistency < 0.80:
                continue
            # A field starting with a quote immediately after the delimiter
            # is evidence for the chosen quoting syntax, not for QUOTE_NONE.
            quote_hits = 0
            if quote:
                prefix = re.escape(delimiter)
                quote_hits = len(re.findall(rf'(?:^|{prefix})\s*{re.escape(quote)}', source if max_records is None else sampled_text, re.M))
            score = (consistency, mode_width, 1 if quote_hits else 0, quote_hits)
            choices.append((score, delimiter, quote, rows))
    if not choices:
        # A genuine one-column CSV has no observable separator. A semicolon is
        # a harmless conventional default provided all sampled rows agree.
        single_rows, sampled_text = _sample_records_with_prefix(source, ';', '"', truncated=truncated, max_records=max_records)
        if len(single_rows) >= 2 and all(len(row) == 1 for row in single_rows):
            # Detect a *repeated* unsupported separator instead of silently
            # treating a structured file as one textual column.
            for unsupported in ('~', '^', '#'):
                try:
                    probe = _sample_records(source, unsupported, '"', truncated=truncated, max_records=max_records)
                except csv.Error:
                    continue
                if len(probe) >= 2 and len({len(row) for row in probe}) == 1 and len(probe[0]) > 1:
                    raise ValueError(
                        f'{label}: Trennzeichen {unsupported!r} wird nicht unterstützt. '
                        'Bitte CSV mit Semikolon, Komma, Tabulator oder | bereitstellen'
                    )
            quote = '"'
            if any(row.lstrip().startswith("'") for row in (source if max_records is None else sampled_text).splitlines()):
                # A single-column file may still have quoted fields.
                try:
                    trial = _sample_records(source, ';', "'", truncated=truncated, max_records=max_records)
                    if len(trial) == len(single_rows):
                        single_rows, quote = trial, "'"
                except csv.Error:
                    pass
            has_header = _infer_header(single_rows, label)
            return AutoCsvFormat(
                encoding=encoding, delimiter=directive or ';', quote_character=quote,
                header_mode='first_row' if has_header else 'no_header',
                sampled_records=len(single_rows), columns=1,
                leading_blank=blank, sep_directive=directive is not None,
            )
        raise ValueError(
            f'{label}: Das CSV-Format konnte aus mehreren Zeilen nicht zuverlässig erkannt werden. '
            'Trennzeichen, Anführungszeichen und Kopfzeile unter Manuell festlegen'
        )
    choices.sort(key=lambda item: item[0], reverse=True)
    best_score, delimiter, quote, rows = choices[0]
    # A wrong separator with comparable consistency/width is ambiguous.
    other_separators = [item for item in choices if item[1] != delimiter and item[0][:2] == best_score[:2]]
    if other_separators:
        raise ValueError(f'{label}: Mehrdeutiges CSV-Trennzeichen. Bitte Manuell wählen')
    # No evidenced quote syntax -> default to the standard double quote.
    if not best_score[2]:
        quote = '"'
    has_header = _infer_header(rows, label)
    return AutoCsvFormat(
        encoding=encoding, delimiter=delimiter, quote_character=quote,
        header_mode='first_row' if has_header else 'no_header',
        sampled_records=len(rows), columns=len(rows[0]),
        leading_blank=blank, sep_directive=directive is not None,
    )
