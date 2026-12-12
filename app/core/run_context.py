from __future__ import annotations

import shutil
from threading import Thread
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
import multiprocessing
from typing import Any, Callable, Iterable, Iterator

import pandas as pd

from .execution import ScenarioCancelled
from .diagnostics import log_ignored_exception
from .memory_guard import available_physical_ram_bytes
from .adaptive_workers import AdaptiveWorkers
from .cpu_guard import CpuLoadMonitor
from ..disk_table import RunTableStore


def _remove_cancelled_run_cache(cache_path: Path) -> None:
    """Delete cancelled intermediate data after the worker releases SQLite connections."""
    try:
        if cache_path.is_dir():
            shutil.rmtree(cache_path)
    except OSError as exc:
        log_ignored_exception(f"Abgebrochener Lauf-Zwischenspeicher konnte nicht gelöscht werden: {cache_path}", exc)


class RunContextMixin:
    def _init_table_store(self) -> None:
        # A new SQLite work database for each execution. Never reuse an interrupted run.
        directory = self.repository.cache_dir(self.scenario_id) / self.run_id
        directory.mkdir(parents=True, exist_ok=True)
        database = directory / "pipeline.sqlite"
        self.table_store = RunTableStore(database, chunk_size=self.chunk_size)
        self.resource_scope.add_closer(self.table_store.close)
        logs = self.repository.logs_dir(self.scenario_id)
        logs.mkdir(parents=True, exist_ok=True)
        self.execution_log_path = logs / f"{self.run_id}.log"
        self.error_log_path = logs / f"{self.run_id}_error.log"
        self._log(f"Ausführungsprotokoll: {self.execution_log_path}")
        self._log(f"Zwischenspeicher: SQLite auf Datenträger; Zeilen pro Block: {self.chunk_size}")
        self._log(f"Parallele Verarbeitung: {self.parallel_workers} Worker")


    def _adaptive_map(
        self, function: Callable[[Any], Any], items: Iterable[Any], *,
        processes: bool, completed_first: bool = False,
        observer: Callable[[str, int, Any], None] | None = None,
        buffer_limit: int | None = None,
    ) -> Iterator[Any]:
        if self.parallel_workers <= 1 or self.preview_mode:
            for index, item in enumerate(items, start=1):
                self._check_cancelled()
                if observer is not None:
                    self._check_cancelled()
                    observer("submitted", index, item)
                result = function(item)
                if observer is not None:
                    self._check_cancelled()
                    observer("completed", index, result)
                yield (index, result) if completed_first else result
            return

        cpu_monitor = CpuLoadMonitor()
        if processes:
            context = multiprocessing.get_context("spawn")
            factory = lambda: ProcessPoolExecutor(max_workers=3, mp_context=context)
        else:
            factory = lambda: ThreadPoolExecutor(max_workers=3, thread_name_prefix="ReportFlow")
        controller = AdaptiveWorkers(
            maximum=self.parallel_workers, executor_factory=factory,
            memory_probe=available_physical_ram_bytes, cpu_probe=cpu_monitor.sample,
            log=self._log, check_cancelled=self._check_cancelled,
        )
        options = {"observer": observer} if observer is not None else {}
        if buffer_limit is not None:
            options["buffer_limit"] = buffer_limit
        yield from controller.map(function, items, completed_first=completed_first, **options)

    def _parallel_map(
        self, function: Callable[[Any], Any], items: Iterable[Any], *,
        observer: Callable[[str, int, Any], None] | None = None,
        buffer_limit: int | None = None,
    ) -> Iterator[Any]:
        """Run ordered I/O with dynamic 3/6/9 concurrency."""
        options = {"observer": observer} if observer is not None else {}
        if buffer_limit is not None:
            options["buffer_limit"] = buffer_limit
        yield from self._adaptive_map(function, items, processes=False, **options)

    def _parallel_process_map(
        self, function: Callable[[Any], Any], items: Iterable[Any], *,
        completed_first: bool = False,
        observer: Callable[[str, int, Any], None] | None = None,
    ) -> Iterator[Any]:
        """Run PDF work with live RAM/CPU-controlled process tiers."""
        options = {"observer": observer} if observer is not None else {}
        yield from self._adaptive_map(function, items, processes=True, completed_first=completed_first, **options)

    def _store(self) -> RunTableStore:
        if self.table_store is None:
            self._init_table_store()
        assert self.table_store is not None
        return self.table_store

    def close(self) -> None:
        if self.table_store is not None and not self.preview_mode and self._last_run_status in {"success", "warning"}:
            try:
                compacted, before_size, after_size = self.table_store.compact_if_worthwhile()
                if compacted:
                    saved_mib = max(0.0, (before_size - after_size) / (1024 * 1024))
                    self._log(f"Zwischenspeicher bereinigt: {saved_mib:.1f} MiB freigegeben")
            except Exception as exc:
                self._log(f"Zwischenspeicher konnte nicht komprimiert werden: {exc}")
        self.resource_scope.close(delete_temporary=True)
        if self.table_store is not None:
            self.table_store.close()
        self.values.clear()
        if self._last_run_status == "cancelled" and not self.preview_mode:
            # Removing a multi-GB SQLite file must never block the Stop button.
            # Keep the JSON execution history/log; discard only the cancelled run's work DB.
            cache_path = self.repository.cache_dir(self.scenario_id) / self.run_id
            if cache_path.is_dir():
                try:
                    Thread(
                        target=_remove_cancelled_run_cache,
                        args=(cache_path,),
                        name="ReportFlow-Cancel-Cleanup",
                        daemon=True,
                    ).start()
                except RuntimeError as exc:
                    log_ignored_exception("Bereinigung des abgebrochenen Laufs konnte nicht gestartet werden", exc)

    def _preview_file_limit(self) -> int | None:
        return (max(1, int(self.preview_file_limit))
                if self.preview_mode and not getattr(self, "full_file_references", False) else None)

    def _preview_file_limit_reached(self, file_count: int) -> bool:
        limit = self._preview_file_limit()
        return limit is not None and int(file_count) >= limit

    def _preview_limit(self) -> int | None:
        return (max(1, int(self.preview_row_limit))
                if self.preview_mode and not getattr(self, "full_file_references", False) else None)

    def _preview_limit_reached(self, row_count: int) -> bool:
        limit = self._preview_limit()
        return limit is not None and int(row_count) >= limit

    def _limit_preview_frame(self, frame: pd.DataFrame) -> pd.DataFrame:
        limit = self._preview_limit()
        if limit is None or len(frame) <= limit:
            return frame
        return frame.head(limit).copy()

    def _check_cancelled(self) -> None:
        if self.cancel_check():
            raise ScenarioCancelled('Ausführung wurde vom Benutzer gestoppt')

    def _report_task_progress(self, current: int, total: int, label: str = "") -> None:
        self.task_progress(
            self.current_step_index,
            max(0, int(current)),
            max(0, int(total)),
            str(label),
        )

    @staticmethod
    def _is_progress_checkpoint(current: int, total: int, interval: int = 25) -> bool:
        return current <= 5 or current >= total or current % max(1, interval) == 0

    def _input(self, step: dict[str, Any], name: str) -> Any:
        reference = step.get("inputs", {}).get(name)
        if not reference:
            return None
        if reference not in self.values:
            raise KeyError(f"Ergebnistabelle nicht gefunden: '{reference}'. Eingabezuordnung prüfen")
        return self.values[reference]

    def _resolve(self, value: str | Path) -> Path:
        return self.paths.resolve_user_path(value)
