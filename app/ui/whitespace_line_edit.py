"""A native line edit with a small yellow marker behind literal spaces."""
from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QInputMethodEvent, QPainter, QRegion, QSyntaxHighlighter, QTextCharFormat, QTextLayout, QTextLine, QTextOption
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QStyle, QStyleOptionFrame, QWidget


SPACE_MARKER_COLOR = QColor("#FFF2A8")


def _cursor_x(line: QTextLine, position: int, edge: QTextLine.Edge = QTextLine.Edge.Leading) -> float:
    result = line.cursorToX(position, edge)
    return float(result[0] if isinstance(result, tuple) else result)


class WhitespaceHighlightedLineEdit(QLineEdit):
    """Keep native editing and mark only unselected ASCII spaces.

    The native cursor rectangle anchors the text layout, including alignment
    and horizontal scrolling. Its centre is the caret position: the rectangle
    itself includes extra repaint/IME padding and is wider than the caret.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._space_preedit_active = False
        self._space_markers_enabled = True

    def set_space_markers_enabled(self, enabled: bool) -> None:
        self._space_markers_enabled = bool(enabled)
        self.update()

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        self._space_preedit_active = bool(event.preeditString())
        super().inputMethodEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        text = self.text()
        if (not self.isEnabled() or not self._space_markers_enabled or " " not in text or self._space_preedit_active
                or self.echoMode() != QLineEdit.EchoMode.Normal or self.displayText() != text):
            return

        layout = QTextLayout(text, self.font(), self)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        # QLineEdit resolves the paragraph direction from its text rather
        # than blindly using the surrounding widget's layout direction.
        option.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        layout.setTextOption(option)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(1_000_000.0)
        layout.endLayout()
        if not line.isValid():
            return

        caret = QRectF(self.cursorRect())
        caret_x = caret.x() + caret.width() / 2.0
        origin_x = caret_x - _cursor_x(line, self.cursorPosition())
        style_option = QStyleOptionFrame()
        self.initStyleOption(style_option)
        contents = self.style().subElementRect(QStyle.SubElement.SE_LineEditContents, style_option, self)
        margins = self.textMargins()
        # QLineEdit leaves two logical pixels between its contents and text.
        clip = contents.adjusted(margins.left() + 2, margins.top(),
                                 -margins.right() - 2, -margins.bottom())
        region = QRegion(clip)
        for child in self.findChildren(QWidget):
            if child.parent() is self and child.isVisible():
                region = region.subtracted(QRegion(child.geometry()))
        if self.hasFocus():
            cursor_width = max(1, self.style().pixelMetric(QStyle.PixelMetric.PM_TextCursorWidth, style_option, self))
            region = region.subtracted(QRegion(QRect(round(caret_x), int(caret.top()),
                                                     cursor_width, int(caret.height()))))

        selected_start = self.selectionStart()
        selected_end = selected_start + len(self.selectedText().encode("utf-16-le", errors="surrogatepass")) // 2
        painter = QPainter(self)
        painter.setClipRegion(region)
        # Darken leaves any neighbouring glyph overhang intact instead of
        # painting over native text after the normal line-edit paint pass.
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Darken)
        position = 0
        for char in text:
            if char == " " and not (selected_start <= position < selected_end):
                first = origin_x + _cursor_x(line, position)
                last = origin_x + _cursor_x(line, position, QTextLine.Edge.Trailing)
                left, right = min(first, last), max(first, last)
                if right > clip.left() and left < clip.right() + 1:
                    painter.fillRect(QRectF(left, caret.top(), right - left, caret.height()), SPACE_MARKER_COLOR)
            position += 2 if ord(char) > 0xFFFF else 1
        painter.end()


class _SpaceHighlighter(QSyntaxHighlighter):
    """Decorate the document without changing its text, undo or clipboard."""

    def highlightBlock(self, text: str) -> None:
        marker = QTextCharFormat()
        marker.setBackground(SPACE_MARKER_COLOR)
        position = 0
        for char in text:
            if char == " ":
                self.setFormat(position, 1, marker)
            position += 2 if ord(char) > 0xFFFF else 1


class WhitespaceHighlightedPlainTextEdit(QPlainTextEdit):
    """Literal list editor with the same space markers as the line edit."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._space_highlighter = _SpaceHighlighter(self.document())
