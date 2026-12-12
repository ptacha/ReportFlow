"""Native-looking dropdown arrows stay visible with the shared Qt stylesheet."""
from __future__ import annotations

import os
import struct
from pathlib import Path

import pytest

from app.ui.theme import (
    COMBO_ARROW_ICON_URL, COMBO_ARROW_DISABLED_ICON_URL,
    COMBO_ARROW_RESERVED_WIDTH, COMBO_POPUP_HORIZONTAL_PADDING,
    FIELD_HORIZONTAL_PADDING, INTERACTION_STYLE,
)


def test_combobox_icon_resources_resolve_from_module_directory_and_are_bundled() -> None:
    for resource in (COMBO_ARROW_ICON_URL, COMBO_ARROW_DISABLED_ICON_URL):
        path = Path(resource)
        assert path.is_file(), f"Missing combo arrow asset: {path}"
        assert path.parent.name == "assets"
        content = path.read_bytes()
        assert content.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack(">II", content[16:24]) == (12, 8)
        assert content[25] == 6  # RGBA, including a transparent background.

    windows_build = Path("build_windows.bat").read_text(encoding="utf-8")
    assert '--add-data "app\\ui\\assets;app\\ui\\assets"' in windows_build


def test_arrow_has_own_slot_and_does_not_change_text_padding_or_focus_geometry() -> None:
    assert COMBO_ARROW_RESERVED_WIDTH == 18
    assert FIELD_HORIZONTAL_PADDING == 8
    assert f'padding-right: {COMBO_ARROW_RESERVED_WIDTH + FIELD_HORIZONTAL_PADDING}px' in INTERACTION_STYLE
    assert 'QComboBox::drop-down {' in INTERACTION_STYLE
    assert 'subcontrol-position: top right' in INTERACTION_STYLE
    assert 'QComboBox::down-arrow {' in INTERACTION_STYLE
    assert f'image: url("{COMBO_ARROW_ICON_URL}")' in INTERACTION_STYLE
    assert f'image: url("{COMBO_ARROW_DISABLED_ICON_URL}")' in INTERACTION_STYLE
    assert 'width: 12px;' in INTERACTION_STYLE
    assert 'height: 8px;' in INTERACTION_STYLE
    focus_rule = INTERACTION_STYLE.split('QLineEdit:focus,\nQComboBox:focus,', 1)[1].split('}', 1)[0]
    assert 'padding' not in focus_rule
    assert 'margin' not in focus_rule


def test_dropdown_arrow_visible_in_normal_disabled_focused_states_offscreen():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QComboBox, QWidget, QVBoxLayout
    from app.ui.dialogs import configure_combo_box

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.setStyleSheet(INTERACTION_STYLE)
    layout = QVBoxLayout(window)
    combo = configure_combo_box(QComboBox(window))
    combo.setFixedWidth(200)
    combo.addItems(["Erster Wert", "Zweiter Wert"])
    layout.addWidget(combo)
    window.show()
    try:
        app.processEvents()
        for enabled, focused in ((True, False), (True, True), (False, False)):
            combo.setEnabled(enabled)
            if focused:
                combo.setFocus()
            app.processEvents()
            image = combo.grab().toImage()
            assert not image.isNull()
            # Arrow is darker than the nearby background in its dedicated slot.
            x0 = image.width() - 20
            y0 = max(0, image.height() // 2 - 5)
            colors = [image.pixelColor(x, y) for x in range(x0, image.width() - 4)
                      for y in range(y0, min(image.height(), y0 + 10))]
            assert any(c.alpha() > 0 and c.value() < (195 if enabled else 225) for c in colors)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_popup_highlighting_uses_colour_without_any_dotted_focus_outline():
    dialogs = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
    start = dialogs.index("class ComboPopupItemDelegate(QStyledItemDelegate):")
    end = dialogs.index("def configure_line_edit(", start)
    delegate = dialogs[start:end]
    assert 'clean_option.state &= ~QStyle.StateFlag.State_HasFocus' in delegate
    assert 'super().paint(painter, clean_option, index)' in delegate
    assert 'painter.drawRect' not in delegate
    assert 'Qt.PenStyle.DotLine' not in delegate
    assert 'combo.view().setMouseTracking(True)' in dialogs
    assert 'QComboBox QAbstractItemView::item:hover {' in INTERACTION_STYLE
    assert 'QComboBox QAbstractItemView::item:selected {' in INTERACTION_STYLE
    assert 'QComboBox QAbstractItemView::item:focus {' in INTERACTION_STYLE


def test_combo_popup_fits_long_items_and_has_symmetric_item_padding():
    assert COMBO_POPUP_HORIZONTAL_PADDING >= FIELD_HORIZONTAL_PADDING
    assert f"padding-left: {COMBO_POPUP_HORIZONTAL_PADDING}px;" in INTERACTION_STYLE
    assert f"padding-right: {COMBO_POPUP_HORIZONTAL_PADDING}px;" in INTERACTION_STYLE
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
    from app.ui.dialogs import DeferredPopupComboBox

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.setStyleSheet(INTERACTION_STYLE)
    layout = QVBoxLayout(window)
    combo = DeferredPopupComboBox(420, window)
    combo.setFixedWidth(240)
    combo.addItems(["ABC", "Ein wirklich außergewöhnlich langer Spaltenname"])
    layout.addWidget(combo)
    window.resize(500, 220)
    window.show()
    try:
        app.processEvents()
        combo.showPopup()
        app.processEvents()
        popup = combo.view().window()
        assert popup.width() > combo.width()
        available = combo.screen().availableGeometry()
        content_width = combo.view().sizeHintForColumn(combo.modelColumn())
        assert combo.view().viewport().width() >= min(content_width, available.width() - 2)
        expected_x = max(available.left(), min(combo.mapToGlobal(QPoint(0, 0)).x(), available.right() - popup.frameGeometry().width() + 1))
        assert popup.x() == expected_x
    finally:
        combo.hidePopup()
        window.close()
        window.deleteLater()
        app.processEvents()
