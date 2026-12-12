from __future__ import annotations
import copy
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from .json_store import JsonStore
from .scenario_deletion import ensure_scenario_deletable
from .core.diagnostics import log_ignored_exception
from .core.scenario_structure import validate_scenario_container
from .excel_outputs import configured_excel_sources, ensure_excel_passthrough_specs
from .models import new_id, new_scenario, now_iso, unique_scenario_name, unique_task_name
from .branding import APP_VERSION
from .core.resources import normalize_resource_path
from .paths import AppPaths
from .app_log_paths import scenario_log_directory
from .path_migration import DataPathMigration
from .portable_paths import map_run_paths
from .step_description import limit_scenario_descriptions
from .service_column_migration import migrate_service_column_references
from .scenario_versioning import (
    SCENARIO_REVISION_LIMIT,
    ensure_scenario_version_metadata,
    scenario_content_fingerprint,
)

def _ensure_excel_passthrough_outputs(scenario: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(scenario, dict):
        return scenario
    steps = [step for step in scenario.get('steps', []) if isinstance(step, dict)]
    used = {str(step.get('output', '')).strip() for step in steps if str(step.get('output', '')).strip()}
    for step in steps:
        if str(step.get('type', '')) != 'excel_export':
            continue
        if not str(step.get('output', '')).strip():
            step_id = str(step.get('id', '')).strip()
            suffix = step_id.rsplit('_', 1)[-1] if step_id else new_id('excel').rsplit('_', 1)[-1]
            base = f'result_{suffix}'
            candidate = base
            index = 2
            while candidate in used:
                candidate = f'{base}_{index}'
                index += 1
            step['output'] = candidate
            used.add(candidate)
        ensure_excel_passthrough_specs(step, sources=configured_excel_sources(step))
    return scenario

READY_REPORT_STATUSES = {"success", "warning"}


def _run_container_error(run: dict[str, Any]) -> str:
    for key in ("steps", "result_files", "warnings", "log"):
        if key in run and not isinstance(run[key], list):
            return f"'{key}' muss eine Liste sein"
    if any(not isinstance(step, dict) for step in run.get("steps", [])):
        return "Die Aufgabenliste enthält einen ungültigen Eintrag"
    for step in run.get("steps", []):
        if any(key in step and not isinstance(step[key], str)
               for key in ("step_id", "name", "status", "type")):
            return "Die Aufgabenliste enthält ungültige Textfelder"
    if run.get("error") is not None and not isinstance(run["error"], dict):
        return "'error' muss ein Objekt sein"
    if isinstance(run.get("error"), dict) and not isinstance(run["error"].get("message", ""), str):
        return "Die Fehlermeldung muss Text sein"
    for key in ("result_files", "warnings", "log"):
        if any(not isinstance(value, str) for value in run.get(key, [])):
            return f"'{key}' enthält einen ungültigen Texteintrag"
    for key in ("id", "status", "started_at"):
        if key in run and run[key] is not None and not isinstance(run[key], str):
            return f"'{key}' muss Text sein"
    return ""


def _unreadable_run(path: Path, scenario_id: str, reason: str) -> dict[str, Any]:
    # Represent the damaged record as an error in the UI. Never rewrite its
    # original bytes or silently turn a malformed history entry into success.
    message = f"Gespeicherte Ausführung konnte nicht gelesen werden: {reason}\nDatei: {path}"
    return {
        "id": path.stem, "scenario_id": scenario_id, "status": "error",
        "started_at": "", "finished_at": None, "duration_seconds": None,
        "steps": [], "result_files": [], "warnings": [], "log": [message],
        "error": {"message": message},
    }


def _run_file_order(path: Path) -> tuple[str, int, str]:
    name = path.stem
    # The random run-ID suffix has no chronological meaning. Preserve the
    # filename time prefix, then use the committed file time for same-second
    # retries before limiting JSON reads.
    prefix = name
    if (name.startswith("run_") and len(name) > 20 and name[12:13] == "_"
            and name[19:20] == "_" and name[4:12].isdigit() and name[13:19].isdigit()):
        prefix = name[:19]
    try:
        modified = path.stat().st_mtime_ns
    except OSError:
        try:
            modified = path.with_suffix(path.suffix + ".bak").stat().st_mtime_ns
        except OSError:
            modified = 0
    return prefix, modified, name


class ScenarioRepository:

    def __init__(self, paths: AppPaths) -> None:
        self.paths = paths
        self.path_migration = DataPathMigration(paths)
        self.path_migration.migrate()

    def scenario_ui_state_path(self, scenario_id: str) -> Path:
        return self.scenario_dir(scenario_id) / "ui_state.json"

    @staticmethod
    def _ready_report_run_id(run: dict[str, Any] | None) -> str:
        if not isinstance(run, dict):
            return ""
        status = str(run.get("status", "")).strip().lower()
        if status not in READY_REPORT_STATUSES:
            return ""
        return str(run.get("id", "")).strip()

    def ensure_ready_report_view_baseline(
        self,
        scenario_id: str,
        latest_run: dict[str, Any] | None = None,
    ) -> None:
        """Create the UI-only baseline without turning existing reports into new notifications."""
        path = self.scenario_ui_state_path(scenario_id)
        if path.exists() or Path(str(path) + ".bak").exists():
            return
        latest = latest_run if latest_run is not None else self.latest_run(scenario_id)
        ready_run_id = self._ready_report_run_id(latest)
        state = {
            "schema_version": 1,
            "viewed_ready_run_id": ready_run_id,
            "viewed_at": now_iso() if ready_run_id else "",
        }
        self._ensure_structure(scenario_id)
        JsonStore.write_atomic(path, state, backup=False)

    def ready_report_is_unseen(
        self,
        scenario_id: str,
        latest_run: dict[str, Any] | None = None,
    ) -> bool:
        latest = latest_run if latest_run is not None else self.latest_run(scenario_id)
        ready_run_id = self._ready_report_run_id(latest)
        if not ready_run_id:
            return False
        path = self.scenario_ui_state_path(scenario_id)
        if not path.exists() and not Path(str(path) + ".bak").exists():
            return False
        state = JsonStore.read(path, {})
        if not isinstance(state, dict):
            return False
        return str(state.get("viewed_ready_run_id", "")).strip() != ready_run_id

    def mark_ready_report_viewed(
        self,
        scenario_id: str,
        latest_run: dict[str, Any] | None = None,
    ) -> bool:
        latest = latest_run if latest_run is not None else self.latest_run(scenario_id)
        ready_run_id = self._ready_report_run_id(latest)
        if not ready_run_id:
            return False
        path = self.scenario_ui_state_path(scenario_id)
        state = JsonStore.read(path, {})
        if not isinstance(state, dict):
            state = {}
        if str(state.get("viewed_ready_run_id", "")).strip() == ready_run_id:
            return False
        state.update({
            "schema_version": 1,
            "viewed_ready_run_id": ready_run_id,
            "viewed_at": now_iso(),
        })
        self._ensure_structure(scenario_id)
        JsonStore.write_atomic(path, state, backup=True)
        return True

    def scenario_organization(self, scenario_id: str) -> str:
        """Read one UI-only group, including legacy favorite-only state files."""
        state = JsonStore.read(self.scenario_ui_state_path(scenario_id), {})
        if not isinstance(state, dict):
            return "regular"
        # A manually edited or older state may contain both flags. Archive is
        # authoritative until an explicit write restores their exclusivity.
        if bool(state.get("archived", False)):
            return "archive"
        return "favorite" if bool(state.get("favorite", False)) else "regular"

    def set_scenario_organization(self, scenario_id: str, organization: str) -> bool:
        """Atomically save mutually exclusive UI flags without editing the scenario."""
        if not isinstance(organization, str) or organization not in {"favorite", "regular", "archive"}:
            raise ValueError("Ungültige Szenariomarkierung. 'favorite', 'regular' oder 'archive' erwartet")
        if not self.get_scenario(scenario_id):
            raise FileNotFoundError(f"Szenario nicht gefunden: {scenario_id}")
        path = self.scenario_ui_state_path(scenario_id)
        if not path.exists() and not Path(str(path) + ".bak").exists():
            self.ensure_ready_report_view_baseline(scenario_id)
        state = JsonStore.read(path, {})
        if not isinstance(state, dict):
            raise ValueError("Ungültiger Zustand der Szenarioansicht")
        favorite = organization == "favorite"
        archived = organization == "archive"
        if (bool(state.get("favorite", False)) == favorite
                and bool(state.get("archived", False)) == archived):
            return False
        state["schema_version"] = 1
        state["favorite"] = favorite
        state["archived"] = archived
        self._ensure_structure(scenario_id)
        JsonStore.write_atomic(path, state, backup=True)
        return True

    def scenario_is_favorite(self, scenario_id: str) -> bool:
        return self.scenario_organization(scenario_id) == "favorite"

    def set_scenario_favorite(self, scenario_id: str, favorite: bool) -> bool:
        """Selecting a star leaves the archive; clearing a star never unarchives."""
        if favorite:
            return self.set_scenario_organization(scenario_id, "favorite")
        current = self.scenario_organization(scenario_id)
        return self.set_scenario_organization(
            scenario_id, "regular" if current == "favorite" else current,
        )

    def scenario_is_archived(self, scenario_id: str) -> bool:
        return self.scenario_organization(scenario_id) == "archive"

    def set_scenario_archived(self, scenario_id: str, archived: bool) -> bool:
        """Selecting archive clears the star; clearing archive never unstars."""
        if archived:
            return self.set_scenario_organization(scenario_id, "archive")
        current = self.scenario_organization(scenario_id)
        return self.set_scenario_organization(
            scenario_id, "regular" if current == "archive" else current,
        )

    def resolve_recorded_path(self, scenario_id: str, value: str | Path) -> Path:
        text = str(value or '').strip()
        if not text:
            return Path()
        self.paths.path_resolver.learn_recorded_path(scenario_id, text)
        return self.paths.resolve_user_path(text)

    def _encode_run_paths(self, scenario_id: str, run: dict[str, Any]) -> dict[str, Any]:
        return self.path_migration.normalize(run, "run", scenario_id)

    def _decode_run_paths(self, scenario_id: str, run: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        portable = self._encode_run_paths(scenario_id, run)
        resolved = map_run_paths(portable, lambda value: str(self.resolve_recorded_path(scenario_id, value)))
        return resolved, portable != run

    def scenario_dir(self, scenario_id: str) -> Path:
        return self.paths.scenarios_dir / scenario_id

    def runs_dir(self, scenario_id: str) -> Path:
        return self.scenario_dir(scenario_id) / 'runs'

    def results_dir(self, scenario_id: str) -> Path:
        return self.scenario_dir(scenario_id) / 'results'

    def cache_dir(self, scenario_id: str) -> Path:
        return self.scenario_dir(scenario_id) / 'cache'

    def logs_dir(self, scenario_id: str) -> Path:
        return scenario_log_directory(self.paths.logs_dir, scenario_id)

    def versions_dir(self, scenario_id: str) -> Path:
        return self.scenario_dir(scenario_id) / 'versions'

    def _ensure_structure(self, scenario_id: str) -> None:
        for directory in (
            self.scenario_dir(scenario_id),
            self.runs_dir(scenario_id),
            self.results_dir(scenario_id),
            self.cache_dir(scenario_id),
            self.logs_dir(scenario_id),
            self.versions_dir(scenario_id),
        ):
            directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _revision_number(value: Any) -> int:
        try:
            return max(1, int(value or 1))
        except (TypeError, ValueError):
            return 1

    @staticmethod
    def _revision_timestamp(value: Any) -> str:
        text = str(value or '').strip()
        digits = ''.join(character for character in text if character.isdigit())
        return (digits[:14] if len(digits) >= 14 else datetime.now().strftime('%Y%m%d%H%M%S'))

    def _latest_revision_number(self, scenario_id: str) -> int:
        latest = 0
        directory = self.versions_dir(scenario_id)
        if not directory.exists():
            return latest
        for path in directory.glob('*.json'):
            prefix = path.name.split('_', 1)[0]
            try:
                latest = max(latest, int(prefix))
            except ValueError:
                continue
        return latest

    def _write_revision_snapshot(self, scenario: dict[str, Any]) -> Path:
        scenario_id = str(scenario.get('id', '')).strip()
        if not scenario_id:
            raise ValueError('Szenario-ID fehlt')
        self._ensure_structure(scenario_id)
        revision = self._revision_number(scenario.get('scenario_revision'))
        prefix = f'{revision:06d}_'
        existing = sorted(self.versions_dir(scenario_id).glob(prefix + '*.json'))
        if existing:
            return existing[-1]
        timestamp = self._revision_timestamp(scenario.get('revision_created_at'))
        path = self.versions_dir(scenario_id) / f'{revision:06d}_{timestamp}.json'
        JsonStore.write_atomic(path, copy.deepcopy(scenario), backup=False)
        snapshots = sorted(self.versions_dir(scenario_id).glob('*.json'))
        excess = max(0, len(snapshots) - SCENARIO_REVISION_LIMIT)
        for old_path in snapshots[:excess]:
            old_path.unlink(missing_ok=True)
        return path

    def list_scenarios(self) -> list[dict[str, Any]]:
        scenarios: list[dict[str, Any]] = []
        for path in self.path_migration._primary_paths(self.paths.scenarios_dir, '*/scenario.json'):
            try:
                data = self.path_migration.migrate_document(path, 'scenario', path.parent.name)
                if isinstance(data, dict):
                    data = migrate_service_column_references(data)
                    _ensure_excel_passthrough_outputs(data)
                    ensure_scenario_version_metadata(data, new_scenario=False)
                    limit_scenario_descriptions(data)
                    scenarios.append(data)
            except (OSError, ValueError) as exc:
                log_ignored_exception(f'Ausführungsverlauf konnte nicht gelesen werden: {path}', exc)
                continue
        return sorted(scenarios, key=lambda item: item.get('updated_at', ''), reverse=True)

    def get_scenario(self, scenario_id: str) -> dict[str, Any]:
        path = self.scenario_dir(scenario_id) / 'scenario.json'
        if not path.exists() and not Path(str(path) + '.bak').exists():
            return {}
        scenario = self.path_migration.migrate_document(path, 'scenario', scenario_id)
        if not isinstance(scenario, dict):
            return scenario
        scenario = migrate_service_column_references(scenario)
        _ensure_excel_passthrough_outputs(scenario)
        ensure_scenario_version_metadata(scenario, new_scenario=False)
        limit_scenario_descriptions(scenario)
        return scenario

    def create_scenario(self, name: str) -> dict[str, Any]:
        scenario = new_scenario(name)
        self.save_scenario(scenario)
        return scenario

    def save_scenario(self, scenario: dict[str, Any]) -> None:
        structure_errors = validate_scenario_container(scenario)
        if structure_errors:
            raise ValueError("; ".join(structure_errors))

        scenario_id = str(scenario.get('id', '')).strip()
        if not scenario_id:
            raise ValueError('Szenario-ID fehlt')
        primary_path = self.scenario_dir(scenario_id) / 'scenario.json'
        existing_raw = JsonStore.read(primary_path, None)
        existing = copy.deepcopy(existing_raw) if isinstance(existing_raw, dict) else None
        if existing is not None:
            existing = self.path_migration.normalize(existing, 'scenario', scenario_id)
            _ensure_excel_passthrough_outputs(existing)
            ensure_scenario_version_metadata(existing, new_scenario=False)

        normalized = self.path_migration.normalize(scenario, 'scenario', scenario_id)
        normalized = migrate_service_column_references(normalized)
        scenario.clear()
        scenario.update(normalized)
        self.path_migration.persist_roots()
        _ensure_excel_passthrough_outputs(scenario)
        scenario['locked'] = bool(scenario.get('locked', False))
        existing_scenario_names = [
            str(item.get('name', ''))
            for item in self.list_scenarios()
            if str(item.get('id', '')) != scenario_id
        ]
        scenario['name'] = unique_scenario_name(
            str(scenario.get('name', 'Szenario')), existing_scenario_names
        )
        used_step_names: list[str] = []
        for step in scenario.get('steps', []):
            step['name'] = unique_task_name(str(step.get('name', 'Aufgabe')), used_step_names)
            used_step_names.append(str(step['name']))

        ensure_scenario_version_metadata(scenario, new_scenario=(existing is None))
        # No legacy exception: all current descriptions are bounded before writing.
        # Keep `existing` intact so shortening is detected and its original snapshot
        # remains available separately from the newly saved working revision.
        limit_scenario_descriptions(scenario)
        now = now_iso()

        if existing is None:
            scenario['scenario_revision'] = 1
            scenario['created_with_reportflow_version'] = APP_VERSION
            scenario['last_saved_with_reportflow_version'] = APP_VERSION
            scenario['reportflow_version'] = APP_VERSION
            scenario['revision_created_at'] = str(scenario.get('revision_created_at') or now)
            scenario['updated_at'] = str(scenario.get('updated_at') or now)
            self._ensure_structure(scenario_id)
            JsonStore.write_atomic(primary_path, scenario)
            self._write_revision_snapshot(scenario)
            return

        # A legacy scenario has no historical folder yet. Preserve its pre-save
        # state before applying the user's current changes. If a user manually
        # restores an older snapshot as scenario.json, revision numbering must not
        # move backwards; the restored state becomes a new revision on next save.
        existing_revision = self._revision_number(existing.get('scenario_revision'))
        history_revision = self._latest_revision_number(scenario_id)
        existing['scenario_revision'] = existing_revision
        if not str(existing.get('revision_created_at', '') or '').strip():
            existing['revision_created_at'] = str(existing.get('updated_at') or existing.get('created_at') or now)
        self._write_revision_snapshot(existing)
        history_revision = max(history_revision, self._latest_revision_number(scenario_id), existing_revision)

        changed = scenario_content_fingerprint(existing) != scenario_content_fingerprint(scenario)
        restored_older_revision = existing_revision < history_revision
        if changed or restored_older_revision:
            scenario['scenario_revision'] = history_revision + 1
            scenario['revision_created_at'] = now
            scenario['updated_at'] = now
        else:
            scenario['scenario_revision'] = existing_revision
            scenario['revision_created_at'] = str(existing.get('revision_created_at') or now)
            scenario['updated_at'] = str(existing.get('updated_at') or scenario.get('updated_at') or now)

        scenario['created_with_reportflow_version'] = str(
            existing.get('created_with_reportflow_version')
            or scenario.get('created_with_reportflow_version')
            or 'unbekannt'
        )
        scenario['last_saved_with_reportflow_version'] = APP_VERSION
        scenario['reportflow_version'] = APP_VERSION
        self._ensure_structure(scenario_id)
        JsonStore.write_atomic(primary_path, scenario)
        if changed or restored_older_revision:
            self._write_revision_snapshot(scenario)

    def duplicate_scenario(self, scenario_id: str, new_name: str) -> dict[str, Any]:
        original = self.get_scenario(scenario_id)
        if not original:
            raise FileNotFoundError(f'Szenario wurde nicht gefunden: {scenario_id}')
        duplicate = copy.deepcopy(original)
        duplicate['id'] = new_id('scenario')
        duplicate['name'] = new_name.strip()
        duplicate['locked'] = False
        duplicate['created_at'] = now_iso()
        duplicate['updated_at'] = duplicate['created_at']
        duplicate['scenario_revision'] = 1
        duplicate['revision_created_at'] = duplicate['created_at']
        duplicate['created_with_reportflow_version'] = APP_VERSION
        duplicate['last_saved_with_reportflow_version'] = APP_VERSION
        duplicate['reportflow_version'] = APP_VERSION
        for step in duplicate.get('steps', []):
            step['id'] = new_id('step')
        self.save_scenario(duplicate)
        return duplicate

    def delete_scenario(self, scenario_id: str) -> None:
        directory = self.scenario_dir(scenario_id)
        logs = self.logs_dir(scenario_id)
        if not directory.exists() and not logs.exists():
            return
        # Excel may hold an open result workbook without permission to delete it.
        # Verify the entire scenario and its separate log directory *before*
        # deleting anything. No retry loop can fix an externally held lock.
        ensure_scenario_deletable((directory, logs))
        if directory.exists():
            shutil.rmtree(directory)
        if logs.exists():
            shutil.rmtree(logs)

    def save_run(self, scenario_id: str, run: dict[str, Any]) -> Path:
        self._ensure_structure(scenario_id)
        path = self.runs_dir(scenario_id) / f"{run['id']}.json"
        JsonStore.write_atomic(path, self._encode_run_paths(scenario_id, run), backup=True)
        return path

    def list_runs(self, scenario_id: str, limit: int=200) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        if not self.runs_dir(scenario_id).exists():
            return runs
        run_dir = self.runs_dir(scenario_id)
        primary_paths = {path for path in run_dir.glob('*.json')}
        for backup in run_dir.glob('*.json.bak'):
            primary_paths.add(Path(str(backup)[:-4]))
        ordering = {path: _run_file_order(path) for path in primary_paths}
        paths = sorted(primary_paths, key=ordering.__getitem__, reverse=True)[:limit]
        run_order: dict[int, tuple[str, int, str]] = {}
        for path in paths:
            try:
                run = self.path_migration.migrate_document(path, 'run', scenario_id)
                if isinstance(run, dict):
                    issue = _run_container_error(run)
                    if issue:
                        invalid = _unreadable_run(path, scenario_id, issue)
                        runs.append(invalid)
                        run_order[id(invalid)] = ordering[path]
                        continue
                    resolved_run, changed = self._decode_run_paths(scenario_id, run)
                    runs.append(resolved_run)
                    run_order[id(resolved_run)] = ordering[path]
                    if changed:
                        JsonStore.write_atomic(path, self._encode_run_paths(scenario_id, resolved_run), backup=True)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                log_ignored_exception(f'Ausführungsverlauf konnte nicht gelesen werden: {path}', exc)
                invalid = _unreadable_run(path, scenario_id, str(exc))
                runs.append(invalid)
                run_order[id(invalid)] = ordering[path]
        return sorted(runs, key=lambda item: (
            str(item.get('started_at') or ''), run_order[id(item)],
        ), reverse=True)

    def latest_run(self, scenario_id: str) -> dict[str, Any] | None:
        runs = self.list_runs(scenario_id, limit=1)
        return runs[0] if runs else None

    def prune_run_caches(self, scenario_id: str, *, keep_run_ids: set[str] | None = None) -> list[str]:
        """Remove caches of older persisted runs while preserving history, logs and the requested runs.

        The UI only opens disk checkpoints from the latest/current run. Historical run JSON and
        result files remain untouched, so removing their SQLite cache does not remove history.
        Only cache directories that have a corresponding persisted run JSON (or backup) are
        eligible; transient preview directories are deliberately ignored.
        """
        keep = {str(value).strip() for value in (keep_run_ids or set()) if str(value).strip()}
        run_dir = self.runs_dir(scenario_id)
        cache_root = self.cache_dir(scenario_id)
        if not run_dir.exists() or not cache_root.exists():
            return []
        persisted_ids = {path.stem for path in run_dir.glob('*.json')}
        for backup in run_dir.glob('*.json.bak'):
            name = backup.name
            if name.endswith('.json.bak'):
                persisted_ids.add(name[:-9])
        removed: list[str] = []
        for run_id in sorted(persisted_ids - keep):
            path = cache_root / run_id
            if not path.is_dir():
                continue
            shutil.rmtree(path)
            removed.append(run_id)
        return removed

    def delete_run(
        self, scenario_id: str, run_id: str, *, delete_result_files: bool=True,
        active_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Delete a run with explicit live-worker knowledge when available.

        None keeps the conservative saved-status guard for standalone callers.
        An empty ID means the GUI checked that no worker is active; a nonempty
        ID protects that run regardless of its saved status.
        """
        run_id = str(run_id or '').strip()
        if not run_id:
            raise ValueError('Ungültige Ausführungs-ID')
        if active_run_id is not None and str(active_run_id).strip() == run_id:
            raise RuntimeError('Eine laufende Ausführung kann nicht gelöscht werden')
        run_path = self.runs_dir(scenario_id) / f'{run_id}.json'
        run_backup_path = run_path.with_suffix(run_path.suffix + '.bak')
        run = JsonStore.read(run_path, {}) if (run_path.exists() or run_backup_path.exists()) else {}
        if not isinstance(run, dict):
            run = {}
        else:
            run, _changed = self._decode_run_paths(scenario_id, run)
        if active_run_id is None and str(run.get('status', '')).strip().lower() == 'running':
            raise RuntimeError('Eine laufende Ausführung kann nicht gelöscht werden')
        deleted_result_files: list[str] = []
        missing_result_files: list[str] = []
        retained_shared_files: list[str] = []
        retained_export_directories: list[str] = []
        # A generated CSV folder can contain thousands of files.  Delete it
        # only if this run created it, it is not shared by other runs, and
        # no foreign entries appeared in the meantime.
        owned_csv_dirs = {
            normalize_resource_path(str(record.get('result_file', '')))
            for record in run.get('steps', []) or []
            if record.get('type') == 'csv_row_export' and record.get('created_result_directory')
            and str(record.get('result_file', '')).strip()
        }
        failed: list[str] = []
        shared_paths: set[str] = set()
        if delete_result_files:
            for other_scenario in self.list_scenarios():
                other_scenario_id = str(other_scenario.get('id', '')).strip()
                if not other_scenario_id:
                    continue
                for other_run in self.list_runs(other_scenario_id, limit=10000):
                    if other_scenario_id == scenario_id and str(other_run.get('id', '')).strip() == run_id:
                        continue
                    for raw in other_run.get('result_files', []) or []:
                        text = str(raw or '').strip()
                        if text:
                            shared_paths.add(normalize_resource_path(text))
            seen: set[str] = set()
            for raw in run.get('result_files', []) or []:
                text = str(raw or '').strip()
                if not text or text in seen:
                    continue
                seen.add(text)
                path = Path(text)
                normalized = normalize_resource_path(path)
                if normalized in shared_paths:
                    retained_shared_files.append(text)
                    continue
                try:
                    if path.exists():
                        if path.is_file() or path.is_symlink():
                            path.unlink()
                            deleted_result_files.append(text)
                        elif (normalized in owned_csv_dirs and path.is_dir()
                              and not path.is_symlink()
                              and normalize_resource_path(path.parent) == normalize_resource_path(self.results_dir(scenario_id))):
                            members = list(path.iterdir())
                            if all(member.is_file() and not member.is_symlink()
                                   and member.suffix.casefold() == '.csv' for member in members):
                                shutil.rmtree(path)
                                deleted_result_files.append(text)
                            else:
                                retained_export_directories.append(text)
                        elif path.is_dir():
                            retained_export_directories.append(text)
                        else:
                            failed.append(f'Kein Ausgabedatei-Pfad: {text}')
                    else:
                        missing_result_files.append(text)
                except OSError as exc:
                    failed.append(f'{text}: {exc}')
        cache_path = self.cache_dir(scenario_id) / run_id
        internal_paths = [Path(str(run.get('execution_log', '') or '')), self.logs_dir(scenario_id) / f'{run_id}.log', self.logs_dir(scenario_id) / f'{run_id}_error.log', self.scenario_dir(scenario_id) / 'logs' / f'{run_id}.log', self.scenario_dir(scenario_id) / 'logs' / f'{run_id}_error.log']
        if failed:
            raise OSError('Nicht alle Ausgabedateien konnten gelöscht werden:\n' + '\n'.join(failed))
        try:
            if cache_path.exists():
                shutil.rmtree(cache_path)
            seen_internal: set[str] = set()
            for path in internal_paths:
                text = str(path)
                if not text or text == '.' or text in seen_internal:
                    continue
                seen_internal.add(text)
                if path.exists() and (path.is_file() or path.is_symlink()):
                    path.unlink()
            if run_path.exists():
                run_path.unlink()
            if run_backup_path.exists():
                run_backup_path.unlink()
        except OSError as exc:
            raise OSError(f'Ausführungsdaten konnten nicht vollständig gelöscht werden: {exc}') from exc
        return {'deleted_result_files': deleted_result_files, 'missing_result_files': missing_result_files, 'retained_shared_files': retained_shared_files, 'retained_export_directories': retained_export_directories}
