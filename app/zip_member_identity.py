"""Stable virtual references for duplicate ZIP names, without changing names."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterator
import zipfile


_SELECTOR = re.compile(r"^__ReportFlow_ZIP_Entry_([0-9a-f]+)_([0-9a-f]{8})_([0-9]+)__/", re.IGNORECASE)


def split_zip_member_reference(reference: str) -> tuple[str, int | None, int | None]:
    value = str(reference).replace("\\", "/")
    match = _SELECTOR.match(value)
    if not match:
        return str(reference), None, None
    return value[match.end():], int(match.group(1), 16), int(match.group(2), 16)


def zip_member_name(reference: str) -> str:
    return split_zip_member_reference(reference)[0]


@dataclass
class _MemberIndex:
    infos: list[zipfile.ZipInfo]
    count: int
    names: dict[str, zipfile.ZipInfo | None]
    identities: dict[tuple[int, str, int], zipfile.ZipInfo]


def _member_index(archive: zipfile.ZipFile) -> _MemberIndex:
    cached = getattr(archive, "_reportflow_member_index", None)
    # Read-only handles keep this list stable. Also invalidate after a caller
    # appends members to a writable ZipFile used by an editor or a test.
    infos = archive.filelist
    if cached is not None and cached.infos is infos and cached.count == len(infos):
        return cached
    infos = archive.infolist()
    names: dict[str, zipfile.ZipInfo | None] = {}
    identities = {}
    for info in infos:
        names[info.filename] = None if info.filename in names else info
        identities.setdefault((info.header_offset, info.filename, info.CRC), info)
    index = _MemberIndex(infos, len(infos), names, identities)
    archive._reportflow_member_index = index
    return index


def iter_zip_member_references(archive: zipfile.ZipFile) -> Iterator[tuple[zipfile.ZipInfo, str]]:
    """Yield stable references without allocating another archive-sized list."""
    index = _member_index(archive)
    for info in index.infos:
        reference = info.filename
        if index.names[info.filename] is None or _SELECTOR.match(info.filename.replace("\\", "/")):
            salt = 0
            while True:
                reference = f"__ReportFlow_ZIP_Entry_{info.header_offset:x}_{info.CRC:08x}_{salt}__/{info.filename}"
                if reference not in index.names:
                    break
                salt += 1
        yield info, reference


def zip_member_references(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    return list(iter_zip_member_references(archive))


def select_zip_member(archive: zipfile.ZipFile, reference: str) -> zipfile.ZipInfo:
    member, offset, crc = split_zip_member_reference(reference)
    index = _member_index(archive)
    if offset is not None:
        info = index.identities.get((offset, member, crc))
        if info is not None:
            return info
        raise FileNotFoundError(f"ZIP-Eintrag nicht gefunden oder seit der Dateiauflistung geändert: {member}")
    # Selector-shaped real names are escaped by the listing too, so stale
    # selectors can never fall back to reading an unrelated literal filename.
    if reference in index.names:
        info = index.names[reference]
        if info is None:
            raise ValueError(f"Mehrere gleichnamige ZIP-Einträge: {reference}. ZIP-Dateiliste erneut lesen")
        return info
    raise KeyError(reference)


def zip_member_reference_from_virtual(archive: str, member: str, virtual_path: str = "") -> str:
    """Retain the real member column and recover identity from the virtual path."""
    normalized_archive = str(archive).replace("\\", "/").rstrip("/") + "/"
    normalized_virtual = str(virtual_path or "").replace("\\", "/")
    if normalized_virtual.startswith(normalized_archive):
        reference = normalized_virtual[len(normalized_archive):]
        if reference == str(member).replace("\\", "/"):
            return str(member)
        original, offset, _crc = split_zip_member_reference(reference)
        if offset is not None:
            if original != str(member).replace("\\", "/"):
                raise ValueError("ZIP-Dateipfad und Pfad im Archiv verweisen auf unterschiedliche Einträge")
            return reference
    return str(member)
