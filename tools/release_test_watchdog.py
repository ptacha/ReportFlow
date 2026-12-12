"""Диагностика зависшего теста; используется только release-контроллером."""
from __future__ import annotations

import faulthandler
import math
import os
import sys
import threading


def timeout_seconds(variable: str, default: float) -> float:
    try:
        value = float(os.environ.get(variable, str(default)))
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0 else default


class TestWatchdog:
    """Имя теста печатается до запуска, стек записывается до остановки воркера."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self._timer = None
        self._lock = threading.Lock()
        self._node = ""
        self._generation = 0
        self._stream = sys.__stderr__ or sys.stderr

    def pytest_runtest_logstart(self, nodeid, location) -> None:
        self.stop()
        with self._lock:
            self._node = nodeid
            self._generation += 1
            generation = self._generation
            self._timer = threading.Timer(self.timeout, self._expired, args=(generation, nodeid))
            self._timer.daemon = True
            self._timer.start()
        print(f"GUI-Test beginnt: {nodeid}", flush=True)

    def pytest_runtest_logfinish(self, nodeid, location) -> None:
        self.stop()

    def pytest_sessionfinish(self, session, exitstatus) -> None:
        self.stop()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._node = ""
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()

    def _expired(self, generation: int, nodeid: str) -> None:
        with self._lock:
            if generation != self._generation or nodeid != self._node:
                return
            try:
                print(f"\nTIMEOUT: {nodeid} (mehr als {self.timeout:g} Sekunden)",
                      file=self._stream, flush=True)
                faulthandler.dump_traceback(file=self._stream, all_threads=True)
            finally:
                # После зависшего Qt-теста не продолжаем работу в повреждённом процессе.
                # Родитель зарегистрирует код 124 и выполнит остальные файлы тестов.
                os._exit(124)
