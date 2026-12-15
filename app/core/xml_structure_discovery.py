"""Sample XML fields for the task editor in a supervised process."""
from __future__ import annotations

import copy
import os
import stat
from itertools import islice
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Iterator

from app.checkpoint_sources import iter_checkpoint_file_references
from app.task_catalog import STEP_TEMPLATES
from app.xml_outputs import xml_metadata_columns
from app.xml_sources import as_xml_source, read_xml_source
from app.xml_structure import MAX_XML_COLUMNS, XmlStructure, flatten_xml, flattened_row

Progress = Callable[[dict[str, Any]], None]
XML_STRUCTURE_MAX_FILES = 25


class _Reporter:
    def __init__(self, callback: Progress | None) -> None:
        self.callback = callback
        self.state: dict[str, Any] = dict(phase='start', path='', folders=0,
                                         files=0, records=0, entries=0,
                                         max_files=XML_STRUCTURE_MAX_FILES, max_records=None)

    def emit(self, phase: str, path: Any = '', **counts: Any) -> None:
        self.state.update(counts)
        self.state.update(phase=phase, path=str(path))
        if self.callback is not None:
            self.callback(dict(self.state))

    def receive(self, event: dict[str, Any]) -> None:
        event = dict(event)
        self.emit(str(event.pop('phase', 'scan')), event.pop('path', self.state['path']), **event)


def _resolve(value: Any, base: Path) -> Path:
    path = Path(str(value))
    return path if path.is_absolute() else base / path


def _hidden(path: Path, reporter: _Reporter) -> bool:
    if path.name.startswith('.'):
        return True
    reporter.emit('hidden', path)
    try:
        return bool(getattr(path.stat(), 'st_file_attributes', 0)
                    & int(getattr(stat, 'FILE_ATTRIBUTE_HIDDEN', 2)))
    except OSError:
        return False


def _folder_references(settings: dict[str, Any], base: Path,
                       reporter: _Reporter) -> Iterator[dict[str, str]]:
    raw = str(settings.get('source_directory', '') or '').strip()
    if not raw:
        return
    directory = _resolve(raw, base)
    reporter.emit('folder_stat', directory)
    if not directory.is_dir():
        return
    include_hidden = bool(settings.get('include_hidden_files', True))
    paths: set[Path] = set()

    def collect(folder: Path, names: list[str]) -> None:
        for name in names:
            path = folder / name
            reporter.emit('entry', path, entries=reporter.state['entries'] + 1)
            if not path.match('*.xml') or (not include_hidden and _hidden(path, reporter)):
                continue
            reporter.emit('xml_stat', path)
            absolute = Path(os.path.abspath(os.fspath(path)))
            if absolute.is_file():
                paths.add(absolute)

    if settings.get('recursive', True):
        reporter.emit('folder_open', directory)
        for folder, dirs, files in os.walk(directory):
            folder_path = Path(folder)
            reporter.emit('folder', folder_path, folders=reporter.state['folders'] + 1)
            if not include_hidden:
                dirs[:] = [name for name in dirs if not _hidden(folder_path / name, reporter)]
            collect(folder_path, files)
    else:
        reporter.emit('folder_open', directory, folders=1)
        with os.scandir(directory) as entries:
            for entry in entries:
                # No full folder enumeration is performed in the GUI process.
                collect(directory, [entry.name])
    # Match the editor/runtime's deterministic first-document baseline.
    for path in sorted(paths, key=lambda item: str(item).casefold()):
        yield {'kind': 'file', 'path': str(path)}


