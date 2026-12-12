from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BAT_FILES = sorted(ROOT.glob("*.bat"))
LABEL_RE = re.compile(r"^:([A-Za-z0-9_]+)\s*$", re.MULTILINE)
TARGET_RE = re.compile(r"\b(?:goto|call)\s+:([A-Za-z0-9_]+)\b", re.IGNORECASE)


def main() -> int:
    problems: list[str] = []
    if not BAT_FILES:
        problems.append("Keine BAT-Dateien im Projektstamm gefunden.")

    for path in BAT_FILES:
        raw = path.read_bytes()
        control_bytes = sorted({byte for byte in raw if byte < 32 and byte not in {9, 10, 13}})
        if control_bytes:
            values = ", ".join(f"0x{byte:02X}" for byte in control_bytes)
            problems.append(f"{path.name}: unzulässige Steuerzeichen gefunden: {values}.")
        if raw.count(b"\n") != raw.count(b"\r\n"):
            problems.append(f"{path.name}: nicht alle Zeilen verwenden Windows-CRLF.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            problems.append(f"{path.name}: UTF-8 kann nicht gelesen werden: {exc}")
            continue

        lower = text.lower()
        if 'cd /d "%~dp0"' not in lower:
            problems.append(f"{path.name}: Arbeitsverzeichnis wird nicht auf den BAT-Ordner gesetzt.")
        if "setlocal" not in lower:
            problems.append(f"{path.name}: setlocal fehlt.")

        label_names = [match.group(1).lower() for match in LABEL_RE.finditer(text)]
        labels = set(label_names)
        duplicate_labels = sorted({name for name in label_names if label_names.count(name) > 1})
        for label in duplicate_labels:
            problems.append(f"{path.name}: Sprungziel :{label} ist mehrfach definiert.")
        for target in TARGET_RE.findall(text):
            if target.lower() == "eof":
                continue
            if target.lower() not in labels:
                problems.append(f"{path.name}: Sprungziel :{target} fehlt.")

    source = ROOT / "run_source.bat"
    if source.exists():
        text = source.read_text(encoding="utf-8")
        required = (
            'set "SOURCE_VENV=.venv"',
            '-m venv "%SOURCE_VENV%"',
            '-r requirements.txt',
            'for %%V in (3.13)',
        )
        for marker in required:
            if marker not in text:
                problems.append(f"run_source.bat: erwarteter Schutz fehlt: {marker}")
        if 'sys.version_info[:2] == (3,13)' not in text:
            problems.append("run_source.bat: Python-3.13-Pruefung fehlt.")

    build = ROOT / "build_windows.bat"
    if build.exists():
        build_text = build.read_text(encoding="utf-8")
        if 'set "BUILD_VENV=.venv_build"' not in build_text:
            problems.append("build_windows.bat: dedizierte Build-Umgebung fehlt.")
        if 'sys.version_info[:2] == (3,13)' not in build_text:
            problems.append("build_windows.bat: Python-3.13-Pruefung fehlt.")
        if 'for %%V in (3.13 3.14)' in build_text:
            problems.append("build_windows.bat: Python 3.14 darf nicht als Build-Interpreter verwendet werden.")
        if 'echo Schritt: %BUILD_STAGE%' not in build_text:
            problems.append("build_windows.bat: Build-Stufe wird bei Fehlern nicht ausgegeben.")
        if 'if not "%TEST_ERROR%"=="0" exit /b %TEST_ERROR%' in build_text:
            problems.append("build_windows.bat: Testfehler umgehen die gemeinsame Build-Fehlerdiagnose.")
        if 'set "BUILD_ERROR=%TEST_ERROR%"' not in build_text or 'if defined BUILD_ERROR goto :error_saved' not in build_text:
            problems.append("build_windows.bat: Testfehlercode wird nicht zur gemeinsamen Fehlerdiagnose weitergereicht.")

    if problems:
        print("BAT-Audit fehlgeschlagen:")
        for problem in problems:
            print(f"- {problem}")
        return 1

    print(f"BAT-Audit OK: {len(BAT_FILES)} Dateien geprüft.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
