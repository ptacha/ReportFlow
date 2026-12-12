"""Give Excel-export tasks distinct configured paths before a scenario runs.

The same ``{datetime}`` value is intentionally shared across every task in a
run.  Names are therefore disambiguated in task settings, not secretly at
export time: scenario validation, the output lock and the exported file all
see the same configured destination.
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Iterable

from .core.resources import normalize_resource_path

if TYPE_CHECKING:
    from .paths import AppPaths


_DATETIME_COMPARISON_VALUE = "__reportflow_datetime__"
_WINDOWS_INVALID_COMPONENT = re.compile(r'[<>:"|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED_COMPONENT = re.compile(
    r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.IGNORECASE
)


def validate_excel_output_name(value: str) -> str:
    """Validate Windows output-path components without changing user-supplied names.

    Existing Excel exports can target relative subfolders, drive paths, UNC
    shares or {DATA_DIR} locations. Validate the actual path components while
    preserving those deliberately supported destinations.
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("Excel-Export: Einen Ausgabedateinamen angeben")
    if text.endswith(("/", "\\")):
        raise ValueError("Excel-Export: Der Dateiname darf nicht fehlen")
    path = PureWindowsPath(text)
    if path.drive and not path.is_absolute():
        raise ValueError("Excel-Export: Laufwerksrelative Pfade sind nicht erlaubt")
    parts = path.parts[1:] if path.anchor else path.parts
    if not parts or parts[-1] in {".", ".."}:
        raise ValueError("Excel-Export: Einen gültigen Ausgabedateinamen angeben")
    for component in parts:
        if component in {".", ".."}:
            continue  # Preserved existing directory-navigation compatibility.
        if _WINDOWS_INVALID_COMPONENT.search(component):
            raise ValueError("Excel-Export: Dateiname oder Unterordner enthält unter Windows ungültige Zeichen: <>:\"/\\|?*")
        if component.endswith((".", " ")):
            raise ValueError("Excel-Export: Dateiname oder Unterordner darf nicht mit Punkt oder Leerzeichen enden")
        if _WINDOWS_RESERVED_COMPONENT.match(component):
            raise ValueError(f'Excel-Export: Unter Windows reservierter Datei- oder Ordnername: {component}')
        actual = component.replace("{datetime}", "20000101_000000")
        if len(actual.encode("utf-16-le")) // 2 > 255:
            raise ValueError("Excel-Export: Dateiname oder Unterordner ist zu lang (255 Zeichen)")
    ext = path.suffix.lower()
    if ext and ext != ".xlsx":
        raise ValueError("Excel-Export unterstützt ausschließlich .xlsx")
    return text


def _xlsx_configured_name(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    suffix = Path(text).suffix.lower()
    if suffix and suffix != ".xlsx":
        return ""  # The editor's existing validation rejects this extension.
    return text if suffix else text + ".xlsx"


def _comparison_key(value: str, *, paths: AppPaths | None, results_dir: Path | None) -> str:
    configured = _xlsx_configured_name(value)
    if not configured:
        return ""
    expanded = configured.replace("{datetime}", _DATETIME_COMPARISON_VALUE)
    if paths is not None:
        try:
            expanded_path = paths.resolve_user_path(expanded, base_dir=results_dir)
        except (ValueError, OSError):
            expanded_path = Path(expanded)
    else:
        expanded_path = Path(expanded)
        if results_dir is not None and not expanded_path.is_absolute():
            expanded_path = results_dir / expanded_path
    # Output filenames are Windows case-insensitive, including when the
    # cross-platform tests execute on a case-sensitive filesystem.
    return normalize_resource_path(expanded_path).casefold()


def unique_excel_output_name(
    proposed: str,
    existing: Iterable[str],
    *,
    paths: AppPaths | None = None,
    results_dir: Path | None = None,
) -> str:
    """Return proposed unchanged unless another task targets the same XLSX.

    For example, ``ergebnis_{datetime}.xlsx`` becomes
    ``ergebnis_{datetime}_2.xlsx``. The directory and ``{datetime}`` marker
    remain intact, and suffixes are allocated using full destination paths.
    """
    original = str(proposed or "").strip()
    full_name = _xlsx_configured_name(original)
    if not full_name:
        return original
    occupied = {
        key
        for item in existing
        if (key := _comparison_key(str(item), paths=paths, results_dir=results_dir))
    }
    if _comparison_key(full_name, paths=paths, results_dir=results_dir) not in occupied:
        return original
    stem, extension = os.path.splitext(full_name)
    for sequence in range(2, 100_001):
        candidate = f"{stem}_{sequence}{extension}"
        if _comparison_key(candidate, paths=paths, results_dir=results_dir) not in occupied:
            return candidate
    raise ValueError("Zu viele gleichnamige Excel-Ausgaben")
