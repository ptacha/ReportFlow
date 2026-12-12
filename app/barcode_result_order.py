"""Bounded-memory, input-ordered PDF rows from completion-ordered workers.

Slow early PDFs must not block later workers. Finished results are kept on disk
until earlier PDF rows are available, rather than accumulating in RAM.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator


class BarcodeResultOrder:
    def __init__(self, spool_directory: Path):
        self._directory = spool_directory
        self._next_position = 1
        self._deferred: set[int] = set()

    def accept(self, position: int, rows: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
        """Yield newly contiguous rows, storing out-of-order rows on disk."""
        if position < self._next_position or position in self._deferred:
            raise ValueError(f"PDF-Ergebnis doppelt empfangen: {position}")
        if position != self._next_position:
            deferred_path = self._directory / f"{position}.json"
            with deferred_path.open("w", encoding="utf-8") as handle:
                json.dump(rows, handle, ensure_ascii=False)
            self._deferred.add(position)
            return

        yield rows
        self._next_position += 1
        while self._next_position in self._deferred:
            deferred_path = self._directory / f"{self._next_position}.json"
            with deferred_path.open("r", encoding="utf-8") as handle:
                buffered_rows = json.load(handle)
            deferred_path.unlink()
            self._deferred.remove(self._next_position)
            yield buffered_rows
            self._next_position += 1

    def assert_complete(self, total: int) -> None:
        if self._deferred or self._next_position != total + 1:
            raise RuntimeError("PDF-Ergebnisse sind unvollständig")
