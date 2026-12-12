"""CSV source profiles shared by the single-file and multi-file loaders."""
from __future__ import annotations

import csv
import io
import zipfile
from contextlib import contextmanager
from pathlib import Path

from typing import Any

from ..columns import normalize_column_names, protect_source_column_names, source_column_references
from ..core.csv_header_modes import normalize_csv_header_mode
from ..io_diagnostics import csv_read_error, file_access_error
from ..system_columns import service_column_aliases, system_source_columns

from ..text_encoding import DEFAULT_TEXT_ENCODING, decode_text_bytes, decode_text_bytes_strict
from ..csv_auto_format import CSV_AUTO_SAMPLE_BYTES, csv_format_mode, detect_auto_csv_format
from ..zip_member_identity import select_zip_member, zip_member_name
from ..zip_archive_session import open_zip_archive


class _PrefixReplay(io.RawIOBase):
    """Replay a bounded sample, then continue its original non-seekable source.

    The caller owns the source handle. Closing a parser closes this wrapper;
    the outer source context closes the actual file or ZIP member.
    """

    def __init__(self, prefix: bytes, source: Any) -> None:
        super().__init__()
        self._prefix = memoryview(prefix)
        self._position = 0
        self._source = source

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def readinto(self, buffer: Any) -> int:
        self._checkClosed()
        if not len(buffer):
            return 0
        remaining = len(self._prefix) - self._position
        if remaining:
            size = min(len(buffer), remaining)
            buffer[:size] = self._prefix[self._position:self._position + size]
            self._position += size
            return size
        data = self._source.read(len(buffer))
        if not data:
            return 0
        buffer[:len(data)] = data
        return len(data)


