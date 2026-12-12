"""Shared names and schemas for the two XML import outputs."""
from __future__ import annotations
from typing import Any

from .system_columns import (
    QUELLDATEI, QUELLPFAD, ARCHIVPFAD, PFAD_IM_ARCHIV,
    service_column_aliases, service_column_name,
)

XML_REJECTED_SCHEMA = [service_column_name(name) for name in
                       ('Dateiname', 'Dateipfad', 'Archivpfad', 'Pfad im Archiv', 'Grund')]


def xml_rejected_output(settings: dict[str, Any] | None) -> str:
    return str((settings or {}).get('rejected_output', '') or '').strip()


def xml_metadata_columns(data_columns: list[str], settings: dict[str, Any]) -> dict[str, str]:
    """Return metadata-name aliases without ever overwriting a real XML tag."""
    requested = []
    if settings.get('add_source_file_column', True):
        requested.append(QUELLDATEI)
    if settings.get('add_source_path_column', True):
        requested.append(QUELLPFAD)
    if settings.get('add_archive_columns', True):
        requested.extend((ARCHIVPFAD, PFAD_IM_ARCHIV))
    return service_column_aliases(data_columns, requested)
