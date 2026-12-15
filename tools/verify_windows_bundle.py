from __future__ import annotations

import argparse
from pathlib import Path


def verify_bundle(
    root: str | Path,
    executable_name: str = "",
    *,
    require_gray8_helper: bool = False,
    require_pdfium: bool = False,
) -> list[str]:
    folder = Path(root)
    errors: list[str] = []
    if not folder.is_dir():
        return ["Windows-Build-Ordner fehlt."]

    if executable_name:
        expected_exe = folder / executable_name
        if not expected_exe.is_file():
            errors.append("Versionierte ReportFlow-EXE fehlt.")
    else:
        candidates = sorted(folder.glob("ReportFlow_*.exe"))
        if len(candidates) != 1:
            errors.append("Windows-Ausgabe muss genau eine versionierte ReportFlow-EXE enthalten.")
            expected_exe = candidates[0] if candidates else folder / "ReportFlow.exe"
        else:
            expected_exe = candidates[0]

    internal = folder / "_internal"
    if not internal.is_dir():
        errors.append("Der Ordner _internal fehlt.")
    if internal.is_dir():
        if not any(internal.glob("python3*.dll")):
            errors.append("Python-DLL fehlt in _internal.")
        qt_candidates = [
            internal / "PySide6",
            internal / "PySide6" / "plugins",
            internal / "PySide6" / "Qt" / "plugins",
        ]
        if not any(candidate.exists() for candidate in qt_candidates):
            errors.append("PySide6/Qt-Komponenten fehlen in _internal.")
        if require_gray8_helper:
            helper_dir = internal / "app"
            for name in ("native_ocr.ps1", "GrayBmpReader.dll"):
                helper = helper_dir / name
                if not helper.is_file() or helper.stat().st_size == 0:
                    errors.append(f"Windows-OCR-Helfer fehlt oder ist leer: _internal/app/{name}")
        if require_pdfium:
            for name in ("pypdfium2/version.json", "pypdfium2_raw/version.json", "pypdfium2_raw/pdfium.dll"):
                artifact = internal / name
                if not artifact.is_file() or artifact.stat().st_size == 0:
                    errors.append(f"PDFium-Laufzeitdatei fehlt oder ist leer: _internal/{name}")

    for name in ("LICENSE", "NOTICE", "licenses"):
        if (folder / name).exists():
            errors.append(
                f"Lizenzmaterial soll eingebettet sein und nicht separat in der Windows-Ausgabe liegen: {name}"
            )

    # Every release includes the offline PDF inspection programs beside the EXE.
    tools = folder / "Tools"
    expected_tools = (
        "qpdf/bin/qpdf.exe", "qpdf/bin/qpdf30.dll",
        "qpdf/share/doc/qpdf/manual-html/license.html",
        "qpdf/LICENSE-APACHE-2.0.txt",
        "poppler/Library/bin/pdfinfo.exe", "poppler/Library/bin/pdffonts.exe",
        "poppler/Library/bin/pdfimages.exe", "poppler/share/poppler/COPYING.gpl2",
    )
    if not tools.is_dir():
        errors.append("Der Ordner Tools fehlt.")
    else:
        for relative in expected_tools:
            if not (tools / relative).is_file():
                errors.append(f"PDF-Werkzeug fehlt in Tools: {relative}")
    # Runtime logs may be created by the first start. They are not packaged,
    # but must not invalidate a post-start bundle integrity check.
    allowed_names = {expected_exe.name, "_internal", "Tools", "logs"}
    if (folder / "logs").exists() and not (folder / "logs").is_dir():
        errors.append("logs muss ein Verzeichnis sein.")
    extra_entries = sorted(entry.name for entry in folder.iterdir() if entry.name not in allowed_names)
    if extra_entries:
        errors.append(
            "Windows-Ausgabe darf neben der versionierten EXE nur _internal, Tools und optional logs enthalten. "
            "Unzulässige Einträge: " + ", ".join(extra_entries)
        )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle")
    parser.add_argument("--exe", default="")
    parser.add_argument("--require-gray8-helper", action="store_true")
    parser.add_argument("--require-pdfium", action="store_true")
    args = parser.parse_args()
    errors = verify_bundle(
        args.bundle, args.exe, require_gray8_helper=args.require_gray8_helper, require_pdfium=args.require_pdfium,
    )
    for error in errors:
        print(error)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
