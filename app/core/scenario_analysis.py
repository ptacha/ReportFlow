from __future__ import annotations

import os
import ntpath
import stat
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from ..paths import AppPaths
from ..task_catalog import OPTIONAL_SINGLE_INPUT_TYPES
from typing import Any

from .resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY, normalize_resource_path
from .diagnostics import log_ignored_exception
from .output_directories import unique_csv_directory, ensure_separate_output_directories, path_is_within
from .scenario_validation import validate_scenario
from .scenario_structure import validate_scenario_container
from .consolidation_settings import validate_unified_key_roles
from .schema_state import find_schema_reference_issues
from ..excel_outputs import excel_passthrough_output_refs
from ..excel_output_names import validate_excel_output_name
from ..document_outputs import document_outputs
from ..conversion_errors import conversion_error_output
from ..source_exclusions import excluded_output
from ..schema import infer_step_schema, output_schemas_for_step
from ..tasks.table_aggregation_runtime import csv_table_export_path


@dataclass(frozen=True)
class ScenarioIssue:
    severity: str
    code: str
    message: str
    step_id: str = ""
    step_name: str = ""

    def display_text(self) -> str:
        prefix = {"error": "FEHLER", "warning": "WARNUNG", "info": "INFO"}.get(self.severity, self.severity.upper())
        task = f" - {self.step_name}" if self.step_name else ""
        return f"{prefix}{task}: {self.message}"


def ordered_output_refs(step: dict[str, Any]) -> list[str]:
    if str(step.get("type", "")) == "excel_export":
        return excel_passthrough_output_refs(step)
    values: list[str] = []
    output = str(step.get("output", "") or "").strip()
    if output:
        values.append(output)
    settings = step.get("settings", {}) or {}
    values.extend(reference for reference, _columns, _label in document_outputs(step))
    if str(step.get("type", "")) in {"file_list", "zip_content", "csv_merge"}:
        omitted = excluded_output(settings)
        if omitted and omitted not in values:
            values.append(omitted)
    if str(step.get("type", "")) == "convert_data_type":
        rejected = conversion_error_output(settings)
        if rejected and rejected not in values:
            values.append(rejected)
    for key in ("unmatched_output", "right_unmatched_output"):
        value = str(settings.get(key, "") or "").strip()
        if value and value not in values:
            values.append(value)
    dedup = settings.get("deduplication", {}) or {}
    if isinstance(dedup, dict):
        value = str(dedup.get("removed_output", "") or "").strip()
        if value and value not in values:
            values.append(value)
    return values


def ordered_input_refs(step: dict[str, Any]) -> list[str]:
    inputs = step.get("inputs", {}) or {}
    step_type = str(step.get("type", ""))
    if step_type == "data_join":
        values = [inputs.get("left", ""), inputs.get("right", "")]
    elif step_type in {"multi_source_consolidate", "append_tables", "excel_export", "ocr_text_search"}:
        values = list(inputs.values())
    else:
        values = [inputs.get("source", "")]
    return [str(value).strip() for value in values if str(value).strip()]


