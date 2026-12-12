"""Selectable warning text with a matching vector icon on the first line."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QPainter
from PySide6.QtWidgets import QLabel

from .task_visuals import action_icon


WARNING_NOTE_COLOR = "#C00000"
WARNING_NOTE_ICON_SIZE = 20
WARNING_NOTE_ICON_GAP = 8


class WarningNoteLabel(QLabel):
    """Keep text and accessibility unchanged while marking active warnings."""

    def __init__(self, text: str = "", parent=None, *, color: str = WARNING_NOTE_COLOR,
                 bold: bool = True) -> None:
        super().__init__(text, parent)
        self._warning = False
        self._warning_color = color
        self._warning_bold = bold
        self._ordinary_font = QFont(self.font())
        self._warning_icon = action_icon("warning", WARNING_NOTE_ICON_SIZE, color)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.set_warning(False)

    def warning_active(self) -> bool:
        return self._warning

    def set_warning(self, active: bool) -> None:
        self._warning = bool(active)
        font = QFont(self._ordinary_font)
        if self._warning and self._warning_bold:
            font.setBold(True)
        self.setFont(font)
        self.setStyleSheet(
            f"color: {self._warning_color}; font-weight: {'700' if self._warning_bold else '400'};"
            if self._warning else ""
        )
        inset = WARNING_NOTE_ICON_SIZE + WARNING_NOTE_ICON_GAP if self._warning else 0
        self.setContentsMargins(inset, 0, 0, 0)
        self.setMinimumHeight(WARNING_NOTE_ICON_SIZE if self._warning else 0)
        self.updateGeometry()
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._warning:
            painter = QPainter(self)
            # Draw beside the first line, independently of the wrapped text height.
            y = self.contentsRect().top()
            self._warning_icon.paint(
                painter, 0, y, WARNING_NOTE_ICON_SIZE, WARNING_NOTE_ICON_SIZE,
                Qt.AlignmentFlag.AlignCenter,
            )
            painter.end()
