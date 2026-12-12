"""The calculation value border must survive real dialog layout and clipping."""
from __future__ import annotations

import os
import sys

import pytest


@pytest.fixture(scope="module")
def qt_app():
    if sys.platform != "win32":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires the Qt GUI runtime")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["reportflow-calculation-border-test"])
    yield app


def _border_observations(dialog, frame, combo):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPalette

    # A child grab repaints its clipped edge, so inspect the rendered dialog.
    pixmap = dialog.grab()
    image = pixmap.toImage()
    ratio = pixmap.devicePixelRatio()
    origin = frame.mapTo(dialog, QPoint(0, 0))
    width, height = frame.width(), frame.height()
    fractions = (0.2, 0.4, 0.6, 0.8)
    edges = {
        "top": [(width * value, 0.5) for value in fractions],
        "bottom": [(width * value, height - 0.5) for value in fractions],
        "left": [(0.5, height * value) for value in fractions],
        "right": [(width - 0.5, height * value) for value in fractions],
    }
    pixels = {
        edge: [image.pixelColor(int((origin.x() + x) * ratio), int((origin.y() + y) * ratio)).getRgb()[:3]
               for x, y in points]
        for edge, points in edges.items()
    }
    ancestors = []
    child = frame
    while child is not dialog:
        parent = child.parentWidget()
        assert parent is not None
        ancestors.append({
            "child": child.objectName() or type(child).__name__,
            "geometry": child.geometry().getRect(),
            "parent_rect": parent.rect().getRect(),
            "contained": parent.rect().contains(child.geometry()),
        })
        child = parent
    return {
        "pixels": pixels,
        "expected": frame.palette().color(QPalette.ColorRole.Mid).getRgb()[:3],
        "ancestors": ancestors,
        "combo_geometry": combo.geometry().getRect(),
        "frame_contents": frame.contentsRect().getRect(),
        "combo_contained": frame.contentsRect().contains(combo.geometry()),
        "dialog_size": (dialog.width(), dialog.height()),
        "device_pixel_ratio": ratio,
    }


@pytest.mark.parametrize("style_name", ["Windowsvista", "Windows", "Fusion"])
@pytest.mark.parametrize("editing", [False, True], ids=["add", "edit"])
@pytest.mark.parametrize("value_kind", ["column", "constant"])
@pytest.mark.parametrize("focused", [False, True], ids=["unfocused", "focused"])
def test_calculation_value_border_is_visible_on_all_four_edges(
    qt_app, monkeypatch, style_name, editing, value_kind, focused,
):
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer, Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFrame, QStyleFactory

    from app.qt_callback_guard import capture_qt_callback_exceptions
    from app.ui.dialogs import CalculationRowsEditor, FORM_CONTROL_HEIGHT
    from app.ui.theme import DISABLED_FIELD_STYLE, INTERACTION_STYLE

    available = {name.casefold(): name for name in QStyleFactory.keys()}
    if style_name.casefold() not in available:
        pytest.skip(f"Qt style {style_name} is not available")
    original_font = QFont(qt_app.font())
    original_sheet = qt_app.styleSheet()
    qt_app.setStyleSheet("")
    original_style = qt_app.style().objectName()
    native_exec = QDialog.exec
    editor = None
    callback_errors, observations = [], []

    def inspected_exec(dialog):
        watchdog = QTimer(dialog)
        watchdog.setSingleShot(True)

        def timed_out():
            callback_errors.append(AssertionError("Calculation dialog inspection exceeded 5 seconds"))
            dialog.reject()

        def inspect():
            try:
                assert dialog.isVisible()
                frame = dialog.findChild(QFrame, "CalculationValueFrame")
                combo = dialog.findChild(QComboBox, "CalculationValueCombo")
                assert frame is not None and combo is not None
                assert frame.height() == FORM_CONTROL_HEIGHT
                assert combo.height() == FORM_CONTROL_HEIGHT - 2
                assert combo.isEditable() and combo.parentWidget() is frame
                assert (combo.hasFocus() or combo.lineEdit().hasFocus()) == focused
                observations.append(_border_observations(dialog, frame, combo))
            except Exception as error:
                callback_errors.append(error)
            finally:
                dialog.reject()

        def prepare():
            try:
                assert dialog.isVisible()
                combo = dialog.findChild(QComboBox, "CalculationValueCombo")
                assert combo is not None
                column_index = combo.findData("column:Seiten im Original")
                assert column_index >= 0
                if editing:
                    assert (combo.currentIndex() == column_index if value_kind == "column"
                            else combo.currentText() == "12")
                elif value_kind == "column":
                    combo.setCurrentIndex(column_index)
                else:
                    combo.setCurrentIndex(0)
                    combo.setEditText("12")
                dialog.activateWindow()
                if focused:
                    combo.setFocus(Qt.FocusReason.OtherFocusReason)
                else:
                    buttons = dialog.findChild(QDialogButtonBox)
                    assert buttons is not None
                    buttons.button(QDialogButtonBox.StandardButton.Cancel).setFocus(Qt.FocusReason.OtherFocusReason)
                QTimer.singleShot(100, inspect)
            except Exception as error:
                callback_errors.append(error)
                dialog.reject()

        watchdog.timeout.connect(timed_out)
        watchdog.start(5000)
        QTimer.singleShot(0, prepare)
        try:
            return native_exec(dialog)
        finally:
            watchdog.stop()

    try:
        qt_app.setStyle(QStyleFactory.create(available[style_name.casefold()]))
        qt_app.setFont(QFont("Segoe UI", 9))
        qt_app.setStyleSheet(
            "QLineEdit { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }"
            "QComboBox { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }"
            + DISABLED_FIELD_STYLE
        )
        editor = CalculationRowsEditor(["Seiten im Original"])
        editor.setStyleSheet(INTERACTION_STYLE)
        editor.set_name("Berechnung")
        monkeypatch.setattr(QDialog, "exec", inspected_exec)
        current = {"kind": value_kind, "operation": ""}
        current.update({"column": "Seiten im Original"} if value_kind == "column" else {"value": "12"})
        with capture_qt_callback_exceptions() as qt_errors:
            result = editor._edit_values_dialog(
                "Berechnungsschritt bearbeiten" if editing else "Berechnungsschritt hinzufügen",
                current if editing else None,
            )
        if callback_errors:
            raise callback_errors[0]
        assert not qt_errors
        assert result is None and len(observations) == 1
        observed = observations[0]
        # Fractional DPR blends a one-pixel border. Geometry remains mandatory
        # there; compare the actual four border colors at native pixel scale.
        if abs(observed["device_pixel_ratio"] - 1.0) < 0.001:
            expected = observed["expected"]
            missing = [edge for edge, colors in observed["pixels"].items()
                       if any(max(abs(actual - target) for actual, target in zip(color, expected)) > 4
                              for color in colors)]
            assert not missing, {"missing_edges": missing, **observed}
        assert all(ancestor["contained"] for ancestor in observed["ancestors"]), observed
        assert observed["combo_contained"], observed
    finally:
        if editor is not None:
            editor.close()
            editor.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qt_app.processEvents()
        qt_app.setStyleSheet("")
        qt_app.setStyle(QStyleFactory.create(original_style))
        qt_app.setFont(original_font)
        qt_app.setStyleSheet(original_sheet)
