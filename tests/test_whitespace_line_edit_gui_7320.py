"""Visible space markers preserve the native line edit's literal editing."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from app.ui.whitespace_line_edit import WhitespaceHighlightedLineEdit


_APP = None
_FONT_FAMILY = None


@pytest.fixture
def app():
    global _APP, _FONT_FAMILY
    _APP = QApplication.instance() or QApplication([])
    if _FONT_FAMILY is None:
        # The Windows offscreen platform does not automatically register the
        # system fonts. A missing font renders even SPACE as a tofu glyph.
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("segoeui.ttf", "seguiemj.ttf"):
            path = fonts / name
            if path.is_file():
                QFontDatabase.addApplicationFont(str(path))
        available = set(QFontDatabase.families())
        _FONT_FAMILY = next((name for name in ("Segoe UI", "DejaVu Sans", "Liberation Sans", "Arial")
                             if name in available), None)
        assert _FONT_FAMILY, "Pixel verification requires a registered real text font"
    old_flash = QApplication.cursorFlashTime()
    QApplication.setCursorFlashTime(0)
    yield _APP
    QApplication.setCursorFlashTime(old_flash)


def _edit(text, app, *, highlighted=True, width=360, point_size=12):
    kind = WhitespaceHighlightedLineEdit if highlighted else QLineEdit
    widget = kind(text)
    widget.setFont(QFont(_FONT_FAMILY, point_size))
    assert widget.fontInfo().family(), "Missing-font tofu is not a valid pixel fixture"
    widget.setStyleSheet("QLineEdit { background: white; color: black; border: 1px solid #888888; }")
    widget.resize(width, max(36, point_size * 3))
    widget.show()
    app.processEvents()
    return widget


def _image(widget, app, dpr=1):
    app.processEvents()
    pixmap = QPixmap(widget.width() * dpr, widget.height() * dpr)
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    widget.render(pixmap)
    return pixmap.toImage()


def _yellow(image):
    return {(x, y) for y in range(image.height()) for x in range(image.width())
            if (lambda c: c.red() > 235 and 225 < c.green() < 250 and 130 < c.blue() < 195)(image.pixelColor(x, y))}


@pytest.mark.parametrize("text", ["A  B ", "😀  X", "אב ג A B"])
def test_markers_are_space_sized_and_do_not_mutate_text_or_native_ink(app, text):
    widget = _edit(text, app)
    native = _edit(text, app, highlighted=False)
    widget.clearFocus()
    native.clearFocus()
    actual, original = _image(widget, app), _image(native, app)
    pixels = _yellow(actual)
    assert pixels, "Real ASCII spaces should be visible"
    assert widget.text() == native.text() == text
    # Native glyph ink must survive the post-paint marker pass, even with
    # fallback emoji and bidirectional text surrounding spaces.
    for y in range(original.height()):
        for x in range(original.width()):
            if original.pixelColor(x, y) == QColor("black"):
                assert actual.pixelColor(x, y) == QColor("black")
    assert max(y for x, y in pixels) - min(y for x, y in pixels) < widget.height() - 8
    assert len({x for x, y in pixels}) < widget.width() // 2
    widget.close()
    native.close()


def test_empty_placeholder_tabs_and_nonbreaking_spaces_are_not_ascii_markers(app):
    for text in ("", "A.pdf", "A\tB", "A\u00a0B"):
        widget = _edit(text, app)
        widget.setPlaceholderText(" .pdf ")
        assert not _yellow(_image(widget, app))
        assert widget.text() == text
        widget.close()


def test_disabled_literal_field_keeps_native_disabled_appearance(app):
    widget = _edit(" A ", app)
    assert _yellow(_image(widget, app))
    widget.setEnabled(False)
    assert not _yellow(_image(widget, app))
    assert widget.text() == " A "
    widget.setEnabled(True)
    assert _yellow(_image(widget, app))
    widget.close()


@pytest.mark.parametrize("position", [0, 1])
def test_focused_single_space_keeps_both_marker_and_native_caret(app, position):
    widget = _edit(" ", app)
    widget.activateWindow()
    widget.setFocus()
    widget.setCursorPosition(position)
    actual = _image(widget, app)
    assert widget.hasFocus() and _yellow(actual)
    rect = widget.cursorRect()
    caret_x = round(rect.x() + rect.width() / 2)
    caret_y = rect.center().y()
    assert actual.pixelColor(caret_x, caret_y) == QColor("black")
    assert widget.cursorPosition() == position and widget.text() == " "
    widget.close()


def test_selected_spaces_keep_the_native_selection_pixels(app):
    widget = _edit("A  B", app)
    native = _edit("A  B", app, highlighted=False)
    images = []
    for editor in (widget, native):
        editor.activateWindow()
        editor.setFocus()
        editor.setSelection(1, 2)
        images.append(_image(editor, app))
    assert widget.selectedText() == native.selectedText() == "  "
    assert not _yellow(images[0]), "Selected spaces belong to native selection highlighting"
    assert images[0] == images[1]
    widget.close()
    native.close()


def test_native_editing_undo_and_selection_leave_literal_spaces_intact(app):
    widget = _edit(" .pdf ", app)
    widget.activateWindow()
    widget.setFocus()
    QTest.keyClick(widget, Qt.Key.Key_End)
    QTest.keyClick(widget, Qt.Key.Key_Space)
    assert widget.text() == " .pdf  "
    QTest.keyClick(widget, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert widget.text() == " .pdf "
    QTest.keyClick(widget, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert widget.text() == " .pdf  "
    widget.setSelection(0, 1)
    QTest.keyClick(widget, Qt.Key.Key_Backspace)
    assert widget.text() == ".pdf  "
    assert _yellow(_image(widget, app))
    widget.close()


def test_horizontal_scroll_keeps_markers_at_visible_spaces_and_inside_the_frame(app):
    text = "A" * 50 + " B " + "C" * 40
    widget = _edit(text, app, width=130)
    widget.setCursorPosition(len(text))
    end = _image(widget, app)
    assert not _yellow(end), "Only non-space suffix is visible at the end"
    widget.setCursorPosition(51)
    middle = _image(widget, app)
    pixels = _yellow(middle)
    assert pixels and min(x for x, y in pixels) >= 3 and max(x for x, y in pixels) <= widget.width() - 4
    assert widget.text() == text and widget.cursorPosition() == 51
    widget.close()


@pytest.mark.parametrize("point_size", [11, 20])
def test_alignment_margins_and_high_dpi_preserve_marker_position(app, point_size):
    widget = _edit("A B ", app, point_size=point_size)
    widget.setTextMargins(17, 3, 23, 2)
    widget.setAlignment(Qt.AlignmentFlag.AlignRight)
    widget.clearFocus()
    one, two = _image(widget, app), _image(widget, app, dpr=2)
    pixels1, pixels2 = _yellow(one), _yellow(two)
    assert pixels1 and pixels2
    assert min(x for x, y in pixels1) > widget.width() // 2
    assert max(x for x, y in pixels1) <= widget.width() - 25
    assert abs(min(x for x, y in pixels2) / 2 - min(x for x, y in pixels1)) <= 1
    assert abs(max(x for x, y in pixels2) / 2 - max(x for x, y in pixels1)) <= 1
    assert widget.text() == "A B "
    widget.close()
