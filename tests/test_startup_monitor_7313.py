"""Open the workspace immediately with stable maximized geometry on its screen."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QRect
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from app.paths import AppPaths
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.storage import ScenarioRepository
from app.ui.main_window import MainWindow


class StartupEvents(QObject):
    """Observe what could be displayed, including the very first native paint."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.shows = []
        self.paints = []
        window.installEventFilter(self)

    def snapshot(self):
        window = self.window
        return {
            "maximized": window.isMaximized(),
            "screen": window.screen(),
            "geometry": QRect(window.geometry()),
            "frame": QRect(window.frameGeometry()),
            "central_size": window.centralWidget().size(),
        }

    def eventFilter(self, watched, event):
        if watched is self.window:
            if event.type() == QEvent.Type.Show:
                self.shows.append(self.snapshot())
            elif event.type() == QEvent.Type.Paint and self.window.isVisible():
                self.paints.append(self.snapshot())
        return False


def assert_work_area_covered(window):
    area = window.screen().availableGeometry()
    frame = window.frameGeometry()
    context = {"area": area.getRect(), "frame": frame.getRect(), "minimum": window.minimumSize()}
    if QApplication.platformName() == "offscreen":
        # The offscreen plugin keeps the old origin for a first maximized show
        # after native-handle creation, even for a plain QMainWindow. Check the
        # final maximized size here; real Windows positioning is checked below.
        assert abs(frame.width() - area.width()) <= 2, context
        assert abs(frame.height() - area.height()) <= 2, context
        return
    # Windows includes invisible resize borders in frameGeometry. Preserve
    # the existing minimum when it is larger than a screen's work area.
    assert area.left() - 32 <= frame.left() <= area.left() + 2, context
    assert area.top() - 32 <= frame.top() <= area.top() + 2, context
    assert area.right() - 2 <= frame.right() <= area.right() + max(0, window.minimumWidth() - area.width()) + 32, context
    assert area.bottom() - 2 <= frame.bottom() <= area.bottom() + max(0, window.minimumHeight() - area.height()) + 32, context


def assert_first_paint_and_later_geometry_stable(application, window, events):
    assert events.shows and len(events.shows) == 1
    assert events.shows[0]["maximized"]
    snapshots = []
    for delay in (0, 40, 40, 40, 80):
        if delay:
            QTest.qWait(delay)
        application.processEvents()
        assert window.isVisible() and window.isMaximized()
        assert_work_area_covered(window)
        snapshots.append(events.snapshot())
    assert events.paints, "The workspace was never painted"
    first = events.paints[0]
    assert first["maximized"]
    assert all(snapshot == first for snapshot in events.paints), events.paints
    assert all(snapshot == first for snapshot in snapshots), snapshots


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["startup-monitor-tests"])


@pytest.fixture
def workspace(application, tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    window = MainWindow(ScenarioRepository(paths), paths)
    with capture_qt_callback_exceptions() as errors:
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


@pytest.mark.parametrize("screen_index", [0, 1, 2])
def test_workspace_opens_immediately_on_selected_screen(application, workspace, monkeypatch, screen_index):
    screens = application.screens()
    if screen_index >= len(screens):
        pytest.skip("Additional QScreen supplied by the multi-monitor offscreen configuration")
    target = screens[screen_index]
    workspace.setScreen(target)
    area = target.availableGeometry()
    workspace.move(area.topLeft())
    calls = []
    apply_geometry = workspace._apply_initial_workspace_geometry

    def record_geometry():
        calls.append("prepared")
        apply_geometry()

    monkeypatch.setattr(workspace, "_apply_initial_workspace_geometry", record_geometry)
    events = StartupEvents(workspace)
    workspace.open_workspace()
    assert calls == ["prepared"]
    assert workspace.isVisible() and workspace.isMaximized()
    assert workspace.windowHandle() is not None
    assert workspace.screen() == target
    margin = max(24, round(target.logicalDotsPerInch() / 2.54))
    assert workspace.minimumWidth() == max(960, area.width() - margin * 2)
    assert workspace.minimumHeight() == max(600, area.height() - margin * 2)
    prepared = QRect(workspace.geometry())
    workspace.prepare_workspace()
    assert calls == ["prepared"]
    assert workspace.geometry() == prepared
    assert events.shows and events.shows[0]["maximized"]
    assert_first_paint_and_later_geometry_stable(application, workspace, events)
    assert calls == ["prepared"]
    assert workspace.isVisible() and workspace.isMaximized()
    assert workspace.screen() == target


def test_prepared_workspace_opens_immediately_on_same_screen(application, workspace):
    workspace.prepare_workspace()
    minimum = workspace.minimumSize()
    screen = workspace.screen()
    events = StartupEvents(workspace)
    workspace.open_workspace()
    assert workspace.isVisible() and workspace.isMaximized()
    assert events.shows and events.shows[0]["maximized"]
    assert_first_paint_and_later_geometry_stable(application, workspace, events)
    assert workspace.isVisible() and workspace.isMaximized()
    assert workspace.screen() == screen
    assert workspace.normalGeometry().size() == minimum


