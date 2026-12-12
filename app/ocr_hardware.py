"""Hardware requirements for raster OCR in ReportFlow on Windows."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from functools import lru_cache
from struct import Struct
import sys

from .core.memory_guard import GIB


MIN_INSTALLED_RAM_BYTES = 64 * GIB
MIN_PHYSICAL_CORES = 8
MIN_LOGICAL_PROCESSORS = 16
RASTER_OCR_REQUIREMENTS = (
    f"Bildbasierte Texterkennung erfordert mindestens {MIN_INSTALLED_RAM_BYTES // GIB} GB installierten RAM, "
    f"{MIN_PHYSICAL_CORES} physische Prozessorkerne und {MIN_LOGICAL_PROCESSORS} logische Prozessoren"
)

_PROCESSOR_CORE = 0
_ALL_PROCESSOR_GROUPS = 0xFFFF
_PROCESSOR_RECORD_HEADER = Struct("<II")


@dataclass(frozen=True)
class RasterOcrHardware:
    installed_ram_bytes: int | None = None
    physical_cores: int | None = None
    logical_processors: int | None = None


def _count_core_records(data: bytes) -> int | None:
    offset = count = 0
    header_size = _PROCESSOR_RECORD_HEADER.size
    while offset + header_size <= len(data):
        relationship, record_size = _PROCESSOR_RECORD_HEADER.unpack_from(data, offset)
        if relationship != _PROCESSOR_CORE or not header_size < record_size <= len(data) - offset:
            return None
        offset += record_size
        count += 1
    return count if offset == len(data) and count else None


def _physical_core_count(kernel) -> int | None:
    size = ctypes.c_uint32()
    kernel.GetLogicalProcessorInformationEx(_PROCESSOR_CORE, None, ctypes.byref(size))
    if size.value <= _PROCESSOR_RECORD_HEADER.size:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if not kernel.GetLogicalProcessorInformationEx(_PROCESSOR_CORE, buffer, ctypes.byref(size)):
        return None
    if size.value > ctypes.sizeof(buffer):
        return None
    return _count_core_records(buffer.raw[:size.value])


@lru_cache(maxsize=1)
def _probe_hardware() -> RasterOcrHardware:
    if sys.platform != "win32":
        return RasterOcrHardware()
    try:
        kernel = ctypes.windll.kernel32
        installed_kib = ctypes.c_uint64()
        installed = kernel.GetPhysicallyInstalledSystemMemory(ctypes.byref(installed_kib))
        logical_processors = kernel.GetActiveProcessorCount(_ALL_PROCESSOR_GROUPS)
        return RasterOcrHardware(
            installed_kib.value * 1024 if installed else None,
            _physical_core_count(kernel),
            logical_processors if logical_processors > 0 else None,
        )
    except (AttributeError, OSError, ValueError):
        return RasterOcrHardware()


def raster_ocr_available() -> bool:
    hardware = _probe_hardware()
    return (
        (hardware.installed_ram_bytes or 0) >= MIN_INSTALLED_RAM_BYTES
        and (hardware.physical_cores or 0) >= MIN_PHYSICAL_CORES
        and (hardware.logical_processors or 0) >= MIN_LOGICAL_PROCESSORS
    )
