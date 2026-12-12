"""Safe XML inputs: disk files and individual ZIP members, without extraction."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree as ET
import zipfile

from .zip_pdf_source import pdf_source, virtual_zip_path
from .zip_member_identity import select_zip_member
from .zip_archive_session import open_zip_archive

# Independent per-member limits; decompression bombs must not exhaust RAM.
MAX_XML_BYTES = 64 * 1024 * 1024
MAX_XML_EXPANSION_RATIO = 500


@dataclass(frozen=True)
class XmlSource:
    path: str
    archive: str = ''
    member: str = ''
    member_reference: str = ''

    @property
    def name(self) -> str:
        return self.member.rsplit('/', 1)[-1] if self.member else Path(self.path).name

    @property
    def label(self) -> str:
        return f'{self.archive}::{self.member_reference or self.member}' if self.archive else self.path


def xml_source(value: str | Path, *, archive: str = '', member: str = '') -> XmlSource:
    # ZIP virtual references use the same verified syntax as the PDF pipeline.
    ref = pdf_source(str(value), archive=archive, member=member)
    source = XmlSource(ref.path, ref.archive, ref.member, ref.member_reference)
    if not source.name.lower().endswith('.xml'):
        raise ValueError(f"Kein XML-Dokument: {source.label}")
    return source


def _read_tree(handle: Any, source: XmlSource, size: int,
               report: Callable[[dict[str, Any]], None] | None) -> ET.Element:
    if report is None:
        return ET.parse(handle).getroot()

    class Reader:
        total = 0

        def read(self, count: int = -1) -> bytes:
            report({'phase': 'read_xml', 'path': source.label,
                    'bytes_read': self.total, 'bytes_total': size})
            data = handle.read(count)
            self.total += len(data)
            report({'phase': 'parse_xml', 'path': source.label,
                    'bytes_read': self.total, 'bytes_total': size})
            return data

    reader = Reader()
    nodes = 0
    parser = ET.iterparse(reader, events=('end',))
    for _event, _element in parser:
        nodes += 1
        if nodes == 1 or nodes % 256 == 0:
            report({'phase': 'parse_xml', 'path': source.label, 'xml_nodes': nodes,
                    'bytes_read': reader.total, 'bytes_total': size})
    report({'phase': 'parse_xml', 'path': source.label, 'xml_nodes': nodes,
            'bytes_read': reader.total, 'bytes_total': size})
    return parser.root


def read_xml_source(source: XmlSource, *,
                    report_progress: Callable[[dict[str, Any]], None] | None = None) -> ET.Element:
    def report(phase: str) -> None:
        if report_progress is not None:
            report_progress({'phase': phase, 'path': source.label})

    if not source.archive:
        file = Path(source.path)
        report('xml_stat')
        size = file.stat().st_size
        if size > MAX_XML_BYTES:
            raise ValueError(f"XML-Datei ist größer als {MAX_XML_BYTES // (1024 * 1024)} MiB: {source.label}")
        report('xml_open')
        with file.open('rb') as handle:
            return _read_tree(handle, source, size, report_progress)
    report('archive_open')
    with open_zip_archive(source.archive) as archive:
        report('member_select')
        info = select_zip_member(archive, source.member_reference or source.member)
        if info.is_dir():
            raise ValueError(f"XML-Eintrag ist ein Verzeichnis: {source.label}")
        if info.file_size > MAX_XML_BYTES:
            raise ValueError(f"XML im ZIP ist größer als {MAX_XML_BYTES // (1024 * 1024)} MiB: {source.label}")
        if info.file_size > MAX_XML_EXPANSION_RATIO * max(1, info.compress_size) and info.file_size > 1024 * 1024:
            raise ValueError(f"Verdächtige ZIP-Kompression: {source.label}")
        report('member_open')
        with archive.open(info, 'r') as handle:
            return _read_tree(handle, source, info.file_size, report_progress)


def as_xml_source(reference: dict[str, str]) -> XmlSource:
    if reference.get('kind') == 'zip':
        return xml_source(virtual_zip_path(reference['archive_path'], reference['member_path']),
                          archive=reference['archive_path'], member=reference['member_path'])
    return xml_source(reference['path'])
