from __future__ import annotations

"""Generate and verify the Windows VERSIONINFO of the release executable.

This is a build-only tool.  It uses the values in app.branding so that the
Explorer file properties cannot drift away from the application window title.
The compiled executable is inspected through the built-in Windows version API;
no extra runtime libraries or files are shipped with ReportFlow.
"""

import argparse
import ctypes
import os
import re
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.branding import (  # noqa: E402
    APP_COPYRIGHT_NOTICE,
    APP_DEVELOPER,
    APP_EXECUTABLE_NAME,
    APP_NAME,
    APP_TAGLINE,
    APP_VERSION,
    APP_RELEASE_STAGE,
)

# German (Germany), Unicode.  The StringTable ID and Translation must agree.
LANGUAGE_ID = 0x0407
CODEPAGE = 1200
STRING_TABLE_ID = f"{LANGUAGE_ID:04x}{CODEPAGE:04x}"


def version_parts() -> tuple[int, int, int, int]:
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", APP_VERSION):
        raise ValueError(f"Windows-Dateiversion muss vier Zahlen enthalten: {APP_VERSION!r}")
    parts = tuple(int(part) for part in APP_VERSION.split("."))
    if any(part > 65535 for part in parts):
        raise ValueError(f"Windows-Dateiversion enthaelt eine zu grosse Zahl: {APP_VERSION!r}")
    return parts  # type: ignore[return-value]


def expected_properties() -> dict[str, str]:
    return {
        "CompanyName": APP_DEVELOPER,
        "FileDescription": APP_TAGLINE,
        "FileVersion": APP_VERSION,
        "InternalName": APP_NAME,
        "LegalCopyright": APP_COPYRIGHT_NOTICE,
        "OriginalFilename": f"{APP_EXECUTABLE_NAME}.exe",
        "ProductName": APP_NAME,
        "ProductVersion": APP_VERSION,
        "Comments": APP_RELEASE_STAGE,
    }


def version_info_source() -> str:
    """Create a PyInstaller --version-file resource from current branding."""
    numbers = version_parts()
    entries = ",\n".join(
        f"      StringStruct({key!r}, {value!r})"
        for key, value in expected_properties().items()
    )
    return (
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        f"    filevers={numbers!r},\n"
        f"    prodvers={numbers!r},\n"
        "    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)\n"
        "  ),\n"
        "  kids=[\n"
        "    StringFileInfo([StringTable(\n"
        f"      {STRING_TABLE_ID!r}, [\n"
        f"{entries}\n"
        "      ]\n"
        "    )]),\n"
        f"    VarFileInfo([VarStruct('Translation', [{LANGUAGE_ID}, {CODEPAGE}])])\n"
        "  ]\n"
        ")\n"
    )


def generate(destination: str | Path) -> Path:
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(version_info_source(), encoding="utf-8")
    return target


class _VSFixedFileInfo(ctypes.Structure):
    _fields_ = [
        ("dwSignature", wintypes.DWORD),
        ("dwStrucVersion", wintypes.DWORD),
        ("dwFileVersionMS", wintypes.DWORD),
        ("dwFileVersionLS", wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD),
        ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask", wintypes.DWORD),
        ("dwFileFlags", wintypes.DWORD),
        ("dwFileOS", wintypes.DWORD),
        ("dwFileType", wintypes.DWORD),
        ("dwFileSubtype", wintypes.DWORD),
        ("dwFileDateMS", wintypes.DWORD),
        ("dwFileDateLS", wintypes.DWORD),
    ]


def read_windows_properties(executable: str | Path) -> tuple[tuple[int, int, int, int], dict[str, str]]:
    """Read VERSIONINFO from the actual Windows PE file (never execute it)."""
    if os.name != "nt":
        raise OSError("Die Windows-Versionspruefung erfordert Windows")
    path = Path(executable).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"EXE fehlt: {path}")

    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    version.VerQueryValueW.restype = wintypes.BOOL

    unused_handle = wintypes.DWORD()
    size = version.GetFileVersionInfoSizeW(str(path), ctypes.byref(unused_handle))
    if not size:
        raise OSError(f"Windows-Versionsinformationen fehlen in {path}: {ctypes.WinError(ctypes.get_last_error())}")
    content = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, content):
        raise OSError(f"Windows-Versionsinformationen nicht lesbar: {ctypes.WinError(ctypes.get_last_error())}")

    def query(name: str) -> tuple[int, int]:
        pointer = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version.VerQueryValueW(content, name, ctypes.byref(pointer), ctypes.byref(length)) or not pointer.value:
            raise ValueError(f"Windows-Versionsfeld fehlt: {name}")
        return pointer.value, length.value

    fixed_ptr, fixed_len = query("\\")
    if fixed_len < ctypes.sizeof(_VSFixedFileInfo):
        raise ValueError("Windows-Versionsblock ist zu kurz")
    fixed = ctypes.cast(fixed_ptr, ctypes.POINTER(_VSFixedFileInfo)).contents
    if fixed.dwSignature != 0xFEEF04BD:
        raise ValueError("Windows-Versionsblock enthaelt ungueltige Signatur")
    numeric = (
        fixed.dwFileVersionMS >> 16,
        fixed.dwFileVersionMS & 0xFFFF,
        fixed.dwFileVersionLS >> 16,
        fixed.dwFileVersionLS & 0xFFFF,
    )
    product_numeric = (
        fixed.dwProductVersionMS >> 16,
        fixed.dwProductVersionMS & 0xFFFF,
        fixed.dwProductVersionLS >> 16,
        fixed.dwProductVersionLS & 0xFFFF,
    )
    if product_numeric != numeric:
        raise ValueError(f"Dateiversion {numeric!r} und Produktversion {product_numeric!r} unterscheiden sich")

    result = {}
    for key in expected_properties():
        value_ptr, _ = query(f"\\StringFileInfo\\{STRING_TABLE_ID}\\{key}")
        result[key] = ctypes.wstring_at(value_ptr)
    return numeric, result


def verify(executable: str | Path) -> list[str]:
    numeric, actual = read_windows_properties(executable)
    issues: list[str] = []
    if numeric != version_parts():
        issues.append(f"Numerische EXE-Version {numeric!r} weicht von {version_parts()!r} ab")
    for key, expected in expected_properties().items():
        value = actual.get(key)
        if value != expected:
            issues.append(f"{key}: {value!r} statt {expected!r}")
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Release-Version fuer Windows-EXE erzeugen/pruefen")
    parser.add_argument("mode", choices=("generate", "verify"))
    parser.add_argument("path")
    args = parser.parse_args(argv)
    try:
        if args.mode == "generate":
            path = generate(args.path)
            print(f"Windows-Versionsdatei erzeugt: {path}")
        else:
            problems = verify(args.path)
            if problems:
                for problem in problems:
                    print(f"FEHLER: {problem}", file=sys.stderr)
                return 1
            print(f"Windows-EXE-Version und Dateieigenschaften geprueft: {APP_NAME} {APP_VERSION} (Release)")
    except (OSError, ValueError) as exc:
        print(f"Windows-Dateiinformationen fehlgeschlagen: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