def unused_result_refs(scenario: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    steps = list(scenario.get("steps", []) or [])
    consumed = {reference for step in steps for reference in ordered_input_refs(step)}
    unused: list[tuple[dict[str, Any], str]] = []
    for step in steps:
        if str(step.get("type", "")) in {"excel_export", "csv_row_export", "csv_table_export"}:
            continue
        for output in ordered_output_refs(step):
            if output and output not in consumed:
                unused.append((step, output))
    return unused


# Keep one PowerShell probe alive across both waiting phases; do not reconnect at 8 s.
NETWORK_SOURCE_INITIAL_TIMEOUT_SECONDS = 8.0
NETWORK_SOURCE_TIMEOUT_SECONDS = 15.0
NETWORK_SOURCE_MAX_WORKERS = 2


def _network_source_key(raw_path: str, expected_kind: str) -> tuple[str, str]:
    """Canonical Windows path and expected type, without touching the network.

    A file request and a directory request require different readability checks,
    even when they point at the same spelling of a path.
    """
    return ntpath.normcase(ntpath.normpath(str(raw_path))), expected_kind


def _run_powershell_network_probe(
    command: list[str], environment: dict[str, str], creationflags: int,
    timeout_seconds: float,
) -> tuple[str, str]:
    """Wait to 8 s, then at most 15 s total on the *same* child process.

    communicate() handles the stderr pipe without deadlocking, and can safely
    be called again after TimeoutExpired. A stalled PowerShell is killed at the
    overall deadline. No second SMB/VPN request is started at the 8-s mark.
    """
    limit = max(1.0, float(timeout_seconds))
    started = time.monotonic()
    first_deadline = started + min(NETWORK_SOURCE_INITIAL_TIMEOUT_SECONDS, limit)
    deadline = started + limit
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
            env=environment,
        )
    except OSError as exc:
        return "probe_error", str(exc)

    def kill_stalled_probe() -> None:
        try:
            process.kill()
        except OSError as exc:
            # Rare race or OS failure: keep this visible in diagnostics.
            log_ignored_exception("Netzwerkprüfung: PowerShell konnte nicht beendet werden", exc)
        try:
            process.communicate(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            pass

    try:
        try:
            _, error_text = process.communicate(timeout=max(0.001, first_deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            _, error_text = process.communicate(timeout=remaining)
    except subprocess.TimeoutExpired:
        kill_stalled_probe()
        return "timeout", f"keine Antwort innerhalb von {limit:g} s"
    except OSError as exc:
        kill_stalled_probe()
        return "probe_error", str(exc)
    finally:
        if process.stderr is not None and not process.stderr.closed:
            process.stderr.close()

    if process.returncode == 0:
        return "ok", ""
    detail = (error_text or "").strip().splitlines()
    return "unavailable", (detail[-1] if detail else "Quelle ist nicht erreichbar oder nicht lesbar")


def _is_network_path(value: str) -> bool:
    raw = str(value or "").strip()
    if not raw:
        return False
    text = raw.replace("/", "\\")
    if text.startswith("\\\\"):
        return True
    if os.name != "nt":
        return False

    drive, _tail = ntpath.splitdrive(text)
    if not drive:
        return False
    root = f"{drive}\\"
    try:
        import ctypes

        DRIVE_REMOTE = 4
        if int(ctypes.windll.kernel32.GetDriveTypeW(root)) == DRIVE_REMOTE:
            return True

        buffer_len = ctypes.c_uint(2048)
        buffer = ctypes.create_unicode_buffer(buffer_len.value)
        status = int(ctypes.windll.mpr.WNetGetConnectionW(drive, buffer, ctypes.byref(buffer_len)))
        return status in {0, 1201}
    except Exception:
        return False


def _probe_network_source(
    raw_path: str,
    expected_kind: str,
    timeout_seconds: float = NETWORK_SOURCE_TIMEOUT_SECONDS,
) -> tuple[str, str]:
    expanded = os.path.expandvars(os.path.expanduser(str(raw_path or "").strip()))
    if os.name != "nt":
        path = Path(expanded)
        if not path.exists():
            return "unavailable", "Quelle wurde nicht gefunden"
        if expected_kind == "directory" and not path.is_dir():
            return "unavailable", "Pfad ist kein Ordner"
        if expected_kind == "file" and not path.is_file():
            return "unavailable", "Pfad ist keine Datei"
        return "ok", ""

    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not powershell:
        return "probe_error", "PowerShell für die Netzwerkprüfung wurde nicht gefunden"

    script = r"""
$ErrorActionPreference = 'Stop'
$p = [Environment]::GetEnvironmentVariable('REPORTFLOW_NETWORK_PATH')
$kind = [Environment]::GetEnvironmentVariable('REPORTFLOW_NETWORK_KIND')
try {
    $item = Get-Item -LiteralPath $p -Force -ErrorAction Stop
    if ($kind -eq 'directory') {
        if (-not $item.PSIsContainer) { exit 4 }
        $enumerator = [System.IO.Directory]::EnumerateFileSystemEntries($item.FullName).GetEnumerator()
        try { [void]$enumerator.MoveNext() } finally {
            if ($enumerator -is [System.IDisposable]) { $enumerator.Dispose() }
        }
    } else {
        if ($item.PSIsContainer) { exit 5 }
        $share = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
        $stream = [System.IO.File]::Open($item.FullName, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, $share)
        $stream.Dispose()
    }
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 2
}
"""
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    environment = os.environ.copy()
    environment["REPORTFLOW_NETWORK_PATH"] = expanded
    environment["REPORTFLOW_NETWORK_KIND"] = expected_kind
    return _run_powershell_network_probe(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        environment, creationflags, timeout_seconds,
    )


def probe_excel_output_destination(path: Path) -> tuple[str, str]:
    """Check an XLSX destination without treating an unreachable share as absent.

    Returns (missing | exists | directory | unknown, detail). Remote access is
    delegated to the same bounded PowerShell probe as network source checks;
    no potentially unbounded SMB stat runs on the scenario-check GUI worker.
    """
    if _is_network_path(str(path)):
        powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        if not powershell:
            return "unknown", "PowerShell für die Netzwerkprüfung wurde nicht gefunden"
        script = r"""
$ErrorActionPreference = 'Stop'
$p = [Environment]::GetEnvironmentVariable('REPORTFLOW_OUTPUT_PATH')
try {
    $item = Get-Item -LiteralPath $p -Force -ErrorAction Stop
    if ($item.PSIsContainer) {
        [Console]::Error.WriteLine('__RF_OUTPUT_DIRECTORY__')
        exit 4
    }
    exit 0
} catch [System.Management.Automation.ItemNotFoundException] {
    # New subdirectories are allowed, but the closest existing ancestor of
    # the requested destination must be reachable on the target share.
    $parent = [System.IO.Path]::GetDirectoryName($p)
    while ($parent) {
        try {
            $folder = Get-Item -LiteralPath $parent -Force -ErrorAction Stop
            if (-not $folder.PSIsContainer) { throw 'Zielordner ist kein Verzeichnis' }
            [Console]::Error.WriteLine('__RF_OUTPUT_MISSING__')
            exit 2
        } catch [System.Management.Automation.ItemNotFoundException] {
            $next = [System.IO.Path]::GetDirectoryName($parent)
            if (-not $next -or $next -eq $parent) { break }
            $parent = $next
        } catch {
            [Console]::Error.WriteLine('Ausgabeordner kann nicht geprüft werden: ' + $_.Exception.Message)
            exit 3
        }
    }
    [Console]::Error.WriteLine('Ausgabeordner kann nicht geprüft werden: Kein erreichbarer Ordner')
    exit 3
} catch {
    [Console]::Error.WriteLine('Ausgabedatei kann nicht geprüft werden: ' + $_.Exception.Message)
    exit 3
}
"""
        env = os.environ.copy()
        env["REPORTFLOW_OUTPUT_PATH"] = str(path)
        state, detail = _run_powershell_network_probe(
            [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            env,
            int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
            NETWORK_SOURCE_TIMEOUT_SECONDS,
        )
        if state == "ok":
            return "exists", ""
        if detail == "__RF_OUTPUT_MISSING__":
            return "missing", ""
        if detail == "__RF_OUTPUT_DIRECTORY__":
            return "directory", "Pfad ist ein Ordner"
        return "unknown", detail or "Netzwerkziel ist nicht erreichbar oder nicht prüfbar"

    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return "missing", ""
    except OSError as exc:
        return "unknown", str(exc)
    if stat.S_ISDIR(mode):
        return "directory", "Pfad ist ein Ordner"
    return "exists", ""


def _local_source_paths(step: dict[str, Any]) -> list[tuple[str, str, str]]:
    settings = step.get("settings", {}) or {}
    inputs = step.get("inputs", {}) or {}
    step_type = str(step.get("type", ""))
    result: list[tuple[str, str, str]] = []
    for key, label, expected_kind in (
        ("file", "Quelldatei", "file"),
        ("source_directory", "Quellordner", "directory"),
        ("folder", "Ordner", "directory"),
        ("directory", "Ordner", "directory"),
    ):
        if (
            key == "source_directory"
            and step_type in OPTIONAL_SINGLE_INPUT_TYPES
            and str(inputs.get("source", "")).strip()
        ):
            continue
        value = str(settings.get(key, "") or "").strip()
        if value:
            result.append((label, value, expected_kind))
    return result

def planned_excel_outputs(
    scenario: dict[str, Any], results_dir: Path | None = None, *,
    paths: AppPaths | None = None, output_stamp: str | None = None,
) -> list[tuple[dict[str, Any], Path]]:
    outputs: list[tuple[dict[str, Any], Path]] = []
    stamp = output_stamp if output_stamp is not None else "{datetime}"
    for step in scenario.get("steps", []) or []:
        if str(step.get("type", "")) != "excel_export":
            continue
        settings = step.get("settings", {}) or {}
        configured = str(settings.get("output_file_name", "ergebnis_{datetime}.xlsx") or "ergebnis_{datetime}.xlsx")
        if not Path(configured).suffix:
            configured += ".xlsx"
        if Path(configured).suffix.lower() != ".xlsx":
            continue
        value = configured.replace("{datetime}", stamp)
        path = paths.resolve_user_path(value, base_dir=results_dir) if paths is not None else Path(value)
        if paths is None and not path.is_absolute() and results_dir is not None:
            path = results_dir / path
        outputs.append((step, path))
    return outputs



def planned_csv_outputs(
    scenario: dict[str, Any], results_dir: Path | None = None, *,
    paths: AppPaths | None = None, output_stamp: str | None = None,
    check_existing: bool = True, ignore_owner: str = "",
) -> list[tuple[dict[str, Any], Path, Path]]:
    outputs: list[tuple[dict[str, Any], Path, Path]] = []
    stamp = output_stamp if output_stamp is not None else "{datetime}"
    if any(char in stamp for char in ("/", "\\", "\x00")):
        raise ValueError("CSV-Export: Ungültiger Zeitstempel für das Ausgabeverzeichnis")
    for step in scenario.get("steps", []) or []:
        if step.get("type") != "csv_row_export":
            continue
        # Старые внешние назначения игнорируются; имя задаёт лишь подпапку results.
        from .output_directories import csv_output_directory
        proposed = csv_output_directory(step.get("settings", {}) or {}, results_dir or Path.cwd(), stamp)
        candidate = unique_csv_directory(
            proposed, [target for _step, target, _original in outputs],
            check_existing=check_existing and output_stamp is not None, ignore_owner=ignore_owner,
        )
        outputs.append((step, candidate, proposed))
    return outputs


def _column_reference_issues(scenario: dict[str, Any]) -> list[ScenarioIssue]:
    issues: list[ScenarioIssue] = []
    schema_by_output: dict[str, list[str]] = {}

    def add_error(step: dict[str, Any], code: str, message: str) -> None:
        issues.append(ScenarioIssue(
            "error", code, message,
            str(step.get("id", "")), str(step.get("name", "Aufgabe")),
        ))

    for step in scenario.get("steps", []) or []:
        step_type = str(step.get("type", ""))
        settings = step.get("settings", {}) or {}
        inputs = step.get("inputs", {}) or {}

        for reference_issue in find_schema_reference_issues(step_type, settings, inputs, schema_by_output):
            add_error(step, "missing_column", reference_issue.message())

        if step_type == "extract_text_parts":
            from .text_extraction import normalize_extraction_rules
            try:
                normalize_extraction_rules(settings.get("extractions", []), schema_by_output.get(str(inputs.get("source", ""))),
                                           error_mode=settings.get("error_mode", "empty"), fixed_value=settings.get("fixed_value", ""))
            except ValueError as exc:
                add_error(step, "text_extraction_invalid", str(exc))

        elif step_type == "replace_column_values":
            source_schema = list(schema_by_output.get(str(inputs.get("source", "")), []))
            target_sources: dict[str, str] = {}
            for rule in [item for item in (settings.get("rules", []) or []) if isinstance(item, dict)]:
                match_mode = str(rule.get("match_mode", "whole") or "whole").strip().lower()
                if match_mode not in {"whole", "substring"}:
                    add_error(step, "replacement_match_mode", "Wertersetzung: ungültiger Suchmodus")
                elif match_mode == "substring" and not str(rule.get("old_value", "")):
                    add_error(step, "replacement_empty_substring", "Wertersetzung: Bei Suchmodus Textstelle darf der alte Wert nicht leer sein")
                source_column = str(rule.get("column", "")).strip()
                target = str(rule.get("target_column", "")).strip()
                if not target or target == source_column:
                    continue
                if target in source_schema:
                    add_error(step, "target_column_exists", f'Zielspalte "{target}" ist bereits in der Eingabetabelle vorhanden')
                previous_source = target_sources.get(target)
                if previous_source and previous_source != source_column:
                    add_error(step, "target_column_ambiguous", f'Zielspalte "{target}" wird aus mehreren Quellspalten befüllt')
                target_sources[target] = source_column

        elif step_type == "deduplicate":
            dedup = settings.get("deduplication", {}) or {}
            mode = str(dedup.get("columns_mode", "selected") or "selected")
            selected = [str(value).strip() for value in (dedup.get("columns", []) or []) if str(value).strip()]
            if mode == "selected" and not selected:
                add_error(step, "dedup_columns_empty", "Duplikatentfernung: mindestens eine Schlüsselspalte auswählen")

        elif step_type == "data_join":
            for side, label in (("left", "Haupttabelle"), ("right", "Hilfstabelle")):
                mode = str(settings.get(f"{side}_columns_mode") or ("selected" if settings.get(f"{side}_columns") else "all"))
                selected = [str(value).strip() for value in (settings.get(f"{side}_columns", []) or []) if str(value).strip()]
                if mode == "selected" and not selected:
                    add_error(step, "join_columns_empty", f"{label}: mindestens eine Ausgabespalte auswählen")

        elif step_type == "multi_source_consolidate":
            input_names = [str(name) for name, reference in inputs.items() if str(reference).strip()]
            keys = [item for item in (settings.get("keys", []) or []) if isinstance(item, dict)]
            if not keys or any(not all(str(item.get(name, "")).strip() for name in input_names) for item in keys):
                add_error(step, "consolidation_keys_incomplete", "Für jeden Konsolidierungsschlüssel in jeder Datenquelle eine Spalte auswählen")
            elif settings.get('prefix_source_columns', False) is False and settings.get("merge_key_columns", False):
                try:
                    validate_unified_key_roles(
                        keys, input_names,
                        {
                            name: list(schema_by_output.get(str(inputs[name]), []))
                            for name in input_names
                        },
                    )
                except ValueError as exc:
                    add_error(step, "consolidation_key_column_conflict", str(exc))

        elif step_type == "append_tables":
            references = [str(reference).strip() for reference in inputs.values() if str(reference).strip()]
            if str(settings.get("column_structure_mode", "flexible")) == "strict" and references:
                schemas = [list(schema_by_output.get(reference, [])) for reference in references]
                if schemas and any(schema != schemas[0] for schema in schemas[1:]):
                    add_error(step, "append_schema_mismatch", "Strenger Modus: alle Eingabetabellen müssen dieselbe Spaltenstruktur besitzen")

        elif step_type == "excel_export":
            try:
                validate_excel_output_name(settings.get("output_file_name", "ergebnis_{datetime}.xlsx"))
            except ValueError as exc:
                add_error(step, "excel_output_name_invalid", str(exc))
            sheets = [item for item in (settings.get("sheets", []) or []) if isinstance(item, dict)]
            sheets_by_input = {str(item.get("input", "")).strip(): item for item in sheets if str(item.get("input", "")).strip()}
            for input_name, reference in inputs.items():
                if not str(reference).strip():
                    continue
                sheet = sheets_by_input.get(str(input_name))
                if sheet is None:
                    add_error(step, "excel_sheet_settings_missing", f'Excel-Eingabe "{input_name}": eigene Spalteneinstellungen fehlen')
                    continue
                selected = [str(value).strip() for value in (sheet.get("selected_columns", []) or []) if str(value).strip()]
                if not selected:
                    sheet_name = str(sheet.get("sheet_name", input_name) or input_name)
                    add_error(step, "excel_columns_empty", f'Excel-Ausgabe "{sheet_name}": mindestens eine Spalte auswählen')

        schema = infer_step_schema(step, schema_by_output)
        schema_by_output.update(output_schemas_for_step(step, schema, schema_by_output))
    return issues

def analyze_scenario(
    scenario: dict[str, Any],
    *,
    require_export: bool = True,
    results_dir: Path | None = None,
    check_local_paths: bool = True,
    paths: AppPaths | None = None,
    output_stamp: str | None = None,
) -> list[ScenarioIssue]:
    issues: list[ScenarioIssue] = []
    structure_errors = validate_scenario_container(scenario)
    if structure_errors:
        return [ScenarioIssue("error", "validation", message) for message in structure_errors]
    for message in validate_scenario(scenario, require_export=require_export):
        issues.append(ScenarioIssue("error", "validation", message))
    issues.extend(_column_reference_issues(scenario))

    for step, output in unused_result_refs(scenario):
        issues.append(
            ScenarioIssue(
                "warning",
                "unused_output",
                f'Ergebnistabelle "{output}" wird von keiner späteren Aufgabe verwendet',
                str(step.get("id", "")),
                str(step.get("name", "Aufgabe")),
            )
        )

    # An Excel import may read a workbook created by an earlier export in
    # this very run. Such a source need not exist before the scenario starts.
    # Only exact, stable output paths count (not {datetime} templates).
    planned_outputs = planned_excel_outputs(scenario, results_dir, paths=paths, output_stamp=output_stamp)
    stamp = output_stamp if output_stamp is not None else "{datetime}"
    for step in scenario.get("steps", []) or []:
        if step.get("type") != "csv_table_export":
            continue
        try:
            path = csv_table_export_path(step.get("settings", {}) or {}, results_dir or Path.cwd(), stamp)
            planned_outputs.append((step, path))
        except ValueError as exc:
            issues.append(ScenarioIssue("error", "csv_table_output_invalid", str(exc),
                                        str(step.get("id", "")), str(step.get("name", "CSV-Tabellenexport"))))
    csv_outputs: list[tuple[dict[str, Any], Path, Path]] = []
    try:
        csv_outputs = planned_csv_outputs(
            scenario, results_dir, paths=paths, output_stamp=output_stamp, check_existing=check_local_paths,
        )
        ensure_separate_output_directories(
            [target for _step, target, _original in csv_outputs], [target for _step, target in planned_outputs],
        )
        for step, target, proposed in csv_outputs:
            if target != proposed:
                issues.append(ScenarioIssue(
                    "info", "csv_output_numbered",
                    f"CSV-Ausgabeordner ist bereits vergeben (andere Aufgabe, laufender Export oder vorhandener Ordner). "
                    f"Automatisch zugewiesen: {target}",
                    str(step.get("id", "")), str(step.get("name", "CSV-Export")),
                ))
    except (OSError, ValueError) as exc:
        issues.append(ScenarioIssue("error", "csv_output_conflict", str(exc)))
    planned_by_step = {
        id(step): normalize_resource_path(path)
        for step, path in planned_outputs
        if "{datetime}" not in str(path)
    }
    if check_local_paths:
        previously_created_excel_files: set[str] = set()
        previously_created_csv_files: set[str] = set()
        previously_created_csv_directories: set[Path] = set()
        csv_outputs_by_step = {id(step): target for step, target, _original in csv_outputs}
        network_sources: list[tuple[dict[str, Any], str, str, str]] = []
        # Network-drive detection can itself call the Windows redirector.
        # Reuse its answer per drive/share for this one preflight run.
        network_drive_cache: dict[str, bool] = {}
        for step in scenario.get("steps", []) or []:
            for label, raw_path, expected_kind in _local_source_paths(step):
                expanded_text = (str(paths.resolve_user_path(raw_path)) if paths is not None
                                 else os.path.expandvars(os.path.expanduser(raw_path)))
                if (expected_kind == "file" and str(step.get("type", "")) == "excel_load"
                        and normalize_resource_path(expanded_text) in previously_created_excel_files):
                    # The earlier Excel task creates this file during the run.
                    # Do not reject it as a missing/unreachable external source.
                    continue
                if (str(step.get("type", "")) in {"csv_load", "csv_merge"}
                        and (normalize_resource_path(expanded_text) in previously_created_csv_files
                             or any(path_is_within(expanded_text, directory)
                                    for directory in previously_created_csv_directories))):
                    # Ранее выполняемая CSV-задача создаст источник в этом запуске.
                    # Наличие конкретного файла проверяется самим импортом.
                    continue
                windows_path = expanded_text.replace("/", "\\")
                drive = ntpath.splitdrive(windows_path)[0]
                classification_key = ntpath.normcase(drive or ntpath.normpath(windows_path))
                if classification_key not in network_drive_cache:
                    network_drive_cache[classification_key] = _is_network_path(expanded_text)
                if network_drive_cache[classification_key]:
                    network_sources.append((step, label, expanded_text, expected_kind))
                    continue
                expanded = Path(expanded_text)
                if not expanded.exists():
                    issues.append(
                        ScenarioIssue(
                            "error",
                            "missing_source",
                            f'{label} wurde nicht gefunden: {raw_path}',
                            str(step.get("id", "")),
                            str(step.get("name", "Aufgabe")),
                        )
                    )
            produced_file = planned_by_step.get(id(step))
            if produced_file is not None:
                if step.get("type") == "csv_table_export":
                    previously_created_csv_files.add(produced_file)
                else:
                    previously_created_excel_files.add(produced_file)
            produced_directory = csv_outputs_by_step.get(id(step))
            if produced_directory is not None:
                previously_created_csv_directories.add(produced_directory)

        if network_sources:
            # Same Windows path and expected object type: one actual SMB probe,
            # even if several tasks point at it. All affected tasks still get
            # their own validation issue if that shared probe fails.
            grouped: dict[tuple[str, str], list[tuple[dict[str, Any], str, str]]] = {}
            for step, label, raw_path, expected_kind in network_sources:
                key = _network_source_key(raw_path, expected_kind)
                grouped.setdefault(key, []).append((step, label, raw_path))

            requests = iter(grouped.items())
            max_workers = min(NETWORK_SOURCE_MAX_WORKERS, len(grouped))
            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="scenario-network-check") as executor:
                # Only two requests in flight, not a large simultaneous queue
                # of network operations (useful for slow home VPN links).
                futures = {}

                def submit_next() -> None:
                    try:
                        key, users = next(requests)
                    except StopIteration:
                        return
                    futures[executor.submit(_probe_network_source, users[0][2], key[1])] = users

                for _ in range(max_workers):
                    submit_next()
                while futures:
                    future = next(as_completed(futures))
                    users = futures.pop(future)
                    try:
                        state, detail = future.result()
                    except Exception as exc:
                        state, detail = "probe_error", f"{type(exc).__name__}: {exc}"
                    for step, label, raw_path in users:
                        if state == "ok":
                            continue
                        if state == "timeout":
                            message = f'{label} (Netzwerk) antwortet nicht: {raw_path} ({detail})'
                            code = "network_source_timeout"
                        elif state == "probe_error":
                            message = f'{label} (Netzwerk) konnte nicht geprüft werden: {raw_path} ({detail})'
                            code = "network_source_check_failed"
                        else:
                            message = f'{label} (Netzwerk) ist nicht erreichbar oder nicht lesbar: {raw_path}'
                            if detail:
                                message += f' ({detail})'
                            code = "network_source_unavailable"
                        issues.append(
                            ScenarioIssue(
                                "error",
                                code,
                                message,
                                str(step.get("id", "")),
                                str(step.get("name", "Aufgabe")),
                            )
                        )
                    submit_next()

    # One real filesystem probe per distinct destination. Without a frozen
    # start stamp, {datetime} denotes a template, not an actual file to test.
    output_probe_cache: dict[str, tuple[str, str]] = {}
    seen: dict[str, str] = {}
    for step, path in planned_outputs:
        normalized = normalize_resource_path(path)
        step_name = str(step.get("name", "Excel-Export"))
        if normalized in seen:
            issues.append(
                ScenarioIssue(
                    "error",
                    "duplicate_output",
                    f'Aufgaben "{seen[normalized]}" und "{step_name}" schreiben in dieselbe Ausgabedatei: {path}. '
                    'Für jede Ausgabe einen anderen Dateinamen wählen',
                    str(step.get("id", "")),
                    step_name,
                )
            )
        else:
            seen[normalized] = step_name
        # This belongs to preflight section 5/6 (Ausgabedateien), and must
        # complete before any task starts. Keep duplicate/busy checks intact.
        if check_local_paths and "{datetime}" not in str(path):
            if normalized not in output_probe_cache:
                output_probe_cache[normalized] = probe_excel_output_destination(path)
            state, detail = output_probe_cache[normalized]
            if state == "exists":
                overwrite = bool((step.get("settings", {}) or {}).get("overwrite", step.get("type") == "excel_export"))
                issues.append(ScenarioIssue(
                    "warning" if overwrite else "error",
                    "output_exists_overwrite" if overwrite else "output_exists_no_overwrite",
                    (f"Ausgabedatei ist bereits vorhanden: {path}. "
                     + ("Die Datei wird überschrieben" if overwrite
                        else "Überschreiben aktivieren oder anderen Dateinamen wählen")),
                    str(step.get("id", "")), step_name,
                ))
            elif state in {"directory", "unknown"}:
                issues.append(ScenarioIssue(
                    "error", "output_check_failed",
                    f"Ausgabedatei kann nicht sicher geprüft werden: {path} ({detail or state})",
                    str(step.get("id", "")), step_name,
                ))
        owner = GLOBAL_OUTPUT_RESOURCE_REGISTRY.owner_label_of(path)
        if owner:
            issues.append(
                ScenarioIssue(
                    "error",
                    "output_busy",
                    f'Ausgabedatei wird aktuell von Szenario "{owner}" verwendet: {path}',
                    str(step.get("id", "")),
                    step_name,
                )
            )
    return issues


