from __future__ import annotations

import time
from typing import Any

import pandas as pd

from ..disk_table import DiskTableRef
from ..provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_PATH
from ..system_columns import (ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD,
                             QUELLDATEI, QUELLPFAD, find_column)
from ..provenance import PROVENANCE_ARCHIVE_PATH, PROVENANCE_ARCHIVE_MEMBER
from ..xml_outputs import XML_REJECTED_SCHEMA, xml_rejected_output, xml_metadata_columns
from ..xml_sources import XmlSource, xml_source, read_xml_source
from ..xml_structure import XmlStructure, flatten_xml, flattened_row
from ..core.execution import ScenarioCancelled, StepOutcome
from ..zip_member_identity import zip_member_reference_from_virtual
from ..zip_archive_session import scoped_zip_session
from .xml_staging import staged_xml_rows


class XmlTaskRuntimeMixin:
    def _xml_sources(self, step: dict[str, Any]) -> list[XmlSource]:
        """Obtain XML references from folder, path list, or ZIP-content table."""
        source = self._input(step, "source")
        references: list[XmlSource] = []
        if isinstance(source, (pd.DataFrame, DiskTableRef)):
            columns = self._table_columns(source)
            physical = find_column(columns, VOLLSTAENDIGER_PFAD)
            archive = find_column(columns, ARCHIVPFAD)
            member = find_column(columns, PFAD_IM_ARCHIV)
            if not physical and not (archive and member):
                raise ValueError("Dateiliste muss 'Vollständiger Pfad' oder 'Archivpfad'/'Pfad im Archiv' enthalten")
            # A custom file-list table may contain both disk paths and ZIP
            # entries. Prefer an explicit ZIP pair only for populated rows.
            requested = [column for column in (physical, archive, member) if column]
            if isinstance(source, pd.DataFrame):
                source = self._persist_tabular_value(source, "xml_sources")
            for values in self._iter_table_rows(source, requested):
                self._check_cancelled()
                # Paths and ZIP member names are identities, not padded labels.
                record = {column: '' if value is None else str(value) for column, value in zip(requested, values)}
                archive_name = record.get(archive, '') if archive else ''
                member_name = record.get(member, '') if member else ''
                path = record.get(physical, '') if physical else ''
                if archive_name and member_name and member_name.lower().endswith('.xml'):
                    member_reference = zip_member_reference_from_virtual(archive_name, member_name, path)
                    references.append(xml_source('', archive=str(self._resolve(archive_name)), member=member_reference))
                elif path and path.lower().endswith('.xml'):
                    references.append(xml_source(str(self._resolve(path))))
                if self._preview_file_limit_reached(len(references)):
                    break
        else:
            # The first document is the strict-mode reference, so folder
            # enumeration must not depend on os.walk filesystem ordering.
            for path in sorted(self._paths_from_input_or_settings(step, {'.xml'}),
                               key=lambda item: str(item).casefold()):
                self._check_cancelled()
                references.append(xml_source(path))
        # Only exact same physical file or ZIP member may be deduplicated.
        return list(dict.fromkeys(references))

    def _xml_read(self, step: dict[str, Any]) -> StepOutcome:
        outcome = None
        try:
            with scoped_zip_session():
                outcome = self._xml_read_single_pass(step)
            self._check_cancelled()
            return outcome
        except BaseException:
            # A cached archive can also fail while closing. No task output is
            # published until both the spool and the owning ZIP scope close.
            if outcome is not None:
                for value in [outcome.value, *outcome.extras.values()]:
                    if isinstance(value, DiskTableRef):
                        self._store().drop(value.table_name)
            raise

    def _xml_read_single_pass(self, step: dict[str, Any]) -> StepOutcome:
        settings = step.get('settings', {}) or {}
        sources = self._xml_sources(step)
        if not sources:
            raise FileNotFoundError('Keine XML-Dateien gefunden. XML-Quelle prüfen')
        strict = str(settings.get('structure_mode', 'strict')) == 'strict'
        mode = str(settings.get('multiple_mode', 'separate'))
        prefix = str(settings.get('prefix_to_remove', '') or '').strip()
        attributes = bool(settings.get('include_attributes', False))
        missing = str(settings.get('missing_value', ''))
        separator_mode = str(settings.get('separator_mode', '; '))
        separator = str(settings.get('separator_custom', '')) if separator_mode == 'custom' else separator_mode
        if mode == 'join' and not separator:
            raise ValueError('XML-Trennzeichen darf nicht leer sein')

        contract = settings.get('xml_structure_contract')
        baseline = XmlStructure.from_contract(contract) if contract is not None else None
        if settings.get('xml_structure_partial') is True and (baseline is None or not baseline.keys):
            raise ValueError('Die unvollständige XML-Struktur enthält keine gespeicherten Felder. XML-Struktur erneut ermitteln')
        # Retain the editor's qualified fields and repetition indices when
        # optional elements are missing in this run. The fresh discovery pass
        # still adds every new field and occurrence from the current sources.
        structure = XmlStructure.from_contract(contract) if baseline is not None else XmlStructure()
        store = self._store()
        outputs: list[str] = []
        published = False
        try:
            with staged_xml_rows(store) as stage:
                def reject(source: XmlSource, reason: str) -> None:
                    stage.append(source, reason=reason)
                    self._warn(f'XML-Datei ausgeschlossen: {source.label}: {reason}')

                last_update = time.monotonic()

                def check_progress(_state) -> None:
                    nonlocal last_update
                    self._check_cancelled()
                    now = time.monotonic()
                    if now - last_update >= 5.0:
                        self._report_task_progress(pos - 1, len(sources),
                            f'Einlesen der XML-Datei: {pos}/{len(sources)}; Datei: {source.label}; Datensätze: {stage.accepted}')
                        last_update = now

                self._log(f'XML-Dateien werden in einem Durchgang gelesen und gespeichert: {len(sources)}')
                for pos, source in enumerate(sources, start=1):
                    self._check_cancelled()
                    self.current_source_label = source.label
                    self._report_task_progress(pos - 1, len(sources),
                        f'Öffnen der XML-Datei: {pos}/{len(sources)}; Datei: {source.label}; Datensätze: {stage.accepted}')
                    try:
                        self._register_source_file(source.archive or source.path)
                        root = read_xml_source(source, report_progress=check_progress)
                        values, repeated = flatten_xml(root, attributes=attributes,
                                                       report_progress=check_progress)
                        reason = structure.accepts(root, values, strict=strict)
                        if not reason:
                            structure.add(root, values, repeated)
                    except ScenarioCancelled:
                        raise
                    except Exception as exc:
                        reject(source, str(exc))
                    else:
                        if reason:
                            reject(source, reason)
                        else:
                            # Qualified paths are independent of the final labels.
                            # A late repeated field can therefore rename columns
                            # without reopening any previously read document.
                            stage.append(source, values)
                    self._report_task_progress(pos, len(sources),
                        f'XML-Dateien gelesen und gespeichert: {pos}/{len(sources)}; Datensätze: {stage.accepted}')
                self._check_cancelled()
                stage.flush()
                layout = structure.layout(mode=mode, prefix=prefix)
                column_names, _ = layout
                if not stage.accepted:
                    # All-invalid sources still expose the promised empty schema
                    # and a usable rejected-file output.
                    column_names = [str(name) for name in settings.get('discovered_xml_paths', [])
                                    if str(name).strip()]
                aliases = xml_metadata_columns(column_names, settings)
                if stage.accepted:
                    self._xml_validate_saved_columns(settings, baseline, layout, aliases, mode, prefix)
                info = list(aliases.values())
                internal = [PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_PATH,
                            PROVENANCE_ARCHIVE_PATH, PROVENANCE_ARCHIVE_MEMBER]
                all_columns = [*column_names, *info,
                               *(name for name in internal if name not in column_names and name not in info)]
                types = {name: 'text' for name in all_columns}
                table = store.new_name(str(step.get('output') or 'xml_data'))
                outputs.append(table)
                batch: list[dict[str, Any]] = []
                created = False
                success = 0
                for pos, (source, values) in enumerate(stage.rows(accepted=True), start=1):
                    self._check_cancelled()
                    self.current_source_label = source.label
                    try:
                        row = flattened_row(values, structure, mode=mode, prefix=prefix,
                                            separator=separator, missing=missing, layout=layout)
                        row[PROVENANCE_SOURCE_FILE] = source.name
                        row[PROVENANCE_SOURCE_PATH] = source.label
                        row[PROVENANCE_ARCHIVE_PATH] = source.archive
                        row[PROVENANCE_ARCHIVE_MEMBER] = source.member
                        for role, value in ((QUELLDATEI, source.name), (QUELLPFAD, source.label),
                                            (ARCHIVPFAD, source.archive), (PFAD_IM_ARCHIV, source.member)):
                            if role in aliases:
                                row[aliases[role]] = value
                        batch.append(row)
                        success += 1
                    except ScenarioCancelled:
                        raise
                    except Exception as exc:
                        reject(source, str(exc))
                        stage.flush()
                    if len(batch) >= self.chunk_size:
                        self._check_cancelled()
                        store.append_frame(table, pd.DataFrame(batch, columns=all_columns),
                                           create=not created, logical_types=types)
                        created, batch = True, []
                    if self._is_progress_checkpoint(pos, stage.accepted):
                        self._report_task_progress(pos, stage.accepted,
                            f'Erstellen der XML-Ergebnistabelle: {pos}/{stage.accepted}')
                    if self._preview_limit_reached(success):
                        break
                self._check_cancelled()
                if batch or not created:
                    store.append_frame(table, pd.DataFrame(batch, columns=all_columns),
                                       create=not created, logical_types=types)
                primary = store.ref(table)
                extra: dict[str, DiskTableRef] = {}
                rejected_name = xml_rejected_output(settings)
                if rejected_name and rejected_name != '__AUTO__':
                    rejected_table = store.new_name(rejected_name)
                    outputs.append(rejected_table)
                    created, batch = False, []
                    for source, reason in stage.rows(accepted=False):
                        self._check_cancelled()
                        batch.append(dict(zip(XML_REJECTED_SCHEMA, (
                            source.name, source.label, source.archive, source.member, reason))))
                        if len(batch) >= self.chunk_size:
                            store.append_frame(rejected_table, pd.DataFrame(batch, columns=XML_REJECTED_SCHEMA),
                                create=not created, logical_types={key: 'text' for key in XML_REJECTED_SCHEMA})
                            created, batch = True, []
                    self._check_cancelled()
                    if batch or not created:
                        store.append_frame(rejected_table, pd.DataFrame(batch, columns=XML_REJECTED_SCHEMA),
                            create=not created, logical_types={key: 'text' for key in XML_REJECTED_SCHEMA})
                    extra[rejected_name] = store.ref(rejected_table)
                self._check_cancelled()
                self._log(f'XML-Daten: {success} Dateien, {len(column_names)} Strukturspalten; abgewiesen: {stage.rejected}')
                outcome = StepOutcome(primary, extras=extra)
            self._check_cancelled()
            published = True
            return outcome
        finally:
            if not published:
                for table in outputs:
                    store.drop(table)

    @staticmethod
    def _xml_validate_saved_columns(
        settings: dict[str, Any], baseline: XmlStructure | None,
        layout: tuple[list[str], dict], aliases: dict[str, str], mode: str, prefix: str,
    ) -> None:
        """Stop in the XML task before an existing column can change meaning.

        In particular, Value -> Value[0] must not reach an Excel export whose
        intentionally permissive missing-column setting would omit Value.
        Metadata aliases are part of the same contract: a later XML tag named
        Quelldatei must not replace the previously selected source-file column.
        """
        expected = [str(name) for name in settings.get('discovered_xml_paths', []) if str(name)]
        if baseline is None and not expected:
            return
        columns, mapping = layout
        changed: set[str] = set()
        if baseline is not None:
            saved_columns, saved_mapping = baseline.layout(mode=mode, prefix=prefix)
            changed.update(name for key, name in saved_mapping.items() if mapping.get(key) != name)
            # A saved label list and its qualified snapshot must agree. This
            # also catches incomplete/manual edits of scenario settings.
            changed.update(set(expected).symmetric_difference(saved_columns))
            expected = saved_columns
        else:
            changed.update(set(expected).difference(columns))
        if settings.get('xml_structure_partial') is True:
            # A partial discovery can grow while preserving every saved field.
            changed.update(set(expected).difference(columns))
        else:
            # New columns require a refresh after a complete discovery.
            changed.update(set(columns).difference(expected))
        saved_aliases = xml_metadata_columns(expected, settings)
        changed.update(name for role, name in saved_aliases.items() if aliases.get(role) != name)
        if changed:
            labels = ', '.join(sorted(changed)[:6])
            if len(changed) > 6:
                labels += f' (+{len(changed) - 6})'
            raise ValueError(
                f'XML-Struktur hat sich geändert. Betroffene Spalten: {labels}. '
                'XML-Aufgabe öffnen und die Struktur erneut ermitteln. '
                'Danach die Spaltenauswahl der nachfolgenden Aufgaben prüfen'
            )
