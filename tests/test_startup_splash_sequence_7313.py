"""Show scenarios only after the desktop startup animation has completed."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QDialog
from shiboken6 import isValid

from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui import startup_animation as startup


class Workspace(QDialog):
    def __init__(self):
        super().__init__()
        self.open_log = []
        self.show_count = 0
        self.resize(800, 600)

    def open_workspace(self):
        self.open_log.append("opened")
        self.show()

    def showEvent(self, event):
        self.show_count += 1
        super().showEvent(event)


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["startup-splash-sequence-tests"])


@pytest.fixture
def workspace(application):
    with capture_qt_callback_exceptions() as errors:
        window = Workspace()
        try:
            yield window
        finally:
            if isValid(window):
                window.close()
                window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            application.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not errors


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(startup, "startup_animation_enabled", lambda: True)


def test_desktop_animation_keeps_workspace_hidden_until_complete(application, workspace, enabled):
    overlay = startup.open_workspace_with_startup_animation(workspace)
    assert overlay is not None
    application.processEvents()
    assert overlay.isVisible()
    assert not workspace.isVisible()
    assert workspace.show_count == 0
    assert workspace.open_log == []
    assert overlay.parentWidget() is None
    assert overlay.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert not overlay.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

    for elapsed_ms in (4500, 5000, 7000, 7699):
        overlay.animation.setCurrentTime(elapsed_ms)
        assert not workspace.isVisible(), elapsed_ms
        assert workspace.show_count == 0, elapsed_ms
        assert workspace.open_log == [], elapsed_ms

    observed = []
    overlay.completed.connect(lambda: observed.append((workspace.isVisible(), overlay.isVisible())))
    overlay.animation.setCurrentTime(7700)
    assert workspace.isVisible()
    assert workspace.open_log == ["opened"]
    assert workspace.show_count == 1
    assert observed == [(True, True)]
    assert not overlay.isVisible()
    assert workspace._startup_bird_animation is None
    overlay.finish()
    assert workspace.open_log == ["opened"]


def test_repeated_start_does_not_restart_animation_or_open_workspace_twice(workspace, enabled):
    overlay = startup.open_workspace_with_startup_animation(workspace)
    overlay.animation.setCurrentTime(5000)
    assert startup.open_workspace_with_startup_animation(workspace) is overlay
    assert overlay.animation.currentTime() == 5000
    overlay.animation.setCurrentTime(7700)
    assert workspace.open_log == ["opened"]
    assert startup.open_workspace_with_startup_animation(workspace) is None
    assert workspace.open_log == ["opened"]


@pytest.mark.parametrize("reason", ["disabled", "missing-icon", "null-icon", "missing-layers"])
def test_unavailable_animation_opens_workspace_immediately(workspace, enabled, monkeypatch, reason):
    if reason == "disabled":
        monkeypatch.setattr(startup, "startup_animation_enabled", lambda: False)
    elif reason == "missing-icon":
        monkeypatch.setattr(startup.Path, "is_file", lambda _path: False)
    elif reason == "missing-layers":
        monkeypatch.setattr(startup, "load_startup_layers", lambda: None)
    else:
        empty = QPixmap()
        monkeypatch.setattr(startup, "QPixmap", lambda _path: empty)
    assert startup.open_workspace_with_startup_animation(workspace) is None
    assert workspace.isVisible()
    assert workspace.open_log == ["opened"]
    assert getattr(workspace, "_startup_bird_animation", None) is None


def test_missing_screen_does_not_leave_workspace_hidden(workspace, enabled, monkeypatch):
    monkeypatch.setattr(workspace, "screen", lambda: None)
    monkeypatch.setattr(startup.QApplication, "primaryScreen", staticmethod(lambda: None))
    assert startup.open_workspace_with_startup_animation(workspace) is None
    assert workspace.isVisible()
    assert workspace.open_log == ["opened"]


def test_headless_launch_opens_workspace_without_a_decorative_window(workspace, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert startup.open_workspace_with_startup_animation(workspace) is None
    assert workspace.isVisible()
    assert workspace.open_log == ["opened"]


@pytest.mark.parametrize("action", ["close", "destroy"])
def test_cancelled_hidden_owner_never_reopens_and_requests_exit(application, workspace, enabled, monkeypatch, action):
    quit_requests = []
    monkeypatch.setattr(startup.QApplication, "quit", staticmethod(lambda: quit_requests.append("quit")))
    opened = workspace.open_log
    completed = []
    overlay = startup.open_workspace_with_startup_animation(workspace)
    overlay.completed.connect(lambda: completed.append("completed"))
    if action == "close":
        workspace.close()
    else:
        workspace.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert opened == []
    assert completed == []
    assert quit_requests == ["quit"]
    assert not isValid(overlay) or not overlay.isVisible()


def test_application_shutdown_cancels_splash_without_showing_scenarios(application, workspace, enabled, monkeypatch):
    quit_requests = []
    monkeypatch.setattr(startup.QApplication, "quit", staticmethod(lambda: quit_requests.append("quit")))
    completed = []
    overlay = startup.open_workspace_with_startup_animation(workspace)
    overlay.completed.connect(lambda: completed.append("completed"))
    application.aboutToQuit.emit()
    assert workspace.open_log == []
    assert not workspace.isVisible()
    assert not overlay.isVisible()
    assert completed == []
    assert workspace._startup_bird_animation is None
    assert quit_requests == []
