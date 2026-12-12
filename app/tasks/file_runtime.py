from __future__ import annotations

import os
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import pandas as pd

from ..core.execution import StepOutcome
from ..core.diagnostics import log_ignored_exception
from ..disk_table import DiskTableRef
from ..file_owner import BoundedOwnerResolver, ListingOwnerReader
from ..zip_pdf_source import virtual_zip_path
from ..zip_member_identity import iter_zip_member_references
from ..source_exclusions import ExclusionReport, SourceExclusionMatcher
from ..system_columns import (
    ARCHIVNAME, ARCHIVPFAD, BESITZER, DATEIENDUNG, DATEIGROESSE_BYTES, DATEINAME,
    DATEINAME_IM_ARCHIV, DATEINAME_OHNE_ENDUNG, DATEI_VORHANDEN, DATEI_VERSTECKT,
    ERSTELLT_AM, FILE_LIST_SCHEMA, GEAENDERT_AM, KOMPRIMIERTE_GROESSE_BYTES,
    ORDNER, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD, ZIP_CONTENT_SCHEMA, find_column,
    zip_archive_path_column,
)
from ..texts_de import MSG_ZIP_PATH_COLUMN_REQUIRED


class FileTaskRuntimeMixin:
    @staticmethod
    def _normalize_extensions(values: Iterable[str]) -> set[str]:
        result: set[str] = set()
        for value in values:
            extension = str(value).strip().lower()
            if extension.startswith("*."):
                extension = extension[1:]
            if extension and not extension.startswith("."):
                extension = "." + extension
            if extension:
                result.add(extension)
        return result

    @staticmethod
    def _is_hidden_or_dot_path(path: Path) -> bool:
        if path.name.startswith("."):
            return True
        try:
            attributes = getattr(path.stat(), "st_file_attributes", 0)
        except OSError:
            return False
        try:
            import stat as stat_module
            hidden_flag = int(getattr(stat_module, "FILE_ATTRIBUTE_HIDDEN", 0x2))
        except Exception:
            hidden_flag = 0x2
        return bool(int(attributes) & hidden_flag)

    @classmethod
    def _is_hidden_listing_path(cls, path: Path, source: Path) -> bool:
        current = path
        source_resolved = source.resolve()
        while True:
            if cls._is_hidden_or_dot_path(current):
                return True
            if current == source_resolved or current.parent == current:
                return False
            current = current.parent

    @staticmethod
    def _is_network_path(path: Path) -> bool:
        if os.name != "nt":
            return False
        raw = os.path.abspath(os.fspath(path))
        raw_lower = raw.lower()
        if raw.startswith("\\\\") or raw_lower.startswith("\\\\?\\unc\\"):
            return True
        drive, _ = os.path.splitdrive(raw)
        if not drive:
            return False
        try:
            import ctypes
            DRIVE_REMOTE = 4
            return int(ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\")) == DRIVE_REMOTE
        except Exception:
            return False

    @staticmethod
    def _hidden_from_stat(name: str, stat_result: os.stat_result) -> bool:
        if str(name).startswith("."):
            return True
        try:
            import stat as stat_module
            hidden_flag = int(getattr(stat_module, "FILE_ATTRIBUTE_HIDDEN", 0x2))
        except Exception:
            hidden_flag = 0x2
        return bool(int(getattr(stat_result, "st_file_attributes", 0)) & hidden_flag)

    def _file_list(self, step: dict[str, Any]) -> DiskTableRef:
        settings = step.get("settings", {})
        source = self._resolve(settings.get("source_directory", ""))
        try:
            source_stat = source.stat()
        except OSError as exc:
            raise FileNotFoundError(f"Ordner nicht gefunden: {source}. Ordnerpfad prüfen") from exc
        import stat as stat_module
        if not stat_module.S_ISDIR(source_stat.st_mode):
            raise FileNotFoundError(f"Ordner nicht gefunden: {source}. Ordnerpfad prüfen")

        recursive = bool(settings.get("recursive", True))
        include = self._normalize_extensions(settings.get("include_extensions", []))
        exclude = self._normalize_extensions(settings.get("exclude_extensions", []))
        exclusions = SourceExclusionMatcher(settings, self._resolve)
        excluded_report = ExclusionReport(self, settings)
        is_network_source = self._is_network_path(source)
        owner_mode = str(settings.get("owner_mode", "never") or "never")
        if owner_mode not in {"never", "auto", "always"}:
            owner_mode = "never"
        owner_labels = {"never": "Nicht ermitteln", "auto": "Automatisch", "always": "Immer"}
        if is_network_source:
            self._log("Netzwerkpfad erkannt: Die Dateiliste verwendet einen optimierten Netzwerkmodus")
        self._log(f"Besitzer ermitteln: {owner_labels[owner_mode]}")

        table_name = self._store().new_name(str(step.get("output") or "file_list"))
        created = False
        batch: list[dict[str, Any]] = []
        scanned_directories = 0
        scanned_files = 0
        found_count = 0
        # A full-volume search can visit hundreds of thousands of directories.
        # Do not emit a Qt signal for every directory (or for every match when
        # scanned_directories is divisible by ten): each signal previously
        # caused the GUI to reload its scenario card from disk.  Throttle by
        # elapsed time, independent of how many PDFs have been found.
        last_progress_at = time.monotonic()
        last_log_at = last_progress_at
        last_status_key: tuple[int, int, int] = (-1, -1, -1)
        unreadable_directories = 0
        unreadable_files = 0
        max_detailed_warnings = 20
        source_hidden = self._hidden_from_stat(source.name, source_stat)
        directory_hidden: dict[str, bool] = {os.path.normcase(os.fspath(source)): source_hidden}

        def flush() -> None:
            nonlocal created, batch
            if not batch:
                return
            self._store().append_frame(table_name, pd.DataFrame(batch, columns=FILE_LIST_SCHEMA), create=not created)
            created = True
            batch = []

        def report_search_progress(force: bool = False) -> None:
            nonlocal last_status_key, last_progress_at, last_log_at
            now = time.monotonic()
            key = (scanned_directories, scanned_files, found_count)
            if not force and (key == last_status_key or now - last_progress_at < 0.4):
                return
            last_status_key = key
            last_progress_at = now
            summary = (
                f"Dateisuche: {scanned_directories} Ordner, "
                f"{scanned_files} Dateien geprüft, {found_count} passende Dateien gefunden"
            )
            self._report_task_progress(found_count, 0, summary)
            # Persisted run logs and the Qt terminal also need throttling.
            if not force and now - last_log_at >= 15.0:
                last_log_at = now
                self._log(summary)

        self._report_task_progress(0, 0, "Dateisuche wird vorbereitet")

        # An explicitly excluded root must not be enumerated at all.
        root_excluded = exclusions.reason(source, is_dir=True)
        if root_excluded:
            excluded_report.record("folder", source, root_excluded)
            self._store().append_frame(table_name, pd.DataFrame(columns=FILE_LIST_SCHEMA), create=True)
            return excluded_report.outcome(self._store().ref(table_name))

        if recursive:
            def iter_candidates() -> Iterable[tuple[Path, bool]]:
                nonlocal scanned_directories, scanned_files

                def on_walk_error(exc: OSError) -> None:
                    nonlocal unreadable_directories
                    unreadable_directories += 1
                    if unreadable_directories <= max_detailed_warnings:
                        location = getattr(exc, "filename", None) or source
                        self._warn(f"Ordner konnte nicht gelesen werden und wurde übersprungen: {location} ({exc})")

                for root, directory_names, file_names in os.walk(source, onerror=on_walk_error):
                    self._check_cancelled()
                    scanned_directories += 1
                    root_path = Path(root)
                    root_key = os.path.normcase(os.fspath(root_path))
                    # Consume ancestor state as we descend instead of keeping
                    # one entry for every folder ever visited on the disk.
                    root_hidden = directory_hidden.pop(root_key, False)

                    kept_directories: list[str] = []
                    for name in directory_names:
                        self._check_cancelled()
                        child_path = root_path / name
                        exclusion_reason = exclusions.reason(child_path, is_dir=True)
                        if exclusion_reason:
                            excluded_report.record("folder", child_path, exclusion_reason)
                            continue
                        if root_hidden:
                            child_hidden = True
                        else:
                            try:
                                child_stat = child_path.stat()
                                child_hidden = self._hidden_from_stat(name, child_stat)
                            except OSError:
                                child_hidden = name.startswith(".")
                        directory_hidden[os.path.normcase(os.fspath(child_path))] = child_hidden
                        kept_directories.append(name)
                    directory_names[:] = kept_directories

                    report_search_progress()
                    for file_name in file_names:
                        self._check_cancelled()
                        scanned_files += 1
                        if scanned_files % 1024 == 0:
                            # A single directory can hold hundreds of thousands
                            # of unrelated files; still report activity and
                            # allow the GUI to show progress with zero hits.
                            report_search_progress()
                        path = root_path / file_name
                        extension = path.suffix.lower()
                        if include and extension not in include:
                            continue
                        if extension in exclude:
                            continue
                        exclusion_reason = exclusions.reason(path)
                        if exclusion_reason:
                            excluded_report.record("file", path, exclusion_reason)
                            continue
                        yield path, root_hidden
        else:
            def iter_candidates() -> Iterable[tuple[Path, bool]]:
                nonlocal scanned_directories, scanned_files
                scanned_directories = 1
                report_search_progress()
                try:
                    entries = os.scandir(source)
                except OSError as exc:
                    raise OSError(f"Ordner konnte nicht gelesen werden: {source} ({exc})") from exc
                with entries:
                    for entry in entries:
                        self._check_cancelled()
                        try:
                            if not entry.is_file():
                                continue
                        except OSError:
                            continue
                        scanned_files += 1
                        path = Path(entry.path)
                        extension = path.suffix.lower()
                        if include and extension not in include:
                            continue
                        if extension in exclude:
                            continue
                        exclusion_reason = exclusions.reason(path)
                        if exclusion_reason:
                            excluded_report.record("file", path, exclusion_reason)
                            continue
                        yield path, source_hidden

        owners = ListingOwnerReader(
            owner_mode, is_network_source, self._check_cancelled, self._log,
            resolver_factory=BoundedOwnerResolver,
        )

        def build_record(candidate: tuple[Path, bool]) -> tuple[dict[str, Any] | None, str]:
            path, parent_hidden = candidate
            try:
                file_stat = path.stat()
            except OSError as exc:
                return None, f"Datei konnte nicht gelesen werden und wurde übersprungen: {path} ({exc})"
            hidden = parent_hidden or self._hidden_from_stat(path.name, file_stat)
            owner = owners.read(path)
            return ({
                DATEINAME: path.name,
                DATEINAME_OHNE_ENDUNG: path.stem,
                DATEIENDUNG: path.suffix.lower(),
                VOLLSTAENDIGER_PFAD: os.fspath(path),
                ORDNER: os.fspath(path.parent),
                DATEIGROESSE_BYTES: file_stat.st_size,
                ERSTELLT_AM: datetime.fromtimestamp(file_stat.st_ctime).astimezone().isoformat(timespec="seconds"),
                GEAENDERT_AM: datetime.fromtimestamp(file_stat.st_mtime).astimezone().isoformat(timespec="seconds"),
                DATEI_VORHANDEN: True,
                DATEI_VERSTECKT: hidden,
                BESITZER: owner,
            }, "")

        if self.parallel_workers > 1 and not self.preview_mode:
            self._log(f"Dateimetadaten werden mit {self.parallel_workers} Workern parallel gelesen")
        with owners:
            records = self._parallel_map(build_record, iter_candidates())
            try:
                for record, warning in records:
                    self._check_cancelled()
                    if warning:
                        unreadable_files += 1
                        if unreadable_files <= max_detailed_warnings:
                            self._warn(warning)
                    if record is None:
                        continue
                    batch.append(record)
                    found_count += 1
                    if len(batch) >= self.chunk_size:
                        flush()
                    report_search_progress()
                    if self._preview_file_limit_reached(found_count):
                        self._log(f"Vorschau-Dateilimit erreicht: {found_count} Dateien")
                        break
            finally:
                records.close()

        flush()
        if not created:
            self._store().append_frame(table_name, pd.DataFrame(columns=FILE_LIST_SCHEMA), create=True)
        if unreadable_directories > max_detailed_warnings:
            self._warn(
                f"Weitere {unreadable_directories - max_detailed_warnings} nicht lesbare Ordner übersprungen "
                f"({unreadable_directories} insgesamt)"
            )
        if unreadable_files > max_detailed_warnings:
            self._warn(
                f"Weitere {unreadable_files - max_detailed_warnings} nicht lesbare Dateien übersprungen "
                f"({unreadable_files} insgesamt)"
            )
        report_search_progress(force=True)
        ref = self._store().ref(table_name)
        self._report_task_progress(ref.row_count, max(1, ref.row_count), f"Dateiliste erstellt: {ref.row_count} Dateien")
        self._log(
            f"Gefundene Dateien: {ref.row_count} (geprüfte Ordner: {scanned_directories}, geprüfte Dateien: {scanned_files})"
        )
        return excluded_report.outcome(ref)

    def _paths_from_input_or_settings(
        self, step: dict[str, Any], extensions: set[str] | None = None,
        *, include_hidden_files: bool | None = None,
        exclusions: SourceExclusionMatcher | None = None,
        excluded_report: ExclusionReport | None = None,
        zip_table_input: bool = False,
    ) -> list[Path]:
        source_input = self._input(step, "source")
        candidates: list[Path] = []

        def excluded(path: Path, *, is_dir: bool = False) -> bool:
            reason = exclusions.reason(path, is_dir=is_dir) if exclusions is not None else ""
            if reason and excluded_report is not None:
                excluded_report.record("folder" if is_dir else "file", path, reason)
            return bool(reason)

        def add_candidate(path: Path) -> None:
            if extensions and path.suffix.lower() not in extensions:
                return
            if not excluded(path):
                candidates.append(path)

        if isinstance(source_input, (pd.DataFrame, DiskTableRef)):
            self._log("Dateipfade werden aus der Dateiliste übernommen; konfigurierte Ordnersuche wird nicht verwendet")
            if zip_table_input:
                return self._zip_archive_paths_from_table(step, source_input, excluded)
            path_column = find_column(self._table_columns(source_input), VOLLSTAENDIGER_PFAD)
            if not path_column:
                raise TypeError(
                    f"Die Dateiliste enthält die erforderliche Pfadspalte '{VOLLSTAENDIGER_PFAD}' nicht. Vorherige Aufgabe oder Spalten prüfen"
                )
            if isinstance(source_input, pd.DataFrame):
                source_input = self._persist_tabular_value(source_input, "path_input")
            assert isinstance(source_input, DiskTableRef)
            for (value,) in self._iter_table_rows(source_input, [path_column]):
                self._check_cancelled()
                if value is None or not str(value).strip():
                    continue
                path = self._resolve(str(value))
                if extensions and path.suffix.lower() not in extensions:
                    continue
                add_candidate(path)
                if self._preview_file_limit_reached(len(candidates)):
                    break
        elif isinstance(source_input, (str, Path)):
            path = self._resolve(source_input)
            if not extensions or path.suffix.lower() in extensions:
                add_candidate(path)
        elif isinstance(source_input, (list, tuple, set)):
            for value in source_input:
                self._check_cancelled()
                path = self._resolve(value)
                if extensions and path.suffix.lower() not in extensions:
                    continue
                add_candidate(path)
                if self._preview_file_limit_reached(len(candidates)):
                    break
        elif source_input is not None:
            raise TypeError("Ungültige Dateiliste. Dateiliste aus einer vorherigen Aufgabe auswählen")
        else:
            settings = step.get("settings", {})
            source = self._resolve(settings.get("source_directory", ""))
            if excluded(source, is_dir=True):
                return []
            if not source.exists() or not source.is_dir():
                raise FileNotFoundError(f"Ordner nicht gefunden: {source}. Ordnerpfad prüfen")
            recursive = bool(settings.get("recursive", True))
            include_hidden = (
                bool(settings.get("include_hidden_files", True))
                if include_hidden_files is None else include_hidden_files
            )
            if recursive:
                stop = False
                unreadable_directories = 0

                def on_walk_error(exc: OSError) -> None:
                    nonlocal unreadable_directories
                    self._check_cancelled()
                    unreadable_directories += 1
                    if unreadable_directories <= 20:
                        location = getattr(exc, "filename", None) or source
                        self._warn(f"Ordner konnte nicht gelesen werden und wurde übersprungen: {location} ({exc})")

                for root, directory_names, file_names in os.walk(source, onerror=on_walk_error):
                    self._check_cancelled()
                    root_path = Path(root)
                    if exclusions is not None:
                        directory_names[:] = [
                            name for name in directory_names
                            if not excluded(root_path / name, is_dir=True)
                        ]
                    if not include_hidden:
                        directory_names[:] = [
                            name for name in directory_names
                            if not self._is_hidden_or_dot_path(root_path / name)
                        ]
                    for file_name in file_names:
                        self._check_cancelled()
                        path = root_path / file_name
                        if not include_hidden and self._is_hidden_or_dot_path(path):
                            continue
                        if extensions and path.suffix.lower() not in extensions:
                            continue
                        add_candidate(path)
                        if self._preview_file_limit_reached(len(candidates)):
                            stop = True
                            break
                    if stop:
                        break
                if unreadable_directories > 20:
                    self._warn(f"Weitere nicht lesbare Ordner wurden übersprungen: {unreadable_directories - 20}")
            else:
                for path in source.iterdir():
                    self._check_cancelled()
                    if not path.is_file():
                        continue
                    if not include_hidden and self._is_hidden_or_dot_path(path):
                        continue
                    if extensions and path.suffix.lower() not in extensions:
                        continue
                    add_candidate(path)
                    if self._preview_file_limit_reached(len(candidates)):
                        break
        registered: list[Path] = []
        for path in candidates:
            self._check_cancelled()
            if extensions and path.suffix.lower() not in extensions:
                continue
            registered.append(self._register_source_file(path))
            if self._preview_file_limit_reached(len(registered)):
                break
        return sorted(set(registered), key=lambda item: str(item).casefold())

    def _zip_archive_paths_from_table(
        self, step: dict[str, Any], source: pd.DataFrame | DiskTableRef,
        excluded: Callable[[Path], bool],
    ) -> list[Path]:
        columns = self._table_columns(source)
        settings = step.get("settings", {}) or {}
        path_column = str(settings.get("path_column", "") or "")
        if path_column and path_column not in columns:
            raise ValueError(f'Pfadspalte "{path_column}" fehlt in der Eingabetabelle. Spaltenauswahl prüfen')
        if not path_column:
            path_column = zip_archive_path_column(columns)
            if not path_column:
                raise ValueError(MSG_ZIP_PATH_COLUMN_REQUIRED)

        if isinstance(source, pd.DataFrame):
            source = self._persist_tabular_value(source, "zip_archive_paths")
        assert isinstance(source, DiskTableRef)
        seen_paths: set[Path] = set()
        archives: set[Path] = set()
        for (value,) in self._iter_table_rows(source, [path_column]):
            if value is None or not str(value).strip():
                continue
            path = self._resolve(str(value))
            if path.suffix.lower() != ".zip" or path in seen_paths:
                continue
            seen_paths.add(path)
            if excluded(path):
                continue
            archives.add(self._register_source_file(path))
            if self._preview_file_limit_reached(len(archives)):
                break
        return sorted(archives, key=lambda item: str(item).casefold())

    def _zip_content(self, step: dict[str, Any]) -> DiskTableRef | StepOutcome:
        table_name = self._store().new_name(str(step.get("output") or "zip_content"))
        outcome = None
        try:
            outcome = self._zip_content_into(step, table_name)
            self._check_cancelled()
            return outcome
        except BaseException:
            tables = [table_name]
            if isinstance(outcome, StepOutcome):
                tables.extend(value.table_name for value in outcome.extras.values()
                              if isinstance(value, DiskTableRef))
            for name in dict.fromkeys(tables):
                try:
                    self._store().drop(name)
                except Exception as cleanup_error:
                    log_ignored_exception("Bereinigung der ZIP-Ergebnistabelle fehlgeschlagen", cleanup_error)
            raise

    def _zip_content_into(self, step: dict[str, Any], table_name: str) -> DiskTableRef | StepOutcome:
        settings = step.get("settings", {})
        exclusions = SourceExclusionMatcher(settings, self._resolve)
        excluded_report = ExclusionReport(self, settings)
        archives = self._paths_from_input_or_settings(
            step, {".zip"}, include_hidden_files=True,
            exclusions=exclusions, excluded_report=excluded_report, zip_table_input=True,
        )

        if not archives:
            self._store().append_frame(
                table_name,
                pd.DataFrame(columns=ZIP_CONTENT_SCHEMA),
                create=True,
            )
            ref = self._store().ref(table_name)
            self._log("Keine ZIP-Archive gefunden; leere Dateiliste aus ZIP-Archiven erstellt")
            return excluded_report.outcome(ref)

        report_member_progress = self.preview_mode and getattr(self, "full_file_references", False)
        last_member_progress_at = time.monotonic() if report_member_progress else 0.0

        def read_archive(archive: Path) -> tuple[Path, list[dict[str, Any]], str]:
            nonlocal last_member_progress_at
            rows: list[dict[str, Any]] = []
            preview_limit = self._preview_limit()
            remaining = None if preview_limit is None else max(0, preview_limit - found)
            if remaining == 0:
                return archive, rows, ""
            try:
                with zipfile.ZipFile(archive, "r") as handle:
                    for visited, (info, member_reference) in enumerate(iter_zip_member_references(handle), start=1):
                        self._check_cancelled()
                        if report_member_progress:
                            now = time.monotonic()
                            if now - last_member_progress_at >= 1.0:
                                total_entries = len(handle.infolist())
                                self._report_task_progress(
                                    visited, total_entries,
                                    f"ZIP-Einträge gelesen: {visited}/{total_entries} ({archive})",
                                )
                                last_member_progress_at = now
                        if info.is_dir():
                            continue
                        member_path = Path(info.filename)
                        rows.append({
                            ARCHIVNAME: archive.name,
                            ARCHIVPFAD: str(archive),
                            DATEINAME_IM_ARCHIV: member_path.name,
                            DATEINAME_OHNE_ENDUNG: member_path.stem,
                            DATEIENDUNG: member_path.suffix.lower(),
                            PFAD_IM_ARCHIV: info.filename,
                            VOLLSTAENDIGER_PFAD: virtual_zip_path(archive, member_reference),
                            DATEIGROESSE_BYTES: info.file_size,
                            KOMPRIMIERTE_GROESSE_BYTES: info.compress_size,
                            GEAENDERT_AM: datetime(*info.date_time).isoformat(timespec="seconds"),
                        })
                        if remaining is not None and len(rows) >= remaining:
                            break
                return archive, rows, ""
            except zipfile.BadZipFile as exc:
                return archive, [], f"Beschädigtes ZIP-Archiv übersprungen: {archive} ({exc})"
            except OSError as exc:
                return archive, [], f"ZIP-Archiv konnte nicht gelesen werden und wurde übersprungen: {archive} ({exc})"

        if self.parallel_workers > 1 and not self.preview_mode and len(archives) > 1:
            self._log(f"ZIP-Verzeichnisse werden mit {self.parallel_workers} Workern parallel gelesen")

        created = False
        batch: list[dict[str, Any]] = []
        found = 0
        total = len(archives)
        for position, (_archive, rows, warning) in enumerate(self._parallel_map(read_archive, archives), start=1):
            self._check_cancelled()
            if warning:
                self._warn(warning)
            for row in rows:
                batch.append(row)
                found += 1
                if len(batch) >= self.chunk_size:
                    self._store().append_frame(
                        table_name,
                        pd.DataFrame(batch, columns=ZIP_CONTENT_SCHEMA),
                        create=not created,
                    )
                    created = True
                    batch = []
                if self._preview_limit_reached(found):
                    break
            if self._is_progress_checkpoint(position, total):
                self._report_task_progress(position, total, f"ZIP-Archive gelesen: {position}/{total}")
            if self._preview_limit_reached(found):
                break

        if batch:
            self._store().append_frame(
                table_name,
                pd.DataFrame(batch, columns=ZIP_CONTENT_SCHEMA),
                create=not created,
            )
            created = True
        if not created:
            self._store().append_frame(
                table_name,
                pd.DataFrame(columns=ZIP_CONTENT_SCHEMA),
                create=True,
            )
        ref = self._store().ref(table_name)
        self._log(f"ZIP-Inhalte gelesen: {len(archives)} Archive; {ref.row_count} Dateien")
        return excluded_report.outcome(ref)
