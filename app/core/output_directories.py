"""Изолированные каталоги CSV: общая нумерация и публикация без замены."""
from __future__ import annotations

import errno
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

from .resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY, normalize_resource_path



CSV_DEFAULT_SUBDIRECTORY = "CSV-Export_{datetime}"
_CSV_INVALID_DIRECTORY = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_CSV_RESERVED_DIRECTORY = re.compile(r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.IGNORECASE)


def normalize_csv_subdirectory(value: Any) -> str:
    """Имя одной подпапки results; префикс results\\ допускается только для показа."""
    text = str(value if value is not None else "").strip()
    if text[:8].casefold() in {"results/", "results\\"}:
        text = text[8:]
    if not text or text in {".", ".."}:
        raise ValueError("CSV-Export: Einen Namen für den Unterordner in results angeben")
    if _CSV_INVALID_DIRECTORY.search(text) or text.endswith((".", " ")):
        raise ValueError("CSV-Export: Nur einen Unterordnernamen innerhalb von results angeben; "
                         "absolute Pfade, weitere Unterordner und ungültige Zeichen sind nicht erlaubt")
    literal = text.replace("{datetime}", "")
    if "{" in literal or "}" in literal:
        raise ValueError("CSV-Export: Als Platzhalter ist nur {datetime} erlaubt")
    if _CSV_RESERVED_DIRECTORY.match(text):
        raise ValueError("CSV-Export: Dieser Unterordnername ist unter Windows reserviert")
    if len(text.replace("{datetime}", "20000101_000000").encode("utf-8")) > 200:
        raise ValueError("CSV-Export: Unterordnername ist zu lang (maximal 200 UTF-8-Bytes)")
    return text


def csv_output_directory(settings: Mapping[str, Any], results_dir: Path, stamp: str) -> Path:
    """Общий расчёт пути для проверки сценария и исполнителя."""
    if any(char in stamp for char in ("/", "\\", "\x00")):
        raise ValueError("CSV-Export: Ungültiger Zeitstempel für das Ausgabeverzeichnis")
    configured = normalize_csv_subdirectory(settings.get("output_subdirectory", CSV_DEFAULT_SUBDIRECTORY))
    name = normalize_csv_subdirectory(configured.replace("{datetime}", stamp))
    base = Path(os.path.abspath(os.path.normpath(os.fspath(results_dir))))
    return base / name


def unique_csv_subdirectory_name(
    proposed: str, existing: Iterable[str], *, results_dir: Path | None = None,
) -> str:
    """Назначить видимый суффикс в настройках, как для имени Excel-файла."""
    original = normalize_csv_subdirectory(proposed)
    occupied: set[str] = set()
    for item in existing:
        try:
            occupied.add(normalize_csv_subdirectory(item).casefold())
        except ValueError:
            # Некорректная другая задача будет отклонена проверкой сценария.
            continue
    candidate = original
    for number in range(2, 100_002):
        exists = (results_dir is not None and "{datetime}" not in candidate
                  and os.path.lexists(results_dir / candidate))
        if candidate.casefold() not in occupied and not exists:
            return normalize_csv_subdirectory(candidate)
        candidate = f"{original}_{number}"
    raise ValueError("Zu viele gleichnamige CSV-Ausgabeordner")

def output_path_key(path: str | Path) -> str:
    # Нормализация без обращений к сетевым дискам во время проверки сценария.
    return normalize_resource_path(path).casefold()


def path_is_within(path: str | Path, directory: str | Path) -> bool:
    key, root = output_path_key(path), output_path_key(directory)
    return key == root or key.startswith(root.rstrip(os.sep) + os.sep)


def unique_csv_directory(
    proposed: Path, occupied: Iterable[Path] = (), *, check_existing: bool = True,
    ignore_owner: str = "",
) -> Path:
    used = {output_path_key(path) for path in occupied}
    candidate = proposed
    number = 2
    while True:
        conflict = GLOBAL_OUTPUT_RESOURCE_REGISTRY.conflict_for(
            candidate, is_directory=True, ignore_owner=ignore_owner,
        )
        if conflict is not None and output_path_key(conflict[0]) != output_path_key(candidate):
            raise ValueError(
                f"CSV-Export: Zielverzeichnis überschneidet sich mit einer anderen Ausgabe: {conflict[0]}"
            )
        busy = output_path_key(candidate) in used or conflict is not None
        exists = check_existing and os.path.lexists(candidate)
        if not busy and not exists:
            return candidate
        candidate = proposed.with_name(f"{proposed.name}_{number}")
        number += 1


def ensure_separate_output_directories(
    directories: Iterable[Path], output_files: Iterable[Path] = (),
) -> None:
    folders = list(directories)
    for index, folder in enumerate(folders):
        for other in folders[index + 1:]:
            if path_is_within(folder, other) or path_is_within(other, folder):
                raise ValueError(
                    f"Ausgabeordner verschiedener Aufgaben dürfen sich nicht überschneiden: {folder}; {other}"
                )
        for file_path in output_files:
            if path_is_within(file_path, folder) or path_is_within(folder, file_path):
                raise ValueError(
                    f"Die Ausgabe einer anderen Aufgabe darf nicht im CSV-Ausgabeordner liegen: {file_path}; {folder}"
                )


def publish_new_directory(staged: Path, destination: Path) -> None:
    """Единое переименование, которое НЕ заменит даже чужой пустой каталог."""
    if os.name == "nt":
        # На Windows os.rename отказывает, если назначение уже существует.
        os.rename(staged, destination)
        return
    if sys.platform.startswith("linux"):
        # POSIX rename заменяет пустые каталоги; нужен RENAME_NOREPLACE.
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise OSError(errno.ENOTSUP, "Sichere Veröffentlichung ohne Überschreiben nicht verfügbar")
        renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        renameat2.restype = ctypes.c_int
        if renameat2(-100, os.fsencode(staged), -100, os.fsencode(destination), 1) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(destination))
        return
    raise OSError(errno.ENOTSUP, "Sichere Veröffentlichung ohne Überschreiben nicht verfügbar")
