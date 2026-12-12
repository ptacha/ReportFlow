"""Одно поле подпапки с неизменяемым префиксом results\\ внутри рамки."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QLabel, QLineEdit


class ResultsSubdirectoryEdit(QLineEdit):
    """Редактируется только имя; префикс не входит в буфер ввода/undo/clipboard.

    text() сохраняет прежний интерфейс полного отображаемого пути для нумерации.
    subdirectory_name() возвращает именно редактируемое значение для сохранения.
    """

    PREFIX = "results\\"

    def __init__(self, value: str = "", parent=None) -> None:
        super().__init__(parent)
        self._prefix = QLabel(self.PREFIX, self)
        self._prefix.setObjectName("csvResultsPrefix")
        self._prefix.setEnabled(False)
        self._prefix.setStyleSheet("border: 0; padding: 0; background: transparent;")
        self._prefix.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._prefix.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setAccessibleName("CSV-Unterordner in results")
        self.setText(value)
        self._place_prefix()

    def text(self) -> str:
        return self.PREFIX + super().text()

    def subdirectory_name(self) -> str:
        return super().text()

    def setText(self, value: str) -> None:  # noqa: N802 - Qt API
        text = str(value or "")
        if text[:8].casefold() in {"results\\", "results/"}:
            text = text[8:]
        super().setText(text)

    def _place_prefix(self) -> None:
        if not hasattr(self, "_prefix"):
            return
        self._prefix.setFont(self.font())
        width = self._prefix.fontMetrics().horizontalAdvance(self.PREFIX)
        self._prefix.setGeometry(9, 0, width + 1, self.height())
        self.setTextMargins(width + 5, 0, 0, 0)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._place_prefix()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._place_prefix()
