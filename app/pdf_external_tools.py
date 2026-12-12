from __future__ import annotations

from .system_columns import service_column_name

"""Read-only offline inspection through optional portable qpdf and Poppler CLI."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile
from typing import Any

from .pdf_analysis_levels import pdf_depth

MAX_CAPTURE_CHARS = 4000
MAX_PARSE_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_COMMAND_SECONDS = 90
POPPLER_COMMANDS = ("pdfinfo", "pdffonts", "pdfimages", "pdfsig")


def _install_roots() -> list[Path]:
    roots = [Path(sys.executable).resolve().parent, Path(__file__).resolve().parent.parent]
    # Frozen PyInstaller: Tools lives next to the versioned EXE (not _internal).
    if getattr(sys, "frozen", False):
        roots.insert(0, Path(sys.executable).resolve().parent)
    else:
        roots.insert(0, Path(__file__).resolve().parent.parent)
    return list(dict.fromkeys(roots))


def _file_candidate(path: Path, command: str) -> Path | None:
    if path.is_file() and path.name.casefold() in {command.casefold(), (command + ".exe").casefold()}:
        return path.resolve()
    if path.is_dir():
        for suffix in (command + ".exe", command):
            for subdirectory in (Path(), Path("bin"), Path("Library/bin")):
                file_path = path / subdirectory / suffix
                if file_path.is_file():
                    return file_path.resolve()
    return None


def find_pdf_tool(command: str, mode: str = "auto", selected: str = "") -> Path | None:
    """Search only local files; an explicitly selected path never silently falls back."""
    if mode == "manual":
        return _file_candidate(Path(selected).expanduser(), command) if selected else None
    relative = ("qpdf/bin", "qpdf") if command == "qpdf" else ("poppler/Library/bin", "poppler/bin")
    for root in _install_roots():
        for folder in relative:
            found = _file_candidate(root / "Tools" / folder, command)
            if found:
                return found
    system_path = shutil.which(command + ".exe") or shutil.which(command)
    return Path(system_path).resolve() if system_path else None


def selected_pdf_tools(settings: dict[str, Any]) -> dict[str, str]:
    depth = pdf_depth(settings)
    found: dict[str, str] = {}
    if depth >= 2:
        found["qpdf"] = str(find_pdf_tool(
            "qpdf", str(settings.get("qpdf_mode", "auto")), str(settings.get("qpdf_path", ""))) or "")
    if depth >= 3:
        # A manual Poppler path must refer to a distribution containing the
        # requested tool: no fallback to an incompatible system installation.
        mode, selected = str(settings.get("poppler_mode", "auto")), str(settings.get("poppler_path", ""))
        for command in POPPLER_COMMANDS[:3 if depth == 3 else 4]:
            found[command] = str(find_pdf_tool(command, mode, selected) or "")
    return found


def _run(command: str, args: list[str], seconds: int = MAX_COMMAND_SECONDS) -> tuple[str, str, int | None]:
    # The stdout from pdfimages -list / pdffonts can grow with every page.
    # Never capture it in an unbounded subprocess.PIPE in RAM.
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        with TemporaryFile(mode="w+b") as stdout_file, TemporaryFile(mode="w+b") as stderr_file:
            finished = subprocess.run(
                [command, *args], shell=False, stdin=subprocess.DEVNULL,
                stdout=stdout_file, stderr=stderr_file, timeout=seconds,
                creationflags=flags, check=False,
            )
            if stdout_file.tell() > MAX_PARSE_OUTPUT_BYTES:
                return "", "Analyseausgabe überschreitet 8 MiB; Prüfung unvollständig", None
            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout = stdout_file.read(MAX_PARSE_OUTPUT_BYTES).decode("utf-8", errors="replace")
            stderr = stderr_file.read(MAX_CAPTURE_CHARS).decode("utf-8", errors="replace")
            return stdout, stderr, finished.returncode
    except subprocess.TimeoutExpired:
        return "", "Zeitüberschreitung", None
    except (OSError, ValueError) as exc:
        return "", str(exc)[:MAX_CAPTURE_CHARS], None


def _number(text: str) -> int | None:
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _font_counts(text: str) -> tuple[int, int, int]:
    count = unembedded = unencoded = 0
    for line in text.splitlines():
        match = re.search(r"\s(yes|no)\s+(yes|no)\s+(yes|no)\s+\d+\s+\d+\s*$", line, re.I)
        if not match:
            continue
        count += 1
        unembedded += match[1].casefold() == "no"
        unencoded += match[3].casefold() == "no"
    return count, unembedded, unencoded


def _image_dpi(text: str) -> tuple[int, int | None, int | None]:
    count, resolutions = 0, []
    for line in text.splitlines():
        tokens = line.split()
        if len(tokens) < 12 or not tokens[0].isdigit() or not tokens[1].isdigit():
            continue
        count += 1
        try:
            resolutions.extend((int(tokens[-4]), int(tokens[-3])))
        except (ValueError, IndexError):
            continue
    return count, min(resolutions) if resolutions else None, max(resolutions) if resolutions else None


def _yes_no(value: str) -> str:
    answer = str(value).strip().casefold()
    return {"yes": "Ja", "no": "Nein", "true": "Ja", "false": "Nein"}.get(answer, value.strip())


def _info_values(text: str) -> dict[str, str]:
    return {key.strip().casefold(): value.strip() for line in text.splitlines()
            if ":" in line for key, value in [line.split(":", 1)]}


def _signature_result(output: str, error: str, status: int | None) -> dict[str, Any]:
    """Сохраняем диагностику даже при ненулевом коде завершения pdfsig."""
    result: dict[str, Any] = {}
    details = "\n".join(part.strip() for part in (output, error) if part.strip())
    if details:
        result[service_column_name("Signaturinformationen")] = details[:MAX_CAPTURE_CHARS]
    signatures = re.findall(r"^\s*Signature\s*#\d+\s*:", output, re.M | re.I)
    if signatures:
        result[service_column_name("Anzahl Signaturen")] = len(signatures)
    if status is None:
        result[service_column_name("Signaturprüfung")] = "Zeitüberschreitung" if "Zeitüberschreitung" in error else "Fehler"
        return result
    no_signatures = re.search(
        r"^\s*File [^\r\n]* does not contain any signatures[.!]?\s*$", output, re.M | re.I
    )
    if not signatures:
        if no_signatures and status in (0, 2):
            result[service_column_name("Anzahl Signaturen")] = 0
            result[service_column_name("Signaturprüfung")] = "Keine"
        else:
            result[service_column_name("Signaturprüfung")] = "Nicht eindeutig" if status == 0 else "Fehler"
        return result
    validation_lines = re.findall(r"^\s*-?\s*Signature Validation:\s*([^\r\n]+)", output, re.M | re.I)
    invalid = any(re.search(
        r"\b(?:invalid|failed|error|digest mismatch|not valid)\b", line, re.I
    ) for line in validation_lines)
    valid = len(validation_lines) == len(signatures) and all(
        re.fullmatch(r"(?:Signature is\s+)?Valid[.!]?", line.strip(), re.I)
        for line in validation_lines
    )
    if invalid:
        result[service_column_name("Signaturprüfung")] = "Integrität ungültig"
    elif valid and status in (0, 2):
        result[service_column_name("Signaturprüfung")] = "Integrität gültig (Zertifikat separat prüfen)"
    else:
        result[service_column_name("Signaturprüfung")] = "Nicht eindeutig" if status in (0, 2) else "Fehler"
    return result


def examine_pdf_externally(local_pdf: Path, settings: dict[str, Any]) -> dict[str, Any]:
    """Report tool statuses per PDF; no repairs, output files or internet access."""
    depth = pdf_depth(settings)
    paths = settings.get("_resolved_tools") or selected_pdf_tools(settings)
    result: dict[str, Any] = {}
    if depth < 2:
        return result
    qpdf = str(paths.get("qpdf", ""))
    if qpdf:
        stdout, stderr, code = _run(qpdf, ["--check", str(local_pdf)])
        result[service_column_name("QPDF-Prüfstatus")] = {0: "OK", 2: "Fehler", 3: "Warnung"}.get(code, "Zeitüberschreitung" if code is None and "Zeitüberschreitung" in stderr else "Fehler")
        result[service_column_name("QPDF-Meldungen")] = (stderr or (stdout if code not in (0, None) else ""))[:MAX_CAPTURE_CHARS]
        linearized = re.search(r"File is (not )?linearized", stdout, flags=re.I)
        if linearized:
            result[service_column_name("QPDF-linearisiert")] = "Nein" if linearized[1] else "Ja"
    else:
        result[service_column_name("QPDF-Prüfstatus")] = "Nicht verfügbar"
    if depth < 3:
        return result
    pdfinfo = str(paths.get("pdfinfo", ""))
    info_ok = fonts_ok = images_ok = False
    if pdfinfo:
        output, error, status = _run(pdfinfo, [str(local_pdf)])
        if status == 0:
            info = _info_values(output)
            result[service_column_name("Tagged PDF")] = _yes_no(info.get("tagged", ""))
            result[service_column_name("Formular")] = info.get("form", "")
            result[service_column_name("JavaScript vorhanden")] = _yes_no(info.get("javascript", ""))
            if "linearized" in info and not result.get(service_column_name("QPDF-linearisiert")):
                result[service_column_name("QPDF-linearisiert")] = _yes_no(info["linearized"])
            info_ok = True
        else:
            result[service_column_name("Poppler-Prüfstatus")] = "Zeitüberschreitung" if status is None and "Zeitüberschreitung" in error else "Fehler"
    fonts = str(paths.get("pdffonts", ""))
    if fonts:
        output, _error, status = _run(fonts, [str(local_pdf)])
        if status == 0:
            result[service_column_name("Anzahl Schriftarten")], result[service_column_name("Nicht eingebettete Schriftarten")], result[service_column_name("Schriftarten ohne ToUnicode")] = _font_counts(output)
            fonts_ok = True
    images = str(paths.get("pdfimages", ""))
    if images:
        output, _error, status = _run(images, ["-list", str(local_pdf)])
        if status == 0:
            result[service_column_name("Anzahl Bilder")], result[service_column_name("Minimale Bildauflösung (DPI)")], result[service_column_name("Maximale Bildauflösung (DPI)")] = _image_dpi(output)
            images_ok = True
    result.setdefault(service_column_name("Poppler-Prüfstatus"), "OK" if all((info_ok, fonts_ok, images_ok)) else
                      "Teilweise" if any((info_ok, fonts_ok, images_ok)) else
                      "Nicht verfügbar" if not any((pdfinfo, fonts, images)) else "Fehler")
    if depth >= 4:
        pdfsig = str(paths.get("pdfsig", ""))
        if pdfsig:
            # Только локальная целостность: без проверки цепочки сертификатов,
            # OCSP и загрузки сертификатов через AIA. При неизвестных опциях
            # не повторяем запуск с небезопасными настройками по умолчанию.
            output, error, status = _run(pdfsig, ["-nocert", "-no-ocsp", str(local_pdf)])
            result.update(_signature_result(output, error, status))
        else:
            result[service_column_name("Signaturprüfung")] = "Nicht verfügbar"
    return result