def _references(snapshot: dict[str, Any], settings: dict[str, Any], base: Path,
                reporter: _Reporter) -> Iterator[dict[str, str]]:
    selected = copy.deepcopy(snapshot.get('selected_output'))
    if selected is None:
        yield from _folder_references(settings, base, reporter)
        return
    database = str(selected.get('checkpoint_database', '') or '').strip()
    table = str(selected.get('checkpoint_table', '') or '').strip()
    upstream = snapshot.get('upstream') or {}
    refresh = isinstance(upstream, dict) and bool(upstream.get('scenario') and upstream.get('reference'))
    if not refresh:
        reporter.emit('checkpoint_stat', database)
        refresh = (bool(selected.get('checkpoint_limited', False)) or not database or not table
                   or not _resolve(database, base).is_file())
    if refresh:
        # A previous run's file list is historical even at the same scenario
        # revision. Refresh live dependencies before sampling current XML files.
        from app.core.csv_structure_discovery import _prepare_upstream
        checkpoint = _prepare_upstream(snapshot, reporter)
        selected.update(checkpoint)
        snapshot['_selected_output_checkpoint'] = checkpoint
    references = iter_checkpoint_file_references(
        str(selected.get('checkpoint_database', '')), str(selected.get('checkpoint_table', '')),
        {'.xml'}, allow_zip=True, limit=None,
        resolve_path=lambda value: _resolve(value, base), report_progress=reporter.receive,
    )
    try:
        yield from references
    finally:
        references.close()


def discover_xml_structure(snapshot: dict[str, Any], report_progress: Progress | None = None,
                           *, report_partial: Progress | None = None) -> dict[str, Any]:
    from app.zip_archive_session import scoped_zip_session
    with scoped_zip_session():
        return _discover_xml_structure(snapshot, report_progress, report_partial=report_partial)


