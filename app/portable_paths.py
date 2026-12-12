"""Lexical, installation-independent references to ReportFlow's active data folder.

No probing of former folders, filename search, symlink resolution or network I/O is
performed here. Only registered data roots and verified scenario-layout references
may be moved. Arbitrary text, XML paths and ZIP member names are not file settings.
"""
from __future__ import annotations

import copy
import ntpath
import os
import posixpath
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Iterator

DATA_DIR_TOKEN = "{DATA_DIR}"
LOGS_DIR_TOKEN = "{LOGS_DIR}"
RUN_PATH_FIELDS = ("execution_log", "error_log", "pipeline_database", "result_file")
_INPUT_TYPES = {"file_list", "zip_content", "csv_load", "excel_load", "mdb_load",
                "csv_merge", "xml_read", "pdf_page_count", "pdf_barcode_scan"}


def is_windows_path(text: str) -> bool:
    return bool(ntpath.splitdrive(text)[0]) or text.startswith("\\\\")


def _pure(text: str) -> PureWindowsPath | PurePosixPath:
    if is_windows_path(text):
        return PureWindowsPath(ntpath.normpath(text))
    return PurePosixPath(posixpath.normpath(text.replace("\\", "/")))


def _relative(text: str, root: str) -> tuple[str, ...] | None:
    path, base = _pure(text), _pure(root)
    if type(path) is not type(base) or not path.is_absolute() or not base.is_absolute():
        return None
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        return None
    return parts if ".." not in parts else None


def _token_parts(text: str) -> tuple[str, ...] | None:
    if text != DATA_DIR_TOKEN and not text.startswith((DATA_DIR_TOKEN + "/", DATA_DIR_TOKEN + "\\")):
        return None
    parts: list[str] = []
    for part in text[len(DATA_DIR_TOKEN):].replace("\\", "/").split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                raise ValueError("Ungültiger Datenpfad: Der Pfad verlässt das Datenverzeichnis")
            parts.pop()
        elif ":" in part or "\x00" in part:
            raise ValueError("Ungültiger Datenpfad")
        else:
            parts.append(part)
    return tuple(parts)


def _token(parts: tuple[str, ...]) -> str:
    return DATA_DIR_TOKEN + ("/" + "/".join(parts) if parts else "")


def _log_token_parts(text: str) -> tuple[str, ...] | None:
    if text != LOGS_DIR_TOKEN and not text.startswith((LOGS_DIR_TOKEN + "/", LOGS_DIR_TOKEN + "\\")):
        return None
    # Use the same traversal and component checks as the data root token.
    return _token_parts(DATA_DIR_TOKEN + text[len(LOGS_DIR_TOKEN):])


def scenario_path_values(scenario: dict[str, Any]) -> Iterator[str]:
    for step in scenario.get("steps", []) or []:
        if not isinstance(step, dict):
            continue
        settings = step.get("settings", {}) or {}
        if not isinstance(settings, dict):
            continue
        keys = ("file", "source_directory", "folder", "directory") if step.get("type") in _INPUT_TYPES else ()
        if step.get("type") == "excel_export":
            keys = ("output_file_name",)
        # CSV row exports have a fixed scenario-local results directory.
        for key in keys:
            if isinstance(settings.get(key), str) and settings[key].strip():
                yield settings[key]
        if step.get("type") in _INPUT_TYPES and isinstance(settings.get("files"), list):
            yield from (item for item in settings["files"] if isinstance(item, str) and item.strip())


def map_scenario_paths(scenario: dict[str, Any], mapper: Callable[..., str]) -> dict[str, Any]:
    result = copy.deepcopy(scenario)
    for step in result.get("steps", []) or []:
        if not isinstance(step, dict) or not isinstance(step.get("settings"), dict):
            continue
        settings = step["settings"]
        if step.get("type") in _INPUT_TYPES:
            for key in ("file", "source_directory", "folder", "directory"):
                if isinstance(settings.get(key), str) and settings[key].strip():
                    settings[key] = mapper(settings[key])
            if isinstance(settings.get("files"), list):
                settings["files"] = [mapper(value) if isinstance(value, str) and value.strip() else value
                                     for value in settings["files"]]
        # CSV row export settings do not contain user-selectable output paths.
        elif step.get("type") == "excel_export":
            value = settings.get("output_file_name")
            if isinstance(value, str) and value.strip():
                # A bare/relative report name stays scenario-relative, including
                # when a scenario is duplicated. Do not pin it to the old ID.
                settings["output_file_name"] = mapper(value, output=True)
    return result


def run_path_values(run: dict[str, Any]) -> Iterator[str]:
    for key in RUN_PATH_FIELDS:
        value = run.get(key)
        if isinstance(value, str) and value.strip():
            yield value
    for value in run.get("result_files", []) or []:
        if isinstance(value, str) and value.strip():
            yield value
    for step in run.get("steps", []) or []:
        if isinstance(step, dict) and isinstance(step.get("result_file"), str):
            yield step["result_file"]


