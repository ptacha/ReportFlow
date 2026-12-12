"""Windows OCR with bounded batch execution and cancellation."""
from __future__ import annotations

from dataclasses import dataclass
from functools import partial
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
import time
from typing import Callable

from .core.execution import ScenarioCancelled


@dataclass(frozen=True)
class TextLine:
    text: str
    box: tuple[float, float, float, float]
    parts: tuple[TextLine, ...] = ()
    confidence: float | None = None


@dataclass(frozen=True)
class OcrPage:
    lines: tuple[TextLine, ...] = ()
    source: str = ""
    language: str = ""
    status: str = ""
    message: str = ""
    text_angle: float | None = None
    has_orientation_metadata: bool = False


@dataclass(frozen=True)
class OcrImage:
    path: Path
    dpi: int
    pdf_raster: bool = False


@dataclass(frozen=True)
class OcrRasterConfig:
    max_side: int
    prefers_bitmap_files: bool


class OcrUnavailable(RuntimeError):
    pass


_WINDOWS_HELPER = Path(__file__).with_name("native_ocr.ps1")
_PROCESS_STARTUP_SECONDS = 25
_PAGE_SECONDS = 45
OCR_BATCH_SIZE = 6


def _run_ocr(args: list[str | Path], seconds: int, check: Callable[[], None]) -> bytes:
    check()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            [str(arg) for arg in args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags,
        )
    except OSError as exc:
        raise RuntimeError(f"Texterkennung konnte nicht gestartet werden: {exc}") from exc
    deadline = time.monotonic() + seconds
    with process:
        try:
            while True:
                check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Zeitlimit der Texterkennung überschritten")
                try:
                    stdout, stderr = process.communicate(timeout=min(0.25, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.communicate()
            raise
    if process.returncode:
        detail = (stderr or stdout).decode("utf-8-sig", errors="replace").strip()[-1000:]
        raise RuntimeError(f"Texterkennung fehlgeschlagen ({process.returncode}): {detail}")
    return stdout


class _WindowsOcr:
    name = "Windows OCR"
    shares_orientation_ocr = True
    prefers_bitmap_files = True

    def __init__(self, work_dir: Path, check: Callable[[], None], *, word_positions: bool) -> None:
        if os.name != "nt":
            raise OcrUnavailable("Windows OCR ist nur unter Windows verfügbar")
        self.check = check
        self.word_positions = word_positions
        self.powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.work_dir = work_dir
        if not self.powershell.is_file() or not _WINDOWS_HELPER.is_file():
            raise OcrUnavailable("Windows PowerShell 5.1 oder der mitgelieferte OCR-Helfer fehlt")
        reply = self._request([])
        self.language = reply["language"]
        self.supports_bitmap_rotation = reply.get("bitmapRotation") is True
        max_side = reply.get("maxSide")
        if type(max_side) is not int or max_side < 32:
            raise OcrUnavailable("Windows OCR hat ungültige Größeninformationen geliefert")
        self.max_side = max_side

    def _request(self, images: list[OcrImage], *, orientation: bool = False,
                 rotations: tuple[int, ...] = ()) -> dict:
        with TemporaryDirectory(prefix="windows-ocr-", dir=self.work_dir) as request_dir:
            manifest = Path(request_dir) / "request.json"
            payload = {
                "files": [str(image.path) for image in images],
                "wordPositions": self.word_positions or orientation, "textAngle": orientation,
            }
            if rotations:
                payload["bitmapRotations"] = rotations
            manifest.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            stdout = _run_ocr([
                self.powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Mta",
                "-ExecutionPolicy", "RemoteSigned", "-File", _WINDOWS_HELPER, "-RequestFile", manifest,
            ], _PROCESS_STARTUP_SECONDS + _PAGE_SECONDS * len(images), self.check)
        try:
            reply = json.loads(stdout.decode("utf-8-sig"))
        except (UnicodeError, ValueError) as exc:
            raise RuntimeError("Ungültige Antwort von Windows OCR") from exc
        if not isinstance(reply, dict):
            raise RuntimeError("Ungültige Antwort von Windows OCR")
        if not reply.get("ok"):
            if reply.get("kind") == "language":
                languages = reply.get("languages") or []
                installed = ", ".join(str(language) for language in languages) or "keine"
                raise OcrUnavailable(f"Kein Windows-OCR-Sprachpaket für Deutsch oder Englisch verfügbar. Installiert: {installed}")
            raise RuntimeError("Windows OCR: " + str(reply.get("detail", "Unbekannter Fehler")))
        language = reply.get("language")
        if not isinstance(language, str) or language.partition("-")[0].casefold() not in {"de", "en"}:
            raise OcrUnavailable("Windows OCR hat ungültige Sprachinformationen geliefert")
        return reply

    def recognize(self, images: list[OcrImage], *, orientation: bool = False,
                  rotations: tuple[int, ...] = ()) -> list[OcrPage]:
        reply = self._request(images, orientation=orientation, rotations=rotations)
        pages = reply.get("pages")
        if not isinstance(pages, list) or len(pages) != len(images) or not all(isinstance(page, dict) for page in pages):
            raise RuntimeError("Unvollständige Seitenantwort von Windows OCR")
        language = reply["language"]
        result = []
        for page in pages:
            if page.get("error"):
                result.append(OcrPage(source=self.name, language=language, status="Fehler", message=str(page["error"])))
                continue
            lines = []
            for item in page.get("lines", []):
                line = _windows_text_line(item)
                if line.text:
                    lines.append(line)
            angle = page.get("textAngle")
            text_angle = float(angle) if type(angle) in (int, float) and math.isfinite(angle) else None
            metadata = orientation and "textAngle" in page and all(line.parts for line in lines)
            result.append(OcrPage(tuple(lines), self.name, language, text_angle=text_angle,
                                  has_orientation_metadata=metadata))
        return result


def _windows_text_line(item: dict, *, include_words: bool = True) -> TextLine:
    try:
        box = tuple(float(value) for value in item["box"])
        text = str(item["text"]).strip()
        words = tuple(_windows_text_line(word, include_words=False) for word in item.get("words", ())) if include_words else ()
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Ungültige Wortpositionen von Windows OCR") from exc
    if len(box) != 4 or not all(math.isfinite(value) for value in box):
        raise RuntimeError("Ungültige Wortpositionen von Windows OCR")
    return TextLine(text, box, tuple(word for word in words if word.text))


class LocalOcr:
    """Probe Windows OCR only when a raster is needed."""

    def __init__(self, *, work_dir: Path, check: Callable[[], None], word_positions: bool = False,
                 engine: str = "windows", app_dir: Path | None = None, parallel: bool = False) -> None:
        # Older source callers can still pass provider options. The raster backend is fixed.
        self.work_dir = work_dir
        self.check = check
        self.word_positions = word_positions
        self.backend: _WindowsOcr | None = None
        self._probe_error: str | None = None
        self._selection_lock = Lock()

    def _select(self) -> _WindowsOcr:
        with self._selection_lock:
            if self.backend is None and self._probe_error is None:
                self.check()
                try:
                    self.backend = _WindowsOcr(self.work_dir, self.check, word_positions=self.word_positions)
                except ScenarioCancelled:
                    raise
                except (OSError, RuntimeError, UnicodeError) as exc:
                    self._probe_error = str(exc)
            if self.backend is None:
                raise OcrUnavailable(self._probe_error)
            return self.backend

    @property
    def max_side(self) -> int:
        return self._select().max_side

    @property
    def raster_config(self) -> OcrRasterConfig:
        backend = self._select()
        return OcrRasterConfig(backend.max_side, getattr(backend, "prefers_bitmap_files", False))

    def recognize(self, images: list[OcrImage]) -> list[OcrPage]:
        return self._recognize(images, orientation=False)

    def recognize_with_orientation_metadata(self, images: list[OcrImage]) -> list[OcrPage]:
        """Ask Windows for richer output without changing the primary OCR task."""
        return self._recognize(images, orientation=False, orientation_metadata=True)

    def windows_orientation_reader(self, *, bitmap_rotation: bool = False) -> Callable[..., list[OcrPage]] | None:
        """Keep every angle in a comparison on the same Windows provider."""
        with self._selection_lock:
            backend = self.backend
        capability = "supports_bitmap_rotation" if bitmap_rotation else "shares_orientation_ocr"
        if backend is not None and getattr(backend, capability, False):
            return partial(backend.recognize, orientation=True)
        return None

    def recognize_orientation(self, images: list[OcrImage]) -> list[OcrPage]:
        """Use comparable word positions and OCR results for rotated images."""
        return self._recognize(images, orientation=True)

    def _recognize(self, images: list[OcrImage], *, orientation: bool,
                   orientation_metadata: bool = False) -> list[OcrPage]:
        if not images:
            return []
        try:
            backend = self._select()
            if orientation_metadata and getattr(backend, "shares_orientation_ocr", False):
                return self._read_with_orientation_metadata(backend, images)
            return backend.recognize(images, orientation=orientation)
        except ScenarioCancelled:
            raise
        except OcrUnavailable as exc:
            return [OcrPage(status="OCR nicht verfügbar", message=str(exc)) for _image in images]
        except RuntimeError as exc:
            return [OcrPage(status="Fehler", message=str(exc)) for _image in images]

    @staticmethod
    def _read_with_orientation_metadata(backend: _WindowsOcr, images: list[OcrImage]) -> list[OcrPage]:
        # An optional word-position or angle read must not make basic OCR fail.
        try:
            results = backend.recognize(images, orientation=True)
        except ScenarioCancelled:
            raise
        except (OSError, ValueError, RuntimeError):
            return backend.recognize(images, orientation=False)
        failed = [index for index, page in enumerate(results) if page.status]
        if failed:
            try:
                ordinary = backend.recognize([images[index] for index in failed], orientation=False)
            except ScenarioCancelled:
                raise
            except (OSError, ValueError, RuntimeError):
                return results
            for index, page in zip(failed, ordinary, strict=True):
                results[index] = page
        return results
