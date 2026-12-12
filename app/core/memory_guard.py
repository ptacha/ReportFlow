from __future__ import annotations

import ctypes
import sys

# A soft guard for running several CPU-heavy PDF scans on 16 GiB machines.
# These are estimates, not guarantees about a PDF's peak memory consumption.
GIB = 1024 ** 3
MIB = 1024 ** 2
RESERVED_RAM_BYTES = 2 * GIB
WORKER_BUDGET_BYTES = 512 * MIB


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def available_physical_ram_bytes() -> int | None:
    """Query physically available memory on Windows without extra packages.

    Return None when unavailable; the executor then uses the chosen worker
    count without pretending to have measured the machine's resources.
    """
    if sys.platform != "win32":
        return None
    try:
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.ullAvailPhys)
    except (AttributeError, OSError, ValueError):
        return None


def safe_worker_limit(requested: int, free_bytes: int | None) -> int:
    """Cap concurrent operations while reserving space for Windows and GUI."""
    requested = max(1, int(requested))
    if free_bytes is None:
        return requested
    if free_bytes <= RESERVED_RAM_BYTES:
        return 1
    budget = (free_bytes - RESERVED_RAM_BYTES) // WORKER_BUDGET_BYTES
    return max(1, min(requested, budget))


def allow_next_submission(free_bytes: int | None, outstanding: int) -> bool:
    """Pause queue refills if memory is low and other jobs are still active.

    Permit one job if nothing is pending to avoid a permanently stalled run
    when other software occupies RAM or workers retain allocations in memory.
    """
    return outstanding == 0 or free_bytes is None or free_bytes >= RESERVED_RAM_BYTES + WORKER_BUDGET_BYTES
