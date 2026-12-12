"""Inputs and closed combo selections keep identical side padding on focus.

The Windows native combo and the focused Qt stylesheet used different content
rectangles before their normal-state border and padding were standardized.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.ui.theme import (
    COMBO_ARROW_RESERVED_WIDTH,
    FIELD_HORIZONTAL_PADDING,
    FOCUS_BORDER,
    INTERACTION_STYLE,
)


def _style_rule(selector: str) -> str:
    # Prefix with the previous closing brace so a combo on the second line of
    # a multi-selector rule is not confused with a standalone combo rule.
    needle = ("}\n" if selector == "QComboBox" else "") + selector + " {"
    begin = INTERACTION_STYLE.index(needle) + len(needle)
    return INTERACTION_STYLE[begin:INTERACTION_STYLE.index("}", begin)]


def test_closed_combo_and_line_edit_share_explicit_horizontal_inset() -> None:
    assert FIELD_HORIZONTAL_PADDING == 8
    assert COMBO_ARROW_RESERVED_WIDTH == 18
    shared = _style_rule("QLineEdit,\nQComboBox")
    assert "background-color: palette(base);" in shared
    assert "border: 1px solid palette(mid);" in shared
    assert "border-radius: 0px;" in shared
    for side in ("left", "right"):
        assert f"padding-{side}: {FIELD_HORIZONTAL_PADDING}px;" in shared
    combo = _style_rule("QComboBox")
    assert f"padding-right: {FIELD_HORIZONTAL_PADDING + COMBO_ARROW_RESERVED_WIDTH}px;" in combo
    # A native arrow is retained, with its own reserved slot to avoid covering
    # long selected values, while the text itself uses the same 8 px inset.
    dropdown = _style_rule("QComboBox::drop-down")
    assert f"width: {COMBO_ARROW_RESERVED_WIDTH}px;" in dropdown
    assert "subcontrol-position: top right;" in dropdown


def test_focus_changes_border_color_without_moving_text() -> None:
    focused = _style_rule("QLineEdit:focus,\nQComboBox:focus,\nQSpinBox:focus,\nQDoubleSpinBox:focus")
    assert f"border: 1px solid {FOCUS_BORDER};" in focused
    assert "padding" not in focused
    assert "margin" not in focused
    # Prevent double borders/insets in the editable combo and spin editors.
    embedded = _style_rule(
        "QComboBox QLineEdit,\nQComboBox QLineEdit:focus,\n"
        "QSpinBox QLineEdit,\nQSpinBox QLineEdit:focus,\n"
        "QDoubleSpinBox QLineEdit,\nQDoubleSpinBox QLineEdit:focus"
    )
    assert "border: none;" in embedded
    assert "padding: 0px;" in embedded


def test_main_window_and_task_dialog_use_same_shared_stylesheet() -> None:
    base = Path(__file__).resolve().parents[1] / "app/ui"
    main = (base / "main_window.py").read_text(encoding="utf-8")
    dialogs = (base / "dialogs.py").read_text(encoding="utf-8")
    assert "PROGRAM_ELEMENT_STYLE = INTERACTION_STYLE" in main
    assert "MODERN_SETTINGS_STYLE = INTERACTION_STYLE" in dialogs
    assert "self.setStyleSheet(PROGRAM_ELEMENT_STYLE)" in main
    assert "self.setStyleSheet(MODERN_SETTINGS_STYLE)" in dialogs


def test_qt_closed_combo_value_does_not_shift_when_focused() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Qt is required for focus geometry")
    from PySide6.QtWidgets import (
        QApplication, QHBoxLayout, QLineEdit, QStyle,
        QStyleOptionComboBox, QStyleOptionFrame, QWidget,
    )
    from app.ui.dialogs import DeferredPopupComboBox, configure_line_edit

    app = QApplication.instance() or QApplication([])
    root = QWidget()
    root.setStyleSheet(INTERACTION_STYLE)
    layout = QHBoxLayout(root)
    field = configure_line_edit(QLineEdit("ABC123", root))
    combo = DeferredPopupComboBox(0, root)
    combo.addItems(["ABC123", "ABC456"])
    combo.setCurrentIndex(1)
    layout.addWidget(field)
    layout.addWidget(combo)
    root.show()

    def combo_text_rect():
        opt = QStyleOptionComboBox()
        opt.initFrom(combo)
        opt.editable = combo.isEditable()
        opt.currentText = combo.currentText()
        return combo.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            opt,
            QStyle.SubControl.SC_ComboBoxEditField,
            combo,
        )

    def line_text_rect():
        opt = QStyleOptionFrame()
        opt.initFrom(field)
        opt.lineWidth = 1
        return field.style().subElementRect(
            QStyle.SubElement.SE_LineEditContents, opt, field,
        )

    try:
        field.setFocus()
        app.processEvents()
        inactive = combo_text_rect()
        focused_line = line_text_rect()
        combo.setFocus()
        app.processEvents()
        active = combo_text_rect()
        assert inactive.left() == active.left()
        assert inactive.right() == active.right()
        assert abs(inactive.left() - focused_line.left()) <= 2
        assert combo.currentText() == "ABC456"
        combo.showPopup()
        app.processEvents()
        combo.hidePopup()
        field.setFocus()
        app.processEvents()
        assert combo_text_rect() == inactive
    finally:
        root.close()
        root.deleteLater()
        app.processEvents()
