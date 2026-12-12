from __future__ import annotations

import struct
import sys
import types
from pathlib import Path

import main
from app import branding

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "app" / "ui" / "assets"


def test_new_version_icon_notice_and_exe_build_resource():
    assert branding.APP_VERSION == "7.5.1.2"
    assert branding.APP_ICON_NOTICE == dict(branding.APP_COPYRIGHT_SECTIONS)["Programmsymbol"]
    assert "KI-gestützter" in branding.APP_ICON_NOTICE
    source = (ROOT / "build_windows.bat").read_text("utf-8")
    assert '--icon "app\\ui\\assets\\reportflow_icon.ico"' in source
    assert '--add-data "app\\ui\\assets;app\\ui\\assets"' in source


def test_app_icon_assets_are_png_with_alpha_and_multiresolution_ico():
    png = (ASSETS / "reportflow_icon.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert png[12:16] == b"IHDR"
    width, height, depth, color_type = struct.unpack_from(">IIBB", png, 16)
    assert width == height and width >= 1024
    assert depth == 8 and color_type == 6  # 8-bit RGBA

    ico = (ASSETS / "reportflow_icon.ico").read_bytes()
    _, kind, count = struct.unpack_from("<HHH", ico)
    assert kind == 1 and count >= 6
    sizes = set()
    for offset in range(6, 6 + count * 16, 16):
        w, h = ico[offset], ico[offset + 1]
        sizes.add((w or 256, h or 256))
    assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= sizes


def test_emergency_handler_shows_once_and_requests_exit_from_gui_thread(monkeypatch, tmp_path):
    exit_requests: list[str] = []
    dialogs: list[str] = []
    logs: list[str] = []

    class FakeSignal:
        def emit(self):
            exit_requests.append("queued")

    class FakeApp:
        emergencyExitRequested = FakeSignal()

    fake_qt_widgets = types.ModuleType("PySide6.QtWidgets")
    fake_qt_widgets.QApplication = type("QApplication", (), {"instance": staticmethod(lambda: FakeApp())})
    fake_qt = types.ModuleType("PySide6")
    fake_qt.QtWidgets = fake_qt_widgets
    monkeypatch.setitem(sys.modules, "PySide6", fake_qt)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", fake_qt_widgets)
    monkeypatch.setattr(main, "show_fatal_error", dialogs.append)
    monkeypatch.setattr(main, "write_startup_error", lambda details: logs.append(details) or tmp_path / "startup_error.log")
    monkeypatch.setattr(main, "_FATAL_ERROR_ACTIVE", False)

    error = RuntimeError("geplanter Testfehler")
    try:
        main.trigger_emergency_shutdown(RuntimeError, error)
        main.trigger_emergency_shutdown(RuntimeError, error)
        assert len(dialogs) == 1
        assert "Klicken Sie auf OK" in dialogs[0]
        assert "geplanter Testfehler" in dialogs[0]
        assert len(logs) == 1 and "geplanter Testfehler" in logs[0]
        assert exit_requests == ["queued"]
    finally:
        main._FATAL_ERROR_ACTIVE = False


def test_emergency_shutdown_text_uses_native_system_dialog():
    source = (ROOT / "main.py").read_text("utf-8")
    assert "ctypes.windll.user32.MessageBoxW" in source
    assert "emergencyExitRequested = Signal()" in source
    assert "Qt.ConnectionType.QueuedConnection" in source
    assert "self.exit(1)" in source
    assert "threading.excepthook = handle_thread_exception" in source
    assert "sys.excepthook = handle_unhandled_exception" in source
