from __future__ import annotations

from PySide6.QtCore import QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QSizePolicy, QWidget


class SegmentedProgressBar(QWidget):

    def __init__(self, active_color: str, parent: QWidget | None = None, *, height: int = 11) -> None:
        super().__init__(parent)
        self._minimum = 0
        self._maximum = 1000
        self._value = 0
        self._indeterminate = False
        self._busy_offset = 0
        self._busy_timer = QTimer(self)
        self._busy_timer.setInterval(90)
        self._busy_timer.timeout.connect(self._advance_busy_indicator)
        self._active_color = QColor(active_color)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(max(5, int(height)))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def setRange(self, minimum: int, maximum: int) -> None:
        self._minimum = int(minimum)
        self._maximum = int(maximum)
        self._indeterminate = self._minimum == 0 and self._maximum == 0
        if self._indeterminate:
            if not self._busy_timer.isActive():
                self._busy_offset = 0
                self._busy_timer.start()
        else:
            self._busy_timer.stop()
        self.update()

    def _advance_busy_indicator(self) -> None:
        self._busy_offset += 1
        self.update()

    def setValue(self, value: int) -> None:
        self._value = int(value)
        self.update()

    def value(self) -> int:
        return self._value

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def paintEvent(self, event) -> None:  # type: ignore[override]
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        rect = self.rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return

        gap = 2.0
        preferred_segment_width = 5.0
        count = max(1, int((rect.width() + gap) // (preferred_segment_width + gap)))
        segment_width = max(1.0, (rect.width() - gap * max(0, count - 1)) / count)

        inactive = self.palette().color(QPalette.ColorRole.Midlight)
        if not inactive.isValid():
            inactive = QColor("#D0D0D0")

        if self._indeterminate or self._maximum <= self._minimum:
            filled = 0
        else:
            fraction = (self._value - self._minimum) / max(1, self._maximum - self._minimum)
            fraction = max(0.0, min(1.0, fraction))
            filled = int(round(fraction * count))

        painter.setPen(Qt.PenStyle.NoPen)
        y = 0.0
        h = float(rect.height())
        busy_width = max(2, min(6, count // 5 if count >= 5 else 2))
        busy_start = self._busy_offset % max(1, count)
        for index in range(count):
            x = index * (segment_width + gap)
            if self._indeterminate:
                active = ((index - busy_start) % max(1, count)) < busy_width
            else:
                active = index < filled
            painter.setBrush(self._active_color if active else inactive)
            painter.drawRect(QRectF(x, y, segment_width, h))