def map_run_paths(run: dict[str, Any], mapper: Callable[[str], str]) -> dict[str, Any]:
    result = copy.deepcopy(run)
    for key in RUN_PATH_FIELDS:
        if isinstance(result.get(key), str) and result[key].strip():
            result[key] = mapper(result[key])
    if isinstance(result.get("result_files"), list):
        result["result_files"] = [mapper(value) if isinstance(value, str) and value.strip() else value
                                  for value in result["result_files"]]
    for step in result.get("steps", []) or []:
        if isinstance(step, dict) and isinstance(step.get("result_file"), str) and step["result_file"].strip():
            step["result_file"] = mapper(step["result_file"])
    return result


class PortablePathResolver:
    def __init__(self, app_dir: Path, data_dir: Path, logs_dir: Path | None = None) -> None:
        self.app_dir = Path(app_dir)
        self.data_dir = Path(data_dir)
        self.logs_dir = Path(logs_dir) if logs_dir is not None else self.app_dir / "logs"
        self.data_roots: list[str] = []
        self.register_root(str(data_dir))

    def register_root(self, root: str) -> bool:
        base = _pure(str(root))
        # Never register a drive, filesystem root, share root or relative prefix.
        if not base.is_absolute() or len(base.parts) < 2 or str(base) == base.anchor:
            return False
        text = str(base)
        if any(_pure(existing) == base for existing in self.data_roots):
            return False
        self.data_roots.append(text)
        return True

    def learn_recorded_path(self, scenario_id: str, value: str) -> bool:
        """Recognize only data/scenarios/<the recorded ID>/<internal component>.

        Unknown UNC paths stay external; a previously registered UNC data root is
        still supported. No guess is made from a bare directory named 'data'.
        """
        text = str(value)
        if text.startswith(("\\\\", "//")) or not scenario_id or ".." in text.replace("\\", "/").split("/"):
            return False
        path = _pure(text)
        if not path.is_absolute():
            return False
        parts = path.parts
        fold = (lambda s: s.casefold()) if isinstance(path, PureWindowsPath) else (lambda s: s)
        for index in range(1, len(parts) - 3):
            if (fold(parts[index]) == "data" and fold(parts[index + 1]) == "scenarios"
                    and fold(parts[index + 2]) == fold(scenario_id)
                    and fold(parts[index + 3]) in {"results", "logs", "cache", "runs", "versions", "scenario.json", "scenario.json.bak"}):
                return self.register_root(str(type(path)(*parts[:index + 1])))
        return False

    def _expand(self, text: str) -> str:
        # {APP_DIR}/data refers to the selected data folder even in fallback mode.
        app_data = "{APP_DIR}/data"
        slashed = text.replace("\\", "/")
        if slashed == app_data or slashed.startswith(app_data + "/"):
            return DATA_DIR_TOKEN + slashed[len(app_data):]
        return os.path.expandvars(os.path.expanduser(text.replace("{APP_DIR}", str(self.app_dir))))

    def portable(self, value: str | Path, *, output: bool = False) -> str:
        original = str(value)
        text = original
        if not text:
            return original
        text = self._expand(text)
        log_parts = _log_token_parts(text)
        if log_parts is not None:
            return LOGS_DIR_TOKEN + ("/" + "/".join(log_parts) if log_parts else "")
        parts = _token_parts(text)
        if parts is not None:
            return _token(parts)
        path = _pure(text)
        if not path.is_absolute():
            if output:
                return original
            if path.parts and (path.parts[0] == "data" or (os.name == "nt" and path.parts[0].casefold() == "data")):
                suffix = _token_parts(DATA_DIR_TOKEN + "/" + "/".join(path.parts[1:]))
                return _token(suffix or ())
            path = _pure(str(self.app_dir)) / path
            text = str(_pure(str(path)))
        # Runtime logs use their own portable root; data and the user's other
        # registered paths remain independent and unchanged.
        log_parts = _relative(text, str(self.logs_dir))
        if log_parts is not None:
            return LOGS_DIR_TOKEN + ("/" + "/".join(log_parts) if log_parts else "")
        # Current data takes precedence; the longest old prefix wins afterwards.
        roots = [str(self.data_dir), *sorted(self.data_roots, key=len, reverse=True)]
        for root in roots:
            parts = _relative(text, root)
            if parts is not None:
                return _token(parts)
        return original

    def resolve(self, value: str | Path, *, base_dir: Path | None = None) -> Path:
        # Relative filenames may legitimately start with whitespace.
        text = str(value)
        # Relative output paths use their supplied results directory; relative
        # input paths use app_dir. Absolute/explicit references share one mapper.
        expanded = self._expand(text)
        portable = self.portable(expanded, output=(base_dir is not None))
        log_parts = _log_token_parts(portable)
        if log_parts is not None:
            return self.logs_dir.joinpath(*log_parts)
        parts = _token_parts(portable)
        if parts is not None:
            return self.data_dir.joinpath(*parts)
        path = _pure(self._expand(portable))
        if not path.is_absolute():
            path = _pure(str(base_dir if base_dir is not None else self.app_dir)) / path
        return Path(str(_pure(str(path))))
