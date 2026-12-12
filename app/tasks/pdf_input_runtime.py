"""Input path-column routing for PDF analysis and barcode recognition."""
from __future__ import annotations

from collections.abc import Set
from pathlib import Path
from typing import Any
import pandas as pd
from ..disk_table import DiskTableRef
from ..system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD
from ..zip_pdf_source import PdfSource, pdf_source, pdf_source_suffix
from ..zip_member_identity import zip_member_reference_from_virtual


class PdfInputRuntimeMixin:
    def _pdf_sources(self, step: dict[str, Any], *, extensions: Set[str] | None = None,
                     source_label: str = "PDF-Referenzen") -> list[PdfSource]:
        """Paths from a chosen table column, a legacy ZIP listing or a folder.

        The `path_column` setting may be empty in older scenarios: in that case
        `Vollständiger Pfad` remains the default. ZIP members are *not* filesystem
        paths and are registered via their physical archive for source checks.
        """
        extensions = {".pdf"} if extensions is None else extensions
        source_input = self._input(step, "source")
        if not isinstance(source_input, (pd.DataFrame, DiskTableRef)):
            return [pdf_source(str(path)) for path in self._paths_from_input_or_settings(step, extensions)]
        if isinstance(source_input, pd.DataFrame):
            source_input = self._persist_tabular_value(source_input, "pdf_source_table")
        assert isinstance(source_input, DiskTableRef)
        self._log(f"{source_label} werden aus der Eingabetabelle übernommen; die Ordnersuche entfällt")
        settings = step.get("settings", {}) or {}
        selected = str(settings.get("path_column", "") or "").strip() or VOLLSTAENDIGER_PFAD
        columns = list(source_input.columns)
        has_archival_columns = ARCHIVPFAD in columns and PFAD_IM_ARCHIV in columns
        if selected not in columns and not (not settings.get("path_column") and has_archival_columns):
            raise ValueError(f'Pfadspalte "{selected}" fehlt in der Eingabetabelle. Spaltenauswahl prüfen')
        if selected not in columns:
            read_columns = [ARCHIVPFAD, PFAD_IM_ARCHIV]
        elif has_archival_columns and not settings.get("path_column"):
            # Original ZIP listing: verify the virtual path against the two
            # physical components without repeatedly probing the VPN/SMB path.
            read_columns = [selected, ARCHIVPFAD, PFAD_IM_ARCHIV]
        else:
            read_columns = [selected]
        sources: list[PdfSource] = []
        seen: set[str] = set()
        registered: dict[str, Path] = {}

        def archive_source(archive: str, member: str) -> PdfSource:
            archive_key = str(self._resolve(archive))
            if archive_key not in registered:
                registered[archive_key] = self._register_source_file(archive_key)
            return pdf_source("", archive=str(registered[archive_key]), member=member)

        for values in self._iter_table_rows(source_input, read_columns):
            if len(read_columns) == 2:
                archive, member = (str(value) if value is not None else "" for value in values)
                if not archive or not member or pdf_source_suffix(member) not in extensions:
                    continue
                source = archive_source(archive, member)
            else:
                raw = str(values[0]) if values[0] is not None else ""
                if not raw or pdf_source_suffix(raw) not in extensions:
                    continue
                if len(read_columns) == 3:
                    archive, member = (str(value) if value is not None else "" for value in values[1:])
                    from ..zip_pdf_source import virtual_zip_path
                    member_reference = zip_member_reference_from_virtual(archive, member, raw) if archive and member else member
                    if archive and member and raw == virtual_zip_path(archive, member_reference):
                        source = archive_source(archive, member_reference)
                        if source.path not in seen:
                            sources.append(source)
                            seen.add(source.path)
                        if self._preview_file_limit_reached(len(sources)):
                            break
                        continue
                parsed = pdf_source(raw)
                if parsed.archive:
                    source = archive_source(parsed.archive, parsed.member_reference or parsed.member)
                else:
                    source = pdf_source(str(self._register_source_file(self._resolve(parsed.path))))
            if source.path not in seen:
                sources.append(source)
                seen.add(source.path)
            if self._preview_file_limit_reached(len(sources)):
                break
        return sources