def _discover_xml_structure(snapshot: dict[str, Any], report_progress: Progress | None = None,
                            *, report_partial: Progress | None = None) -> dict[str, Any]:
    """Read up to 25 XML documents and return a JSON-only schema and preview."""
    snapshot = copy.deepcopy(snapshot)
    reporter = _Reporter(report_progress)
    result: dict[str, Any] = dict(status='error', columns=[], discovered_xml_paths=[],
                                   xml_structure_checked=False, prefix_options=[],
                                   preview={'columns': [], 'rows': []}, errors=[], warnings=[],
                                   files=0, records=0, accepted_files=0, rejected_files=0)
    try:
        settings = {**copy.deepcopy(STEP_TEMPLATES['xml_read']), **snapshot.get('settings', {})}
        base = Path(str(snapshot.get('base_directory', '') or '.'))
        saved = settings.get('xml_structure_contract')
        try:
            structure = XmlStructure.from_contract(saved) if isinstance(saved, dict) else XmlStructure()
        except ValueError:
            structure = XmlStructure()
        saved_columns = settings.get('discovered_xml_paths', [])
        if saved_columns:
            structure.reserved_names.update(xml_metadata_columns(saved_columns, settings).values())
        first_rows: list[dict] = []
        last_partial_files = 0
        last_partial_at = 0.0

        def emit_partial(*, force: bool = False) -> None:
            nonlocal last_partial_at, last_partial_files
            files = result['files']
            if (report_partial is None or files == last_partial_files or not result['accepted_files']
                    or not 1 <= len(structure.keys) <= MAX_XML_COLUMNS * 5):
                return
            now = monotonic()
            if not force and last_partial_files and now - last_partial_at < 1.0:
                return
            partial = {key: result[key] for key in ('files', 'records', 'accepted_files', 'rejected_files')}
            partial['xml_structure_contract'] = structure.to_contract()
            if '_selected_output_checkpoint' in snapshot:
                partial['selected_output_checkpoint'] = copy.deepcopy(snapshot['_selected_output_checkpoint'])
            report_partial(partial)
            last_partial_files = files
            last_partial_at = now

        refs = _references(snapshot, settings, base, reporter)
        try:
            for ref in islice(refs, XML_STRUCTURE_MAX_FILES):
                label = (f"{ref.get('archive_path', '')}::{ref.get('member_path', '')}"
                         if ref.get('kind') == 'zip' else str(ref.get('path', '')))
                reporter.emit('xml_document', label, bytes_read=0, bytes_total=None, xml_nodes=0, work_units=0)
                accepted = False
                try:
                    source = as_xml_source(ref)
                    root = read_xml_source(source, report_progress=reporter.receive)
                    fields, repeated = flatten_xml(root, attributes=bool(settings.get('include_attributes', False)),
                                                   report_progress=reporter.receive)
                    reporter.emit('xml_schema', label)
                    reason = structure.accepts(root, fields, strict=settings.get('structure_mode') == 'strict')
                    if reason:
                        raise ValueError(f'{source.name}: {reason}')
                    structure.add(root, fields, repeated)
                    accepted = True
                    result['accepted_files'] += 1
                    if len(first_rows) < 5:
                        first_rows.append(fields)
                except Exception as exc:
                    result['errors'].append(f'{label}: {exc}')
                    result['rejected_files'] += 1
                result['files'] += 1
                result['records'] = result['accepted_files']
                reporter.emit('xml_document_done', label, files=result['files'], records=result['records'])
                if accepted:
                    emit_partial()
        finally:
            refs.close()
        if not result['files']:
            raise ValueError('Keine passenden XML-Dateien gefunden. Quelle und Dateiliste prüfen')
        # Exhausting the sample leaves the rest of the selection unverified.
        partial = result['files'] == XML_STRUCTURE_MAX_FILES
        if partial and (not result['accepted_files'] or not structure.keys):
            raise ValueError(f'In den ersten {XML_STRUCTURE_MAX_FILES} XML-Dateien wurde keine verwendbare '
                             'Spaltenstruktur gefunden. Quelle und Dateiliste prüfen')
        emit_partial(force=True)
        mode = str(settings.get('multiple_mode', 'separate') or 'separate')
        reporter.emit('xml_layout', '', work_units=len(structure.keys))
        structure.path_labels(mode=mode)
        prefix_options = structure.common_prefix_options(mode=mode)
        prefix = str(settings.get('prefix_to_remove', '') or '')
        if prefix not in prefix_options:
            prefix = ''
        layout = structure.layout(mode=mode, prefix=prefix)
        columns = layout[0]
        structure.reserved_names.update(xml_metadata_columns(columns, settings).values())
        separator_mode = str(settings.get('separator_mode', '; ') or '; ')
        separator = str(settings.get('separator_custom', '')) if separator_mode == 'custom' else separator_mode
        missing = {'empty': '', 'kein_wert': 'kein Wert', 'unbekannt': 'unbekannt',
                   'custom': str(settings.get('missing_value_custom', ''))}.get(
                       str(settings.get('missing_value_mode', 'empty')), '')
        rows = [flattened_row(fields, structure, mode=mode, prefix=prefix, separator=separator,
                              missing=missing, layout=layout) for fields in first_rows]
        result.update(status='ok', columns=columns, discovered_xml_paths=columns,
                      xml_structure_contract=structure.to_contract(), xml_structure_checked=not partial,
                      prefix_options=prefix_options, prefix_to_remove=prefix,
                      preview={'columns': columns, 'rows': [[row[column] for column in columns] for row in rows]})
        if partial:
            result.update(xml_structure_partial=True,
                          message=(f'Die XML-Struktur aus der Stichprobe von {XML_STRUCTURE_MAX_FILES} Dateien ist vorläufig. '
                                   'Weitere Spalten können hinzukommen.'))
        reporter.emit('done', '', files=result['files'], records=result['records'])
    except Exception as exc:
        result.update(status='error', message=str(exc), error={'message': str(exc)})
    for counter in ('folders', 'entries', 'max_files', 'max_records', 'bytes_read',
                    'bytes_total', 'xml_nodes', 'work_units'):
        if counter in reporter.state:
            result[counter] = reporter.state[counter]
    if '_selected_output_checkpoint' in snapshot:
        result['selected_output_checkpoint'] = snapshot['_selected_output_checkpoint']
    return result
