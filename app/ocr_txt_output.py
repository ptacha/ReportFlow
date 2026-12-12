"""Publish UTF-8 page text one complete document at a time."""
from __future__ import annotations

from pathlib import Path
import re

from .core.output_directories import publish_new_directory


_INVALID_COMPONENT = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED_COMPONENT = re.compile(
    r"^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\.|$)", re.IGNORECASE,
)


def _document_basename(name: str) -> str:
    stem = name.rpartition(".")[0] if "." in name else name
    cleaned = _INVALID_COMPONENT.sub("_", stem).strip(" .") or "Dokument"
    if _RESERVED_COMPONENT.match(cleaned):
        cleaned = "_" + cleaned
    # Leave space for numeric suffixes and count the byte limit on POSIX too.
    return cleaned.encode("utf-8", errors="ignore")[:180].decode("utf-8", errors="ignore").rstrip(". ") or "Dokument"


class OcrTextWriter:
    def __init__(self, staging: Path, destination: Path):
        self.destination = destination
        self.staging = staging / "export"
        self.document = staging / "document"
        self.pages = 0
        self._published = False
        self._names: set[str] = set()
        self._next_suffix: dict[str, int] = {}

    def write_page(self, number: int, page_count: int | None, text: str) -> None:
        if not self.pages:
            self.document.mkdir()
        digits = max(4, len(str(page_count or number)))
        with (self.document / f"{number:0{digits}d}.txt").open("x", encoding="utf-8", newline="\n") as output:
            output.write(text)
        self.pages += 1

    def publish_document(self, name: str) -> int:
        if not self.pages:
            return 0
        basename = _document_basename(name)
        key = basename.casefold()
        candidate = basename
        if key in self._names:
            number = self._next_suffix.get(key, 2)
            candidate = f"{basename}_{number}"
            while candidate.casefold() in self._names:
                number += 1
                candidate = f"{basename}_{number}"
            self._next_suffix[key] = number + 1

        if self._published:
            if not self.destination.is_dir() or self.destination.is_symlink() or self.destination.is_junction():
                raise OSError(f"OCR-Textexport: Der Ausgabeordner wurde geändert: {self.destination}")
            publish_new_directory(self.document, self.destination / candidate)
        else:
            self.staging.mkdir()
            self.document.rename(self.staging / candidate)
            publish_new_directory(self.staging, self.destination)
            self._published = True
        self._names.add(candidate.casefold())
        count = self.pages
        self.pages = 0
        return count
