from __future__ import annotations

import sys
from pathlib import Path

import pytest

import main
from app.qt_callback_guard import capture_qt_callback_exceptions

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_application_writes_logs_only_under_neighboring_logs_folder(tmp_path, monkeypatch):
    """Runtime diagnostics stay next to the EXE, but not loose in its root."""
    app_dir = tmp_path / "dist" / "ReportFlow"
    app_dir.mkdir(parents=True)
    local = tmp_path / "local-app-data"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(main, "is_frozen", lambda: True)
    monkeypatch.setattr(main, "application_dir", lambda: app_dir)

    path = main.startup_log_path()
    assert path == app_dir / "logs" / "startup_error.log"
    assert not path.exists(), "Resolving a diagnostic path must not create a false log"
    assert not (app_dir / "startup_error.log").exists()
    assert not (app_dir / "crash_error.log").exists()

    reported = main.write_startup_error("Simulated startup error")
    assert reported == path
    assert "Simulated startup error" in reported.read_text(encoding="utf-8")
    assert [item.name for item in app_dir.iterdir()] == ["logs"]
    assert not (local / "ReportFlow" / "logs").exists()
    assert path.with_name("crash_error.log").parent == path.parent


def test_qt_callback_exceptions_are_recorded_and_previous_hook_is_restored():
    original = sys.excepthook
    with capture_qt_callback_exceptions() as failures:
        try:
            raise RuntimeError("Deliberate Qt callback failure")
        except RuntimeError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
        assert len(failures) == 1
        assert "Deliberate Qt callback failure" in failures[0]
    assert sys.excepthook is original


def test_qt_callback_guard_restores_hook_if_user_code_raises():
    original = sys.excepthook
    with pytest.raises(ValueError, match="test cleanup"):
        with capture_qt_callback_exceptions():
            raise ValueError("test cleanup")
    assert sys.excepthook is original


def test_gui_checks_fail_on_queued_qt_exceptions():
    soak = (ROOT / "tools" / "gui_soak_test.py").read_text(encoding="utf-8")
    smoke = (ROOT / "app" / "gui_smoke.py").read_text(encoding="utf-8")
    step_chain = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    assert "with capture_qt_callback_exceptions() as errors:" in soak
    assert "if errors:" in soak and "return 1" in soak
    assert "with capture_qt_callback_exceptions() as callback_errors:" in smoke
    assert "if callback_errors:" in smoke
    assert "self._line_mode_fit_timer = QTimer(self)" in step_chain
    assert "QTimer.singleShot(0, self._fit_line_mode_bar_to_column)" not in step_chain
    assert "QTimer.singleShot(0, self.update)" not in step_chain


def test_deleted_step_chain_cancels_queued_layout_timer_under_gc():
    pytest.importorskip("PySide6", reason="Requires actual Qt widgets and deferred-delete handling")
    import gc
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid
    from app.ui.step_chain import StepChainWidget

    app = QApplication.instance() or QApplication(["reportflow-line-mode-deletion-test"])
    with capture_qt_callback_exceptions() as failures:
        for _ in range(30):
            widget = StepChainWidget()
            widget.resize(730, 540)
            widget.show()
            widget._queue_line_mode_fit()
            timer = widget._line_mode_fit_timer
            widget.close()
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            gc.collect()
            app.processEvents()
            assert not isValid(widget)
            assert not isValid(timer)
            widget._fit_line_mode_bar_to_column()  # no-op even if invoked late
        app.processEvents()
    assert not failures, "\n".join(failures)
