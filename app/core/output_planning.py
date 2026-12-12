from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

from .execution import ScenarioValidationError
from .resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY, ResourceConflictError, normalize_resource_path
from .scenario_analysis import probe_excel_output_destination, planned_csv_outputs
from .output_directories import ensure_separate_output_directories, unique_csv_directory
from ..excel_output_names import validate_excel_output_name
from ..ocr_options import ocr_page_text_mode
from ..tasks.table_aggregation_runtime import csv_table_export_path


class OutputPlanningMixin:
    def _lexical_output_path(self, value: Any) -> Path:
        file_name = str(value).replace("{datetime}", self._run_output_stamp)
        output = self.paths.resolve_user_path(
            file_name, base_dir=self.repository.results_dir(self.scenario_id)
        )
        return Path(os.path.abspath(os.path.normpath(os.fspath(output))))

    def _ocr_txt_output_directory(self, step: dict[str, Any], *, occupied: tuple[Path, ...] = ()) -> Path:
        step_id = str(step.get("id", "")).strip() or str(step.get("name", "Aufgabe"))
        planned = self._planned_output_paths.get(step_id)
        if planned is not None:
            return planned
        stamp = re.sub(r"[^A-Za-z0-9_-]", "_", self.run_id.removeprefix("run_")).strip("_")[:80]
        if not stamp:
            stamp = re.sub(r"[^A-Za-z0-9_-]", "_", self._run_output_stamp).strip("_")[:80] or "Export"
        directory = self.repository.results_dir(self.scenario_id) / f"Seitentext_{stamp}"
        return unique_csv_directory(directory, occupied, ignore_owner=self.resource_owner_id)

    def _plan_and_reserve_outputs(self) -> None:
        if self.preview_mode:
            return
        planned: dict[str, Path] = {}
        normalized_seen: dict[str, str] = {}
        for step in self.scenario.get("steps", []) or []:
            kind = str(step.get("type", ""))
            if kind not in {"excel_export", "csv_table_export"}:
                continue
            settings = step.get("settings", {}) or {}
            try:
                if kind == "csv_table_export":
                    path = csv_table_export_path(settings, self.repository.results_dir(self.scenario_id), self._run_output_stamp)
                else:
                    configured = str(settings.get("output_file_name", "ergebnis_{datetime}.xlsx") or "ergebnis_{datetime}.xlsx")
                    validate_excel_output_name(configured)
                    if not Path(configured).suffix:
                        configured += ".xlsx"
                    path = self._lexical_output_path(configured)
            except ValueError as exc:
                raise ScenarioValidationError(str(exc)) from exc
            normalized = normalize_resource_path(path)
            step_id = str(step.get("id", "")).strip() or str(step.get("name", "Aufgabe"))
            previous = normalized_seen.get(normalized)
            if previous and previous != step_id:
                raise ScenarioValidationError(
                    f'Aufgaben "{previous}" und "{step_id}" schreiben in dieselbe Datei: {path}. '
                    'Für jede Ausgabe einen anderen Dateinamen wählen'
                )
            normalized_seen[normalized] = step_id
            planned[step_id] = path
        try:
            csv_outputs = planned_csv_outputs(
                self.scenario, self.repository.results_dir(self.scenario_id), paths=self.paths,
                output_stamp=self._run_output_stamp, ignore_owner=self.resource_owner_id,
            )
        except (ValueError, OSError) as exc:
            raise ScenarioValidationError(str(exc)) from exc
        planned_files = tuple(planned.values())
        directories = []
        for step, target, proposed in csv_outputs:
            step_id = str(step.get("id", "")).strip() or str(step.get("name", "Aufgabe"))
            if step_id in planned:
                raise ScenarioValidationError(f"Aufgaben-ID für Ausgaben mehrfach verwendet: {step_id}")
            planned[step_id] = target
            directories.append(target)
            if target != proposed:
                self._log(
                    f'{step.get("name", "CSV-Export")}: CSV-Ausgabeordner bereits vergeben. '
                    f'Automatisch zugewiesen: {target}'
                )
        try:
            for step in self.scenario.get("steps", []) or []:
                if step.get("type") != "ocr_text_search" or ocr_page_text_mode(step.get("settings") or {}) != "txt":
                    continue
                step_id = str(step.get("id", "")).strip() or str(step.get("name", "Aufgabe"))
                if step_id in planned:
                    raise ValueError(f"Aufgaben-ID für Ausgaben mehrfach verwendet: {step_id}")
                target = self._ocr_txt_output_directory(step, occupied=tuple(directories))
                planned[step_id] = target
                directories.append(target)
            ensure_separate_output_directories(directories, planned_files)
        except (ValueError, OSError) as exc:
            raise ScenarioValidationError(str(exc)) from exc
        if not planned:
            return
        # Double-check at run start, even for callers that bypass the GUI
        # preflight (e.g. automated or direct Python runs). This is before the
        # first data-processing task and does not replace the write-time guard.
        for step in self.scenario.get("steps", []) or []:
            kind = str(step.get("type", ""))
            if kind not in {"excel_export", "csv_table_export"}:
                continue
            step_id = str(step.get("id", "")).strip() or str(step.get("name", "Aufgabe"))
            path = planned.get(step_id)
            if path is None:
                continue
            state, detail = probe_excel_output_destination(path)
            if state == "exists" and not bool((step.get("settings", {}) or {}).get("overwrite", kind == "excel_export")):
                raise ScenarioValidationError(
                    f"Ausgabedatei ist bereits vorhanden: {path}. "
                    "Überschreiben aktivieren oder anderen Dateinamen wählen"
                )
            if state in {"directory", "unknown"}:
                raise ScenarioValidationError(
                    f"Ausgabedatei kann nicht sicher geprüft werden: {path} ({detail or state})"
                )
        try:
            GLOBAL_OUTPUT_RESOURCE_REGISTRY.reserve(
                self.resource_owner_id,
                planned.values(),
                owner_label=str(self.scenario.get("name", "Szenario")),
                directory_paths=directories,
            )
        except ResourceConflictError as exc:
            raise ResourceConflictError(exc.path, exc.existing_owner, exc.existing_label) from exc
        if not self._registry_release_registered:
            self.resource_scope.add_closer(
                lambda owner=self.resource_owner_id: GLOBAL_OUTPUT_RESOURCE_REGISTRY.release_owner(owner)
            )
            self._registry_release_registered = True
        self._planned_output_paths = planned
