from struct import pack

import pytest

from app import ocr_hardware
from app.core.memory_guard import GIB
from app.ocr_hardware import RasterOcrHardware


@pytest.mark.parametrize(("hardware", "available"), [
    (RasterOcrHardware(64 * GIB, 8, 16), True),
    (RasterOcrHardware(64 * GIB, 10, 16), True),
    (RasterOcrHardware(128 * GIB, 16, 32), True),
    (RasterOcrHardware(64 * GIB - 1, 16, 32), False),
    (RasterOcrHardware(128 * GIB, 7, 16), False),
    (RasterOcrHardware(128 * GIB, 8, 15), False),
    (RasterOcrHardware(64 * GIB, 8, None), False),
    (RasterOcrHardware(), False),
])
def test_raster_ocr_requires_all_three_hardware_minimums(monkeypatch, hardware, available):
    monkeypatch.setattr(ocr_hardware, "_probe_hardware", lambda: hardware)
    assert ocr_hardware.raster_ocr_available() is available


def test_ignores_record_payload_and_rejects_truncated_topology():
    first = pack("<II", 0, 16) + bytes(8)
    second = pack("<II", 0, 24) + bytes(16)
    assert ocr_hardware._count_core_records(first + second) == 2
    assert ocr_hardware._count_core_records(first + second[:-1]) is None
    assert ocr_hardware._count_core_records(first + b"x") is None
    assert ocr_hardware._count_core_records(pack("<II", 0, 8)) is None
