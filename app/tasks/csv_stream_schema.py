"""Finalize CSV column identities after a single pass over the source files.

Imported fields use temporary identities until all raw headers are known.  This
keeps late business headers separate from generated metadata and provenance.
Compatible completed tables are renamed without copying their rows. Other
projections read only the local SQLite staging table during finalization.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..columns import normalize_column_names, protect_source_column_names, source_column_references
from ..disk_table import DiskTableRef, quote_identifier
from ..provenance import INTERNAL_PROVENANCE_PREFIX, PROVENANCE_COLUMNS, provenance_logical_type_overrides
from ..system_columns import QUELLDATEI, QUELLPFAD, service_column_aliases, system_source_columns


_PREFIX = INTERNAL_PROVENANCE_PREFIX + "CSV_Stream_"


@dataclass
class _File:
    path: str
    columns: list[str] = field(default_factory=list)
    rows: int = 0


@dataclass
class _Shape:
    file_index: int
    columns: frozenset[str]
    rows: int = 0


class CsvStreamSchema:
    """Track raw headers independently of storage and public column names."""

    file_column = _PREFIX + "File"
    shape_column = _PREFIX + "Shape"
    source_file_column = _PREFIX + "Source_File"
    source_path_column = _PREFIX + "Source_Path"

    def __init__(self, runner: Any, settings: dict[str, Any]) -> None:
        self.runner = runner
        self.settings = settings
        self.raw_columns: list[str] = []
        self._raw_to_stage: dict[str, str] = {}
        self._stage_to_raw: dict[str, str] = {}
        self._files: dict[int, _File] = {}
        self._shapes: dict[int, _Shape] = {}
        self._shape_ids: dict[tuple[int, frozenset[str]], int] = {}
        self._active_file: int | None = None
        self.kept_files = 0
        self.kept_rows = 0
        self.skipped_files = 0

    @property
    def staging_columns(self) -> list[str]:
        return [self._raw_to_stage[name] for name in self.raw_columns]

    @property
    def needs_shape_tracking(self) -> bool:
        """Persist row-shape IDs only when selected missing chunks may be skipped."""
        return bool(self.settings.get("selected_columns")) and str(
            self.settings.get("missing_column_action", "error")
        ) in {"skip", "skip_file"}

    def start_file(self, index: int, path: str) -> None:
        index = int(index)
        if index in self._files:
            raise ValueError("CSV-Datei wurde im Datenstrom bereits begonnen")
        self._files[index] = _File(str(path))
        self._active_file = index

    def map_columns(self, raw_columns, settings, common_columns, source_path) -> list[str]:
        """Reader callback: assign storage identities before provenance is added."""
        if self._active_file is None:
            raise RuntimeError("CSV-Datei wurde im Datenstrom noch nicht begonnen")
        names = self.runner._normalize_csv_runtime_columns(
            normalize_column_names(raw_columns), settings, self.raw_columns, str(source_path),
        )
        self._files[self._active_file].columns = list(names)
        for name in names:
            if name not in self._raw_to_stage:
                stage = _PREFIX + f"Field_{len(self.raw_columns)}"
                self.raw_columns.append(name)
                self._raw_to_stage[name] = stage
                self._stage_to_raw[stage] = name
        return [self._raw_to_stage[name] for name in names]

    def record_chunk(self, index: int, row_count: int, columns) -> int:
        """Remember actual chunk fields before the caller fills absent columns.

        A flexible file may introduce a selected field only in a later chunk.
        Missing-column policy therefore belongs to a chunk shape, not just to
        the final union of that file's headers.
        """
        index, row_count = int(index), int(row_count)
        if index not in self._files or row_count < 0:
            raise ValueError("Ungültiger CSV-Datenblock")
        raw = frozenset(self._stage_to_raw[column] for column in columns if column in self._stage_to_raw)
        key = (index, raw)
        shape_id = self._shape_ids.get(key)
        if shape_id is None:
            shape_id = len(self._shapes) + 1
            self._shape_ids[key] = shape_id
            self._shapes[shape_id] = _Shape(index, raw)
        self._shapes[shape_id].rows += row_count
        return shape_id

    def finish_file(self, index: int, row_count: int) -> None:
        self._files[int(index)].rows = max(0, int(row_count))
        self._active_file = None

    def preview_accepted_rows(self) -> int:
        """Estimate the consumed preview budget using already recorded headers.

        Skipped chunks did not consume the old loader's accepted-row budget.
        The final complete-header validation remains in ``finalize``; this
        query emits no warnings and changes neither settings nor final counts.
        """
        total = sum(shape.rows for shape in self._shapes.values())
        if str(self.settings.get("missing_column_action", "error")) not in {"skip", "skip_file"}:
            return total
        selected = source_column_references(self.settings.get("selected_columns", []) or [], self.raw_columns)
        if not selected:
            return total
        public_by_raw = dict(zip(self.raw_columns, protect_source_column_names(self.raw_columns)))
        wanted = set(selected)
        return sum(shape.rows for shape in self._shapes.values()
                   if wanted.issubset({public_by_raw[name] for name in shape.columns}))

    def _public_schema(self) -> tuple[dict[str, str], list[str], list[str], dict[str, str]]:
        settings = self.settings
        public = protect_source_column_names(self.raw_columns)
        public_by_raw = dict(zip(self.raw_columns, public))
        stored = set(settings.get("discovered_columns", []) or [])
        selected_stored = set(settings.get("selected_columns", []) or [])
        for raw, name in public_by_raw.items():
            previous = protect_source_column_names([raw])[0]
            if (raw != previous and name != previous and previous in selected_stored
                    and previous in stored and raw not in stored and name not in stored):
                raise ValueError("CSV-Quellspalten kollidieren mit einem zuvor ermittelten Spaltennamen. "
                                 "Spaltenstruktur erneut ermitteln und Spaltenauswahl prüfen")
        settings["_source_column_context"] = list(self.raw_columns)
        selected = source_column_references(settings.get("selected_columns", []) or [], self.raw_columns)
        discovered = source_column_references(settings.get("discovered_columns", []) or [], self.raw_columns)
        if len(selected) != len(set(selected)):
            raise ValueError("CSV-Spaltenauswahl enthält doppelte Spaltennamen")
        output = list(selected or public)
        if selected and settings.get("include_new_columns", False) and discovered:
            output.extend(name for name in public if name not in discovered and name not in selected)
        reserved = [*(settings.get("discovered_columns", []) or []),
                    *(settings.get("selected_columns", []) or []), *self.raw_columns, *public]
        services = service_column_aliases(reserved, system_source_columns(settings))
        return public_by_raw, selected, output, services

    def finalize(self, store, staging_table: str, label: str, *, allow_adopt: bool = False) -> DiskTableRef:
        """Project and name the completed local data without opening any CSV."""
        self.runner._check_cancelled()
        public_by_raw, selected, output, services = self._public_schema()
        raw_by_public = {public: raw for raw, public in public_by_raw.items()}
        bad_shapes: set[int] = set()
        warned_files: set[int] = set()
        action = str(self.settings.get("missing_column_action", "error"))
        for shape_id, shape in self._shapes.items():
            if not shape.rows:
                continue
            available = {public_by_raw[raw] for raw in shape.columns}
            missing = [name for name in selected if name not in available]
            if not missing:
                continue
            source_name = Path(self._files[shape.file_index].path).name
            if action in {"skip", "skip_file"}:
                bad_shapes.add(shape_id)
                if shape.file_index not in warned_files:
                    self.runner._warn(f"Datei übersprungen. In {source_name} fehlen Spalten: {', '.join(missing)}")
                    warned_files.add(shape.file_index)
            elif action != "fill":
                raise KeyError(f"In {source_name} fehlen Spalten: {', '.join(missing)}")
        self.kept_rows = sum(shape.rows for key, shape in self._shapes.items() if key not in bad_shapes)
        self.kept_files = len({shape.file_index for key, shape in self._shapes.items()
                               if key not in bad_shapes and shape.rows})
        self.skipped_files = len(warned_files)
        if bad_shapes and not self.kept_rows:
            raise ValueError("Nach der Strukturprüfung sind keine CSV-Dateien übrig. CSV-Struktur und Einstellungen prüfen")

        source = store.ref(staging_table)
        physical = set(source.physical_columns)
        expressions: list[str] = []
        direct_physical: list[str | None] = []
        logical: list[str] = []
        parameters: list[Any] = []
        types: dict[str, str] = {}
        fill = self.runner._missing_value_fill(self.settings)
        for ordinal, name in enumerate(output):
            raw = raw_by_public.get(name)
            stage = self._raw_to_stage.get(raw) if raw is not None else None
            if stage is not None and stage in source.columns and source.physical_column(stage) in physical:
                expressions.append(f"COALESCE({quote_identifier(source.physical_column(stage))}, ?)")
                direct_physical.append(source.physical_column(stage))
            else:
                expressions.append(f"? AS {quote_identifier(_PREFIX + 'Missing_' + str(ordinal))}")
                direct_physical.append(None)
            parameters.append(fill)
            logical.append(name)
            types[name] = "text"
        for name in PROVENANCE_COLUMNS:
            if name in source.columns:
                expressions.append(quote_identifier(source.physical_column(name)))
                direct_physical.append(source.physical_column(name))
                logical.append(name)
        types.update(provenance_logical_type_overrides(logical))
        for requested, stage in ((QUELLDATEI, self.source_file_column), (QUELLPFAD, self.source_path_column)):
            if requested in services:
                if stage not in source.columns:
                    raise ValueError("CSV-Herkunftsdaten fehlen im Datenstrom")
                expressions.append(quote_identifier(source.physical_column(stage)))
                direct_physical.append(source.physical_column(stage))
                logical.append(services[requested])
                types[services[requested]] = "text"
        if not expressions:
            raise ValueError("CSV-Datenstrom enthält keine Spalten")
        sql = "SELECT " + ", ".join(expressions) + " FROM " + quote_identifier(staging_table)
        if bad_shapes:
            if self.shape_column not in source.columns:
                raise ValueError("CSV-Datenblock-Zuordnung fehlt im Zwischenspeicher")
            sql += (" WHERE " + quote_identifier(source.physical_column(self.shape_column))
                    + " NOT IN (" + ",".join(str(value) for value in sorted(bad_shapes)) + ")")
        sql += " ORDER BY rowid"
        # The stream writer explicitly guarantees filled source text cells.
        # Adopt only the complete physical schema in its existing order: a
        # subset, late field, synthetic missing column or filtered shape still
        # needs the normal local projection. Rowids remain native table rowids.
        if allow_adopt and not bad_shapes and direct_physical == list(source.physical_columns):
            result = store.adopt_table(source, label, logical_types=types,
                                       logical_columns=logical, check_cancelled=self.runner._check_cancelled)
        else:
            result = store.create_as_select(label, sql, tuple(parameters), logical_types=types,
                                            logical_columns=logical, check_cancelled=self.runner._check_cancelled)
        try:
            self.runner._check_cancelled()
        except BaseException:
            store.drop(result.table_name)
            raise
        if result.row_count != self.kept_rows:
            store.drop(result.table_name)
            raise ValueError("CSV-Datenblock-Zählung stimmt nicht mit dem Zwischenspeicher überein")
        return result
