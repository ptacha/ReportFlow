from __future__ import annotations

"""Shared pytest cleanup helpers.

The release runner already isolates GUI files and disables cyclic GC in their worker.
This fixture additionally asks Qt to process deferred deletes after every test so native
widgets do not accumulate inside even that short-lived file process.
"""

import sys

import pytest


@pytest.fixture(autouse=True)
def _capable_raster_ocr_hardware(monkeypatch):
    # Keep OCR behavior tests independent of the hardware running pytest.
    from app import ocr_hardware

    hardware = ocr_hardware.RasterOcrHardware(64 * 1024 ** 3, 8, 16)
    monkeypatch.setattr(ocr_hardware, "_probe_hardware", lambda: hardware)


@pytest.fixture(autouse=True)
def _release_qt_widget_cleanup():
    yield

    if "PySide6.QtWidgets" not in sys.modules:
        return

    try:
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication
    except Exception:
        return

    app = QApplication.instance()
    if app is None:
        return

    for widget in list(app.topLevelWidgets()):
        try:
            widget.close()
            widget.deleteLater()
        except RuntimeError:
            # The C++ instance can already have been deleted by its test.
            continue

    try:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    except RuntimeError:
        pass
