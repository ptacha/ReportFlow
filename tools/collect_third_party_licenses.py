from __future__ import annotations

import argparse
import importlib.metadata as metadata
import re
import shutil
import sys
from pathlib import Path

try:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
except ImportError as exc:  # packaging is provided by the build toolchain
    raise SystemExit("Das Python-Paket 'packaging' wird für die Lizenzsammlung benötigt.") from exc


LICENSE_MARKERS = ("license", "licence", "copying", "copyright", "notice")


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-") or "package"


def _requirement_names(path: Path) -> list[str]:
    names: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate():
            continue
        names.append(req.name)
    return names


def _runtime_closure(root_names: list[str]) -> list[metadata.Distribution]:
    pending = list(root_names)
    seen: set[str] = set()
    result: list[metadata.Distribution] = []
    while pending:
        requested = pending.pop(0)
        canonical = canonicalize_name(requested)
        if canonical in seen:
            continue
        seen.add(canonical)
        try:
            dist = metadata.distribution(requested)
        except metadata.PackageNotFoundError as exc:
            raise RuntimeError(f"Installierte Laufzeitabhängigkeit fehlt: {requested}") from exc
        result.append(dist)
        for raw_requirement in dist.requires or ():
            try:
                req = Requirement(raw_requirement)
            except Exception:
                continue
            if req.marker is not None and not req.marker.evaluate():
                continue
            dep_name = req.name
            if canonicalize_name(dep_name) not in seen:
                pending.append(dep_name)
    result.sort(key=lambda dist: canonicalize_name(dist.metadata.get("Name") or ""))
    return result


def _license_files(dist: metadata.Distribution) -> list[Path]:
    found: list[Path] = []
    declared = {name.replace("\\", "/") for name in dist.metadata.get_all("License-File", [])}
    for entry in dist.files or ():
        relative = Path(str(entry))
        parts = relative.parts
        is_declared = (
            len(parts) >= 3
            and parts[0].endswith(".dist-info")
            and parts[1] == "licenses"
            and "/".join(parts[2:]) in declared
        )
        if not is_declared and not any(marker in relative.name.lower() for marker in LICENSE_MARKERS):
            continue
        path = Path(dist.locate_file(entry))
        if path.is_file():
            found.append(path)
    # Keep deterministic order and avoid duplicates from equivalent paths.
    unique: dict[str, Path] = {}
    for path in found:
        unique[str(path.resolve())] = path
    return sorted(unique.values(), key=lambda path: str(path).lower())


def _python_license() -> Path:
    candidates = [
        Path(sys.base_prefix) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE",
        Path(sys.prefix) / "LICENSE.txt",
        Path(sys.prefix) / "LICENSE",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError("Python-Lizenzdatei wurde in der verwendeten Laufzeitumgebung nicht gefunden.")


def _distribution_license_text(dist: metadata.Distribution) -> tuple[str, str]:
    package_name = dist.metadata.get("Name") or "Unknown"
    version = dist.version
    pieces = [f"Package: {package_name}\nVersion: {version}\n"]
    license_expression = (dist.metadata.get("License-Expression") or "").strip()
    license_metadata = (dist.metadata.get("License") or "").strip()
    if license_expression:
        pieces.append(f"License-Expression: {license_expression}\n")
    files = _license_files(dist)
    if files:
        for file in files:
            pieces.append(f"\n--- {file.name} ---\n")
            pieces.append(file.read_text(encoding="utf-8", errors="replace").rstrip() + "\n")
    elif license_metadata:
        pieces.append("\n--- License metadata ---\n")
        pieces.append(license_metadata.rstrip() + "\n")
    else:
        raise RuntimeError(f"Keine Lizenzinformation für {package_name} {version} gefunden.")
    return f"{package_name} {version}", "".join(pieces)


def collect_texts(requirements: Path) -> dict[str, str]:
    texts = {"Python": _python_license().read_text(encoding="utf-8", errors="replace")}
    roots = _requirement_names(requirements)
    for dist in _runtime_closure(roots):
        label, text = _distribution_license_text(dist)
        texts[label] = text
    return texts


def _write_distribution_license(dist: metadata.Distribution, destination: Path) -> Path:
    package_name = dist.metadata.get("Name") or "Unknown"
    output = destination / f"LICENSE_{_safe_filename(canonicalize_name(package_name))}.txt"
    _, text = _distribution_license_text(dist)
    output.write_text(text, encoding="utf-8")
    return output


def collect(destination: Path, requirements: Path) -> list[Path]:
    destination.mkdir(parents=True, exist_ok=True)
    for existing in destination.iterdir():
        if existing.is_dir():
            shutil.rmtree(existing)
        else:
            existing.unlink()

    python_output = destination / "LICENSE_Python.txt"
    python_output.write_text(_python_license().read_text(encoding="utf-8", errors="replace"), encoding="utf-8")

    roots = _requirement_names(requirements)
    distributions = _runtime_closure(roots)
    outputs = [python_output]
    for dist in distributions:
        outputs.append(_write_distribution_license(dist, destination))
    return outputs


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect license texts for the Python runtime and bundled dependencies")
    parser.add_argument("destination")
    parser.add_argument("--requirements", default="requirements.txt")
    args = parser.parse_args()
    destination = Path(args.destination).resolve()
    requirements = Path(args.requirements).resolve()
    try:
        outputs = collect(destination, requirements)
    except Exception as exc:
        print(f"Lizenzsammlung fehlgeschlagen: {exc}")
        return 1
    print(f"Drittanbieter-Lizenzen: {len(outputs)} Dateien")
    for path in outputs:
        print(path.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