class CsvReferenceProfileMixin:
    @contextmanager
    def _open_reference_binary(self, reference: dict[str, str]):
        source = str(reference.get('path') or f"{reference.get('archive_path', '')}::{reference.get('member_path', '')}")
        self.current_source_label = source
        try:
            with self._open_csv_reference_binary(reference) as result:
                yield result
        except PermissionError as exc:
            raise file_access_error(source) from exc
        except UnicodeDecodeError as exc:
            raise csv_read_error(exc, source, exc.encoding) from exc

    @contextmanager
    def _open_csv_reference_binary(self, reference: dict[str, str]):
        session = getattr(self, '_csv_single_pass_network', None)
        if session is not None and session.handles(reference):
            with session.open_reference(reference) as result:
                yield result
            return
        if reference['kind'] == 'file':
            path = self._register_source_file(reference['path'])
            handle = path.open('rb')
            try:
                yield (handle, path.name, str(path))
            finally:
                handle.close()
            return
        archive_path = self._register_source_file(reference['archive_path'])
        member_path = reference['member_path']
        with open_zip_archive(archive_path) as archive:
            with archive.open(select_zip_member(archive, member_path), 'r') as member:
                yield (member, Path(zip_member_name(member_path)).name, f'{archive_path}::{member_path}')

    def _csv_reference_profile(self, reference: dict[str, str], settings: dict[str, Any]) -> dict[str, Any]:
        source = str(reference.get('path') or f"{reference.get('archive_path', '')}::{reference.get('member_path', '')}")
        self.current_source_label = source
        try:
            return self._read_csv_reference_profile(reference, settings)
        except (UnicodeDecodeError, csv.Error) as exc:
            encoding = (exc.encoding if isinstance(exc, UnicodeDecodeError) else
                        self._normalize_encoding(settings.get('encoding', DEFAULT_TEXT_ENCODING)))
            raise csv_read_error(exc, source, encoding) from exc

    def _read_csv_reference_profile(self, reference: dict[str, str], settings: dict[str, Any]) -> dict[str, Any]:
        normalize_csv_header_mode(settings.get('header_mode', 'each_file'))
        with self._open_reference_binary(reference) as (sample_handle, source_name, source_path):
            sample = sample_handle.read(CSV_AUTO_SAMPLE_BYTES + 1)
        return self._csv_profile_from_sample(sample, settings, source_name, source_path)

    def _csv_profile_from_sample(self, sample: bytes, settings: dict[str, Any],
                                 source_name: str, source_path: str) -> dict[str, Any]:
        """Resolve the existing format contract from already-read source bytes."""
        header_mode = normalize_csv_header_mode(settings.get('header_mode', 'each_file'))
        requested_encoding = self._normalize_encoding(settings.get('encoding', DEFAULT_TEXT_ENCODING))
        configured_delimiter = self._normalize_delimiter(settings.get('delimiter', ';'))
        mode = csv_format_mode(settings)
        truncated = len(sample) > CSV_AUTO_SAMPLE_BYTES
        if mode == 'automatic':
            detected = detect_auto_csv_format(
                sample[:CSV_AUTO_SAMPLE_BYTES], source_path, truncated=truncated
            )
            return {
                'requested_encoding': requested_encoding,
                'detected_encoding': detected.encoding,
                'source_name': source_name,
                'source_path': source_path,
                'leading_blank': detected.leading_blank,
                'delimiter': detected.delimiter,
                'quote_character': detected.quote_character,
                'header_mode': ('each_file' if detected.header_mode == 'first_row' else 'no_header'),
                'sep_directive': detected.sep_directive,
                'format_mode': mode,
                'sampled_records': detected.sampled_records,
            }

        # An explicitly manual format must NOT be re-detected, including an
        # Excel sep= directive. Legacy tasks retain their previous sep= behavior.
        usable_sample = sample[:CSV_AUTO_SAMPLE_BYTES] if truncated else sample
        if 'csv_format_mode' in settings:
            # A bounded sample can end inside a UTF character. A strict
            # incremental decoder postpones only that unfinished tail; genuine
            # invalid bytes still fail, and the full file is decoded strictly.
            sample_text, detected_encoding = decode_text_bytes_strict(
                usable_sample, requested_encoding, source_path, allow_incomplete_tail=truncated,
            )
            sample_text = sample_text.replace('\x00', '').lstrip('\ufeff')
        else:
            sample_text, detected_encoding = decode_text_bytes(
                usable_sample, requested_encoding, source_path, allow_incomplete_tail=truncated,
            )
            sample_text = sample_text.replace('\x00', '').lstrip('\ufeff')
        sample_lines = sample_text.splitlines()
        leading_blank = 0
        while leading_blank < len(sample_lines) and not sample_lines[leading_blank].strip():
            leading_blank += 1
        delimiter = configured_delimiter
        sep_directive = False
        if leading_blank < len(sample_lines):
            first = sample_lines[leading_blank].strip()
            if first.lower().startswith('sep=') and len(first) == 5:
                if 'csv_format_mode' not in settings:
                    delimiter = first[4:5]
                sep_directive = True
        return {
            'requested_encoding': requested_encoding,
            'detected_encoding': detected_encoding,
            'source_name': source_name,
            'source_path': source_path,
            'leading_blank': leading_blank,
            'delimiter': delimiter,
            'quote_character': str(settings.get('quote_character', '"') or ''),
            'header_mode': header_mode,
            'sep_directive': sep_directive,
            'format_mode': mode,
        }

    @contextmanager
    def _stream_csv_reference_chunks(
        self, reference: dict[str, str], settings: dict[str, Any], index: int,
        common_columns: list[str] | None = None, row_limit: int | None = None,
        *, column_normalizer: Any = None,
    ):
        """Profile and parse one source through the same binary handle.

        The sample is bounded and replayed from memory. No network seek,
        reopening or temporary CSV copy is needed, including automatic mode.
        """
        normalize_csv_header_mode(settings.get('header_mode', 'each_file'))
        with self._open_reference_binary(reference) as (binary, source_name, source_path):
            self._check_cancelled()
            sample = binary.read(CSV_AUTO_SAMPLE_BYTES + 1)
            self._check_cancelled()
            try:
                profile = self._csv_profile_from_sample(sample, settings, source_name, source_path)
            except csv.Error as exc:
                encoding = self._normalize_encoding(settings.get('encoding', DEFAULT_TEXT_ENCODING))
                raise csv_read_error(exc, source_path, encoding) from exc
            replay = io.BufferedReader(_PrefixReplay(sample, binary))
            raw_columns_holder: list[str] = []
            chunks = None
            try:
                chunks, source_name, source_path, columns_holder = self._iter_csv_reference_chunks(
                    reference, settings, index, common_columns, row_limit, profile,
                    binary=replay, column_normalizer=column_normalizer,
                    raw_columns_holder=raw_columns_holder,
                )
                yield chunks, source_name, source_path, columns_holder, raw_columns_holder
            finally:
                try:
                    if chunks is not None:
                        chunks.close()
                finally:
                    replay.close()

    def _csv_metadata_aliases(self, references, settings, profiles=None, output_columns=None):
        """Reserve all source headers before any chunk can create service columns."""
        normalize_csv_header_mode(settings.get('header_mode', 'each_file'))
        requested = system_source_columns(settings)
        reserved = list(settings.get('discovered_columns', []) or [])
        reserved.extend(settings.get('selected_columns', []) or [])
        source_columns = []
        common = None
        for index, reference in enumerate(references):
            self._check_cancelled()
            profile = (profiles[index] if profiles is not None
                       else self._csv_reference_profile(reference, settings))
            mode = normalize_csv_header_mode(profile['header_mode'])
            with self._open_reference_binary(reference) as (binary, _name, _path):
                text = io.TextIOWrapper(binary, encoding=str(profile['detected_encoding']),
                                        errors='strict', newline='')
                kwargs = {'delimiter': str(profile['delimiter'])}
                quote = str(profile['quote_character'])
                kwargs.update({'quotechar': quote} if quote else {'quoting': csv.QUOTE_NONE})
                reader = csv.reader(text, **kwargs)
                skip = int(profile['leading_blank']) + bool(profile['sep_directive'])
                skip += max(0, int(settings.get('skip_rows', 0) or 0))
                row = []
                for record in reader:
                    self._check_cancelled()
                    if skip:
                        skip -= 1
                    elif record:
                        row = record
                        break
                if mode == 'each_file':
                    raw = row
                else:
                    custom = [] if profile.get('format_mode') == 'automatic' else settings.get('custom_columns', [])
                    raw = custom or [''] * len(row)
                columns = self._normalize_csv_runtime_columns(
                    normalize_column_names(raw), settings, common, str(profile['source_path']))
                if common is None:
                    common = columns
                reserved.extend(columns)
                source_columns.extend(column for column in columns if column not in source_columns)
        settings['_source_column_context'] = source_columns
        public_columns = protect_source_column_names(source_columns)
        if output_columns is not None:
            stored = set(settings.get('discovered_columns', []) or [])
            selected_stored = set(settings.get('selected_columns', []) or [])
            for raw, public in zip(source_columns, public_columns):
                previous = protect_source_column_names([raw])[0]
                if (raw != previous and public != previous and previous in selected_stored
                        and previous in stored and raw not in stored and public not in stored):
                    raise ValueError('CSV-Quellspalten kollidieren mit einem zuvor ermittelten Spaltennamen. Spaltenstruktur erneut ermitteln und Spaltenauswahl prüfen')
            selected = source_column_references(settings.get('selected_columns', []) or [], source_columns)
            discovered = source_column_references(settings.get('discovered_columns', []) or [], source_columns)
            output_columns[:] = selected or public_columns
            if selected and settings.get('include_new_columns', False) and discovered:
                output_columns.extend(column for column in public_columns if column not in discovered and column not in selected)
        return service_column_aliases([*reserved, *public_columns], requested)

    @staticmethod
    def _missing_value_fill(settings: dict[str, Any]) -> str:
        mode = str(settings.get('missing_value_mode', 'empty'))
        if mode == 'kein_wert':
            return 'kein Wert'
        if mode == 'unbekannt':
            return 'unbekannt'
        if mode == 'custom':
            return str(settings.get('missing_value_custom', ''))
        return ''
