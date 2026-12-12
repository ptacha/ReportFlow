from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def test_closed_task_combo_ignores_wheel_changes_and_leaves_event_for_parent():
    assert "def wheelEvent(self, event)" in DIALOGS
    assert "if not self.view().isVisible():" in DIALOGS
    assert "event.ignore()" in DIALOGS
    assert "super().wheelEvent(event)" in DIALOGS


def test_real_closed_combo_does_not_change_on_wheel_when_qt_is_available():
    pytest.importorskip("PySide6", reason="Qt is required for wheel interaction")
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import DeferredPopupComboBox

    app = QApplication.instance() or QApplication(["reportflow-combo-wheel-test"])
    combo = DeferredPopupComboBox()
    combo.addItems(["A", "B", "C"])
    combo.setCurrentIndex(1)
    event = QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate, False,
    )
    combo.wheelEvent(event)
    assert combo.currentIndex() == 1
    assert not event.isAccepted()
