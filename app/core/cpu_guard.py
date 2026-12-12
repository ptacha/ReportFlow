"""Windows system-wide CPU load, sampled without additional dependencies."""
from __future__ import annotations

import ctypes
import sys
import time


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _as_ticks(value: _FileTime) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


class CpuLoadMonitor:
    def __init__(self, minimum_interval: float = 1.0):
        self.minimum_interval = minimum_interval
        self.last_snapshot: tuple[float, int, int, int] | None = None
        self.cached: float | None = None

    def sample(self) -> float | None:
        if sys.platform != "win32":
            return None
        now = time.monotonic()
        if self.last_snapshot and now - self.last_snapshot[0] < self.minimum_interval:
            return self.cached
        idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
        try:
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return self.cached
        except (AttributeError, OSError, ValueError):
            return self.cached
        current = (now, _as_ticks(idle), _as_ticks(kernel), _as_ticks(user))
        previous = self.last_snapshot
        self.last_snapshot = current
        if previous is None:
            return self.cached
        idle_delta = current[1] - previous[1]
        total_delta = (current[2] - previous[2]) + (current[3] - previous[3])
        if total_delta > 0 and 0 <= idle_delta <= total_delta:
            self.cached = max(0.0, min(100.0, 100.0 * (total_delta - idle_delta) / total_delta))
        return self.cached
