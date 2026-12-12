"""Automatic, backed-up migration of path-bearing JSON documents in active data.

Historical revisions and report/checkpoint contents are read-only. Migration is
idempotent and runs before the repository exposes scenarios or run histories.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .branding import APP_VERSION
from .core.diagnostics import log_ignored_exception
from .core.scenario_structure import validate_scenario_container
from .json_store import JsonStore
from .paths import AppPaths
from .portable_paths import map_run_paths, map_scenario_paths, run_path_values, scenario_path_values


class DataPathMigration:
    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.registry_path = paths.data_dir / ".reportflow-paths.json"
        self.backup_directory: Path | None = None
        self.report: dict[str, Any] = {
            "format": "ReportFlow portable paths",
            "schema_version": 1,
            "reportflow_version": APP_VERSION,
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "changed_files": [],
            "errors": [],
        }
        self._batch = False

    @staticmethod
    def _read(path: Path, validator: Callable[[Any], list[str]] | None = None) -> tuple[dict[str, Any], bool]:
        """Read without repairing the primary before its bytes are backed up."""
        errors: list[str] = []
        for candidate in (path, Path(str(path) + ".bak")):
            try:
                with candidate.open("r", encoding="utf-8-sig") as handle:
                    payload = json.load(handle)
                if not isinstance(payload, dict):
                    raise ValueError("JSON-Wurzel muss ein Objekt sein")
                if validator is not None:
                    errors_found = validator(payload)
                    if errors_found:
                        raise ValueError("; ".join(errors_found))
                return payload, candidate != path
            except (OSError, ValueError) as exc:
                errors.append(f"{candidate}: {exc}")
        raise ValueError("JSON-Datei und Sicherung konnten nicht gelesen werden: " + " | ".join(errors))

    def _check_document_path(self, path: Path) -> None:
        # Do not rewrite JSON reached through a symlink/junction out of data.
        # The selected data root itself may be a link and remains authoritative.
        path.relative_to(self.paths.data_dir)
        for candidate in (path, Path(str(path) + ".bak")):
            while candidate != self.paths.data_dir:
                is_junction = getattr(candidate, "is_junction", lambda: False)
                if candidate.is_symlink() or is_junction():
                    raise ValueError("Datenpfad-Migration überspringt symbolische Verknüpfungen: " + str(candidate))
                candidate = candidate.parent

    def _error(self, path: Path, exc: Exception) -> None:
        entry = {"file": str(path.relative_to(self.paths.data_dir)), "message": str(exc)}
        if entry not in self.report["errors"]:
            self.report["errors"].append(entry)
        log_ignored_exception(f"Datenpfad-Migration fehlgeschlagen: {path}", exc)

    def persist_roots(self) -> None:
        payload = {"format": "ReportFlow portable paths", "schema_version": 1,
                   "data_roots": list(self.paths.path_resolver.data_roots)}
        try:
            existing, recovered = self._read(self.registry_path)
        except ValueError:
            existing, recovered = {}, False
        if existing != payload or recovered:
            JsonStore.write_atomic(self.registry_path, payload)

    @staticmethod
    def _primary_paths(directory: Path, pattern: str) -> list[Path]:
        primaries = set(directory.glob(pattern))
        primaries.update(Path(str(path)[:-4]) for path in directory.glob(pattern + ".bak"))
        return sorted(primaries)

    def normalize(self, payload: dict[str, Any], kind: str, scenario_id: str) -> dict[str, Any]:
        if kind == "scenario":
            errors = validate_scenario_container(payload)
            if errors:
                raise ValueError("; ".join(errors))
        values = run_path_values(payload) if kind == "run" else scenario_path_values(payload)
        for value in values:
            self.paths.path_resolver.learn_recorded_path(scenario_id, value)
        if kind == "run":
            return map_run_paths(payload, self.paths.portable_data_reference)
        return map_scenario_paths(payload, self.paths.portable_data_reference)

    def _backup(self, path: Path) -> None:
        if self.backup_directory is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:10]
            self.backup_directory = self.paths.data_dir / "migration_backups" / "portable_paths_v1" / stamp
        for source in (path, Path(str(path) + ".bak")):
            if not source.exists():
                continue
            destination = self.backup_directory / source.relative_to(self.paths.data_dir)
            destination.parent.mkdir(parents=True, exist_ok=True)
            # The first pre-migration copy is never overwritten in this session.
            if destination.exists():
                continue
            temporary = destination.with_name(destination.name + ".tmp")
            try:
                with source.open("rb") as input_file, temporary.open("xb") as output_file:
                    shutil.copyfileobj(input_file, output_file)
                    output_file.flush()
                    os.fsync(output_file.fileno())
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)

    def _write_report(self) -> None:
        if not self.report["changed_files"] and not self.report["errors"]:
            return
        self.report["data_roots"] = list(self.paths.path_resolver.data_roots)
        self.report["backup_directory"] = (
            str(self.backup_directory.relative_to(self.paths.data_dir)) if self.backup_directory else ""
        )
        JsonStore.write_atomic(self.paths.data_dir / "path_migration_report.json", self.report)
        if self.backup_directory is not None:
            JsonStore.write_atomic(self.backup_directory / "migration_report.json", self.report, backup=False)

    def migrate_document(
        self, path: Path, kind: str, scenario_id: str, payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._check_document_path(path)
        if payload is None:
            payload, recovered = self._read(
                path, validator=validate_scenario_container if kind == "scenario" else None
            )
        else:
            recovered = False
        normalized = self.normalize(payload, kind, scenario_id)
        if normalized != payload or recovered:
            # Persist the mapping and original bytes BEFORE replacing JSON. If
            # backup creation fails, no original document is overwritten.
            self.persist_roots()
            self._backup(path)
            JsonStore.write_atomic(path, normalized, backup=True)
            relative = path.relative_to(self.paths.data_dir).as_posix()
            if relative not in self.report["changed_files"]:
                self.report["changed_files"].append(relative)
            if not self._batch:
                self._write_report()
        return normalized

    def migrate(self) -> None:
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        if self.registry_path.exists() or Path(str(self.registry_path) + ".bak").exists():
            try:
                registry, _recovered = self._read(self.registry_path)
                if registry.get("format") == "ReportFlow portable paths" and registry.get("schema_version") == 1:
                    for root in registry.get("data_roots", []):
                        if isinstance(root, str):
                            self.paths.path_resolver.register_root(root)
                else:
                    raise ValueError("Unbekanntes Format der Datenpfad-Zuordnung")
            except ValueError as exc:
                self._error(self.registry_path, exc)

        documents: list[tuple[Path, str, str]] = []
        discovery: list[tuple[Path, str, str]] = []
        for directory in sorted(self.paths.scenarios_dir.glob("*")):
            if not directory.is_dir() or directory.is_symlink():
                continue
            scenario_id = directory.name
            primary = directory / "scenario.json"
            if primary.exists() or Path(str(primary) + ".bak").exists():
                documents.append((primary, "scenario", scenario_id))
            documents.extend((path, "run", scenario_id)
                             for path in self._primary_paths(directory / "runs", "*.json"))
            discovery.extend((path, "scenario", scenario_id)
                             for path in sorted((directory / "versions").glob("*.json")))
        # Discover ALL roots first: a scenario may reference another scenario or
        # custom data/reports and data/sources folders known from a run record.
        for path, kind, scenario_id in [*documents, *discovery]:
            try:
                self._check_document_path(path)
                payload, _recovered = self._read(
                    path, validator=validate_scenario_container if kind == "scenario" else None
                )
                values = run_path_values(payload) if kind == "run" else scenario_path_values(payload)
                for value in values:
                    self.paths.path_resolver.learn_recorded_path(scenario_id, value)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                self._error(path, exc)
        self.persist_roots()
        self._batch = True
        try:
            for path, kind, scenario_id in documents:
                try:
                    self.migrate_document(path, kind, scenario_id)
                except (OSError, ValueError, TypeError, AttributeError) as exc:
                    self._error(path, exc)
        finally:
            self._batch = False
            self._write_report()
