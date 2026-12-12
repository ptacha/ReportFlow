from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ROOT_FILES = {
    "LICENSE",
    "NOTICE",
    "main.py",
    "requirements.txt",
    "requirements-release.txt",
    "requirements-build-pins.txt",
    "run_source.bat",
    "run_tests.bat",
    "run_error_audit.bat",
    "run_performance_tests.bat",
    "build_windows.bat",
    "run_non_gui_tests.bat",
}
# Repository-only metadata must not be required for a standalone Windows build.
OPTIONAL_ROOT_FILES = (".gitignore", ".gitattributes", "README.md", "SECURITY.md", "CONTRIBUTING.md")
ROOT_DIRS = ("app", "tests", "tools", "vendor")
OPTIONAL_ROOT_DIRS = ("docs", ".github")
FORBIDDEN_PARTS = {"__pycache__", ".pytest_cache", ".git", ".venv", ".venv_build", "build", "dist", "release_test_logs", "logs"}
FORBIDDEN_SUFFIXES = {".pyc", ".pyo", ".coverage"}


def _eligible(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    if any(part in FORBIDDEN_PARTS for part in relative.parts):
        return False
    if path.name == ".coverage" or path.suffix.lower() in FORBIDDEN_SUFFIXES:
        return False
    if relative.parts[:2] == ("vendor", "pdf_tools") and path.suffix.lower() == ".zip":
        return False
    if path.name.startswith("RELEASE_") or path.name in {
        "SOURCE-MANIFEST-SHA256.txt", "requirements-lock-status.json",
        "requirements-lock.txt", "requirements-lock-manifest.json",
    }:
        return False
    return path.is_file()


def archive_members() -> list[Path]:
    result: list[Path] = []
    for name in sorted((*ROOT_FILES, *OPTIONAL_ROOT_FILES)):
        path = ROOT / name
        if _eligible(path):
            result.append(path)
    for directory_name in (*ROOT_DIRS, *OPTIONAL_ROOT_DIRS):
        directory = ROOT / directory_name
        for path in sorted(directory.rglob("*")):
            if _eligible(path):
                result.append(path)
    return result


def _validate_source_tree() -> None:
    missing_files = sorted(name for name in ROOT_FILES if not (ROOT / name).is_file())
    missing_dirs = sorted(name for name in ROOT_DIRS if not (ROOT / name).is_dir())
    if missing_files or missing_dirs:
        details: list[str] = []
        if missing_files:
            details.append("Dateien: " + ", ".join(missing_files))
        if missing_dirs:
            details.append("Ordner: " + ", ".join(missing_dirs))
        raise FileNotFoundError("Unvollständiger ReportFlow-Quellbaum; es fehlen " + "; ".join(details))


def build_archive(destination: str | Path) -> Path:
    _validate_source_tree()
    members = archive_members()
    expected_names = {path.relative_to(ROOT).as_posix() for path in members}
    target = Path(destination).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.unlink(missing_ok=True)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in members:
                archive.write(path, path.relative_to(ROOT).as_posix())

        with zipfile.ZipFile(temporary, "r") as archive:
            broken = archive.testzip()
            if broken is not None:
                raise RuntimeError(f"ZIP-Integritätsprüfung fehlgeschlagen: {broken}")
            actual_names = set(archive.namelist())
        if actual_names != expected_names:
            missing = sorted(expected_names - actual_names)
            extra = sorted(actual_names - expected_names)
            raise RuntimeError(
                "ZIP-Inhaltsprüfung fehlgeschlagen; "
                f"fehlend={missing!r}; unerwartet={extra!r}"
            )
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def main() -> int:
    from app.branding import APP_VERSION

    parser = argparse.ArgumentParser(description="Create a clean ReportFlow source archive from an allowlist")
    parser.add_argument("output", nargs="?", default=str(ROOT.parent / f"ReportFlow_{APP_VERSION}.zip"))
    args = parser.parse_args()
    path = build_archive(args.output)
    print(path)
    print(f"files: {len(archive_members())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
