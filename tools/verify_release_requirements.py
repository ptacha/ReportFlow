from __future__ import annotations

import re
from importlib import metadata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIN_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+==[^=<>!~\s]+$")


def pinned_requirements(path: Path) -> list[str]:
    result: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not PIN_PATTERN.fullmatch(line):
            raise ValueError(f"Release-Abhängigkeit ist nicht exakt fixiert: {line}")
        result.append(line)
    if not result:
        raise ValueError("Keine Release-Abhängigkeiten gefunden")
    return result


def verify_installed(requirements: list[str]) -> None:
    mismatches: list[str] = []
    for requirement in requirements:
        name, expected = requirement.split("==", 1)
        try:
            actual = metadata.version(name)
        except metadata.PackageNotFoundError:
            mismatches.append(f"{name}: nicht installiert")
            continue
        if str(actual) != expected:
            mismatches.append(f"{name}: erwartet {expected}, installiert {actual}")
    if mismatches:
        raise ValueError("Release-Umgebung weicht von den Fixierungen ab: " + "; ".join(mismatches))


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Verify exact ReportFlow release dependency pins")
    parser.add_argument("--installed", action="store_true", help="also verify the active Python environment")
    args = parser.parse_args(argv)
    path = ROOT / "requirements-release.txt"
    requirements = pinned_requirements(path)
    required_names = {
        "pyside6", "numpy", "pandas", "openpyxl", "pypdf", "xlrd",
        "access-parser", "construct", "tabulate", "pyodbc", "pymupdf", "pypdfium2",
        "zxing-cpp", "pytest", "pyinstaller",
    }
    actual = {line.split("==", 1)[0].casefold() for line in requirements}
    missing = sorted(required_names - actual)
    if missing:
        raise ValueError("Fehlende Release-Abhängigkeiten: " + ", ".join(missing))
    if args.installed:
        verify_installed(requirements)
    print(f"Release-Abhängigkeiten exakt fixiert: {len(requirements)}")
    if args.installed:
        print("Installierte Release-Umgebung stimmt exakt mit den Fixierungen überein")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
