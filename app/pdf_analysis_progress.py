"""PDF analysis status from scheduler events, without querying source files."""
from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any

from .barcode_progress import barcode_source_label
from .system_columns import LESESTATUS
from .zip_pdf_source import PdfSource


PDF_STATUS_INTERVAL_SECONDS = 10.0


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class PdfAnalysisProgress:
    """Observe actual completions even when results are yielded in input order.

    A submitted job may still await a process or network access. Its status is
    deliberately described as an outstanding result, never an opened file or
    a particular reader/tool stage. All callbacks run in the scheduler thread.
    """

    def __init__(
        self,
        sources: list[PdfSource],
        *,
        log: Callable[[str], None],
        report: Callable[[int, int, str], None],
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.sources = sources
        self.log = log
        self.report = report
        self.clock = clock if clock is not None else time.monotonic
        self.total = len(sources)
        self.completed = 0
        self.pending: dict[int, float] = {}
        self.last_completion = self.clock()
        self.last_status = self.last_completion

    def start(self) -> None:
        self.last_completion = self.last_status = self.clock()
        self.log(f"PDF-Analyse gestartet: {self.total} Dateien")
        self.report(0, self.total, f"PDF-Analyse: 0/{self.total}")

    def __call__(self, event: str, position: int, result: Any) -> None:
        now = self.clock()
        if event == "submitted":
            self.pending[position] = now
            source = self.sources[position - 1]
            self.log(
                f"PDF-Analyse: Datei {position}/{self.total} eingeplant | "
                f"{barcode_source_label(source)}"
            )
            self.report(
                self.completed, self.total,
                f"PDF-Analyse: {self.completed}/{self.total} | Ausstehend: {source.name}",
            )
        elif event == "completed":
            self.pending.pop(position)
            self.completed += 1
            self.last_completion = self.last_status = now
            row, ok = result[:2]
            status = str(row.get(LESESTATUS) or ("Erfolgreich" if ok else "Fehler"))
            source = self.sources[position - 1]
            self.log(
                f"PDF-Analyse: Datei {position}/{self.total} abgeschlossen | "
                f"{status} | {barcode_source_label(source)}"
            )
            self.report(
                self.completed, self.total,
                f"PDF-Dateien analysiert: {self.completed}/{self.total} | {source.name}",
            )
        elif event == "waiting" and self.pending and now - self.last_status >= PDF_STATUS_INTERVAL_SECONDS:
            self.last_status = now
            position = next(iter(self.pending))
            source = self.sources[position - 1]
            self.log(
                f"PDF-Analyse: {self.completed}/{self.total} Dateien abgeschlossen; "
                f"{len(self.pending)} Ergebnisse ausstehend; "
                f"seit {_duration(now - self.last_completion)} ohne weiteres Ergebnis | "
                f"Datei {position}/{self.total}: {barcode_source_label(source)} "
                f"(ausstehend seit {_duration(now - self.pending[position])})"
            )
            self.report(
                self.completed, self.total,
                f"PDF-Analyse: {self.completed}/{self.total} | Ausstehend: {source.name} "
                f"({_duration(now - self.pending[position])})",
            )

    def finishing(self) -> None:
        self.log("Speichern der PDF-Analyseergebnisse...")
        self.report(0, 0, "Speichern der PDF-Ergebnisse...")
