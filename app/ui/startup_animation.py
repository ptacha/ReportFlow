"""A nonblocking startup flight and stamp using the supplied transparent artwork."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from math import cos, hypot, radians, sin
from pathlib import Path
from typing import Mapping, Sequence

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPointF, QRect, QRectF, Signal, QVariantAnimation, Qt,
)
from PySide6.QtGui import QPainter, QPainterPath, QPixmap, QScreen
from PySide6.QtWidgets import QApplication, QWidget


STARTUP_FLIGHT_DURATION_MS = 5000
STARTUP_STAMP_DURATION_MS = 2000
STARTUP_FADE_DURATION_MS = 700
STARTUP_FADE_IN_DURATION_MS = 300
STARTUP_ANIMATION_DURATION_MS = (
    STARTUP_FLIGHT_DURATION_MS + STARTUP_STAMP_DURATION_MS + STARTUP_FADE_DURATION_MS
)
FLIGHT_END = STARTUP_FLIGHT_DURATION_MS / STARTUP_ANIMATION_DURATION_MS
STAMP_START = FLIGHT_END
STAMP_END = (STARTUP_FLIGHT_DURATION_MS + STARTUP_STAMP_DURATION_MS) / STARTUP_ANIMATION_DURATION_MS

# Optical bounds ignore the supplied PNG's nearly transparent edge scatter.
# The separate layers retain the original pixels, including the overlapping feet.
ARTWORK_SIZE = (4000, 3500)
BIRD_SOURCE_RECT = QRectF(1530, 569, 2120, 1818)
COMPOSITION_SOURCE_RECT = QRectF(305, 569, 3345, 2570)
SIGNATURE_OUTLINE = (
    (305 / 4000, 1945 / 3500),
    (3401 / 4000, 1945 / 3500),
    (3401 / 4000, 3139 / 3500),
    (305 / 4000, 3139 / 3500),
)
STAMP_MAX_SCALE = 1.45
STAMP_START_ROTATION = -8.0


@dataclass(frozen=True)
class BirdFrame:
    rect: QRectF
    opacity: float


@dataclass(frozen=True)
class SignatureFrame:
    rect: QRectF
    opacity: float
    rotation: float


ArtworkPyramid = tuple[QPixmap, ...]
ArtworkPyramids = tuple[ArtworkPyramid, ArtworkPyramid, ArtworkPyramid]


def build_artwork_pyramid(pixmap: QPixmap) -> ArtworkPyramid:
    """Prefilter shrinking artwork once, before the desktop animation starts."""
    if pixmap.isNull():
        return ()
    levels = [pixmap]
    source_width, source_height = pixmap.width(), pixmap.height()
    while max(levels[-1].width(), levels[-1].height()) > 64:
        previous = levels[-1]
        next_width = max(1, (previous.width() + 1) // 2)
        next_height = max(1, round(source_height * next_width / source_width))
        if (next_width, next_height) == (previous.width(), previous.height()):
            break
        levels.append(previous.scaled(next_width, next_height, Qt.AspectRatioMode.IgnoreAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
    return tuple(levels)


def draw_artwork_pixmap(
    painter: QPainter, pixmap: QPixmap, target: QRectF, *, pyramid: ArtworkPyramid | None = None,
) -> None:
    """Use a prepared level near the physical draw size, including rotation and DPI."""
    if pixmap.isNull() or target.isEmpty():
        return
    transform = painter.deviceTransform()
    physical_width = abs(target.width()) * hypot(transform.m11(), transform.m12())
    physical_height = abs(target.height()) * hypot(transform.m21(), transform.m22())
    selected = pixmap
    # Keep the original at 1:1 and for enlargement. No per-frame filtering or
    # pyramid construction occurs here; standalone callers can omit the cache.
    if pyramid and physical_width < pixmap.width() - 1e-9 and physical_height < pixmap.height() - 1e-9:
        for level in pyramid:
            if level.width() + 1e-9 < physical_width or level.height() + 1e-9 < physical_height:
                break
            selected = level
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(target, selected, QRectF(selected.rect()))
    painter.restore()


def startup_animation_enabled(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Keep automated/headless launches free of decorative windows."""
    arguments = sys.argv if argv is None else argv
    environment = os.environ if environ is None else environ
    if any(flag in arguments for flag in ("--self-test", "--gui-smoke")):
        return False
    if environment.get("REPORTFLOW_DISABLE_STARTUP_ANIMATION", "").strip().lower() in {
        "1", "true", "yes", "on",
    }:
        return False
    headless = {"offscreen", "minimal", "minimalegl", "vnc"}
    platform = environment.get("QT_QPA_PLATFORM", "").split(":", 1)[0].lower()
    if platform in headless:
        return False
    # Qt also accepts a platform on its command line, independently of the environment.
    app = QApplication.instance() if environ is None else None
    return app is None or app.platformName().lower() not in headless


def bird_frame(available: QRectF, progress: float, aspect_ratio: float = 1.0) -> BirdFrame:
    """Return a screen-coordinate frame, including screens with negative origins."""
    progress = max(0.0, min(1.0, float(progress)))
    width, height = max(1.0, available.width()), max(1.0, available.height())
    aspect_ratio = max(0.01, float(aspect_ratio))
    target_height = min(height * 0.30, width * 0.80 / aspect_ratio)
    initial_height = min(32.0, target_height * 0.20)
    margin = min(12.0, width * 0.02, height * 0.02)
    start = QPointF(
        available.left() + margin + initial_height * aspect_ratio / 2,
        available.bottom() - margin - initial_height / 2,
    )
    finish = available.center()
    flight = QEasingCurve(QEasingCurve.Type.InOutCubic).valueForProgress(min(1.0, progress / FLIGHT_END))
    center = start + (finish - start) * flight
    # A slight upward arc makes the motion read as a flight rather than a dialog zoom.
    center.setY(center.y() - height * 0.07 * 4 * flight * (1 - flight))
    bird_height = initial_height + (target_height - initial_height) * flight
    bird_width = bird_height * aspect_ratio
    rect = QRectF(center.x() - bird_width / 2, center.y() - bird_height / 2, bird_width, bird_height)
    elapsed_ms = progress * STARTUP_ANIMATION_DURATION_MS
    opacity = min(1.0, elapsed_ms / STARTUP_FADE_IN_DURATION_MS,
                  (STARTUP_ANIMATION_DURATION_MS - elapsed_ms) / STARTUP_FADE_DURATION_MS)
    return BirdFrame(rect, max(0.0, opacity))


def signature_path(rect: QRectF) -> QPainterPath:
    """Map the lettering's outline to either the icon or the destination frame."""
    path = QPainterPath()
    for index, (x, y) in enumerate(SIGNATURE_OUTLINE):
        point = QPointF(rect.left() + rect.width() * x, rect.top() + rect.height() * y)
        if index == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    path.closeSubpath()
    return path


def artwork_frame(available: QRectF, progress: float) -> BirdFrame:
    """Keep the visible bird at 30% height and center the complete composition."""
    progress = max(0.0, min(1.0, float(progress)))
    width, height = max(1.0, available.width()), max(1.0, available.height())
    signature = signature_path(QRectF(0, 0, *ARTWORK_SIZE)).boundingRect()
    angle = radians(abs(STAMP_START_ROTATION))
    stamp_half_width = STAMP_MAX_SCALE * (signature.width() * cos(angle) + signature.height() * sin(angle)) / 2
    stamp_extent = abs(signature.center().x() - COMPOSITION_SOURCE_RECT.center().x()) + stamp_half_width
    target_scale = min(height * 0.30 / BIRD_SOURCE_RECT.height(),
                       width * 0.80 / COMPOSITION_SOURCE_RECT.width(),
                       width * 0.48 / stamp_extent)
    initial_height = min(32.0, BIRD_SOURCE_RECT.height() * target_scale * 0.20)
    initial_scale = initial_height / BIRD_SOURCE_RECT.height()
    margin = min(12.0, width * 0.02, height * 0.02)
    start = QPointF(available.left() + margin + BIRD_SOURCE_RECT.width() * initial_scale / 2,
                    available.bottom() - margin - initial_height / 2)
    target_origin = available.center() - COMPOSITION_SOURCE_RECT.center() * target_scale
    finish = target_origin + BIRD_SOURCE_RECT.center() * target_scale
    flight = QEasingCurve(QEasingCurve.Type.InOutCubic).valueForProgress(min(1.0, progress / FLIGHT_END))
    center = start + (finish - start) * flight
    center.setY(center.y() - height * 0.07 * 4 * flight * (1 - flight))
    scale = initial_scale + (target_scale - initial_scale) * flight
    origin = center - BIRD_SOURCE_RECT.center() * scale
    return BirdFrame(QRectF(origin.x(), origin.y(), ARTWORK_SIZE[0] * scale,
                            ARTWORK_SIZE[1] * scale), bird_frame(available, progress).opacity)


def load_startup_layers() -> tuple[QPixmap, QPixmap] | None:
    """Preload source-resolution layers so scaling cannot sample hidden letters."""
    assets = Path(__file__).resolve().parent / "assets"
    paths = [assets / "reportflow_splash_bird.png", assets / "reportflow_splash_signature.png"]
    if not all(path.is_file() for path in paths):
        return None
    layers = tuple(QPixmap(str(path)) for path in paths)
    if any(layer.isNull() or (layer.width(), layer.height()) != ARTWORK_SIZE for layer in layers):
        return None
    return layers


def signature_frame(bird: BirdFrame, progress: float) -> SignatureFrame:
    """Stamp the original signature only after the bird has reached the center."""
    phase = max(0.0, min(1.0, (float(progress) - STAMP_START) / (STAMP_END - STAMP_START)))
    target = signature_path(bird.rect).boundingRect()
    contact = min(1.0, phase / 0.70) ** 3
    if phase <= 0.70:
        scale = STAMP_MAX_SCALE - 0.48 * contact
    elif phase <= 0.85:
        scale = 0.97 + 0.055 * (phase - 0.70) / 0.15
    else:
        scale = 1.025 - 0.025 * (phase - 0.85) / 0.15
    width, height = target.width() * scale, target.height() * scale
    center = target.center() - QPointF(0, target.height() * 0.70 * (1.0 - contact))
    rect = QRectF(center.x() - width / 2, center.y() - height / 2, width, height)
    opacity = bird.opacity * min(1.0, phase / 0.18)
    return SignatureFrame(rect, opacity, STAMP_START_ROTATION * (1.0 - contact))


def paint_startup_artwork(
    painter: QPainter, pixmap: QPixmap, available: QRectF, progress: float,
    *, layers: tuple[QPixmap, QPixmap] | None = None, pyramids: ArtworkPyramids | None = None,
) -> None:
    """Draw the arriving bird, then stamp the lettering into the original artwork."""
    if pixmap.isNull() or (pixmap.width(), pixmap.height()) != ARTWORK_SIZE:
        return
    bird = artwork_frame(available, progress)
    source = QRectF(pixmap.rect())
    settled = progress >= STAMP_END
    if settled:
        painter.save()
        painter.setOpacity(bird.opacity)
        draw_artwork_pixmap(painter, pixmap, bird.rect, pyramid=pyramids[0] if pyramids else None)
        painter.restore()
        return
    layers = layers if layers is not None else load_startup_layers()
    if layers is None:
        return
    stamp = signature_frame(bird, progress)
    if stamp.opacity > 0:
        bounds = signature_path(source).boundingRect()
        painter.save()
        painter.translate(stamp.rect.center())
        painter.rotate(stamp.rotation)
        painter.scale(stamp.rect.width() / bounds.width(), stamp.rect.height() / bounds.height())
        painter.translate(-bounds.center())
        painter.setOpacity(stamp.opacity)
        draw_artwork_pixmap(painter, layers[1], source, pyramid=pyramids[2] if pyramids else None)
        painter.restore()
    # The complete lettering passes underneath the bird and its feet.
    painter.save()
    painter.setOpacity(bird.opacity)
    draw_artwork_pixmap(painter, layers[0], bird.rect, pyramid=pyramids[1] if pyramids else None)
    painter.restore()


class StartupBirdAnimation(QWidget):
    """A click-through, unfocused overlay which owns its Qt animation and cleanup."""

    completed = Signal()
    cancelled = Signal()

    def __init__(self, pixmap: QPixmap, available: QRect, parent: QWidget, *,
                 screen: QScreen | None = None, layers: tuple[QPixmap, QPixmap] | None = None):
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        # A native child tool can stay hidden together with its not-yet-shown owner.
        super().__init__(None, flags)
        self.setObjectName("reportflow_startup_bird")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if screen is not None:
            self.setScreen(screen)
        self.setGeometry(available)
        self._pixmap = pixmap
        self._layers = layers if layers is not None else load_startup_layers()
        self._pyramids = (
            build_artwork_pyramid(pixmap),
            build_artwork_pyramid(self._layers[0]) if self._layers else (),
            build_artwork_pyramid(self._layers[1]) if self._layers else (),
        )
        self._available = QRectF(available)
        self._progress = 0.0
        self._finished = False
        self._quitting = False
        self._owner = parent
        parent.installEventFilter(self)
        parent.destroyed.connect(self._owner_destroyed)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._application_quitting)
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(STARTUP_ANIMATION_DURATION_MS)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.valueChanged.connect(self._set_progress)
        self.animation.finished.connect(self.finish)

    def start(self) -> None:
        self.show()
        self.animation.start()

    def _set_progress(self, progress: float) -> None:
        self._progress = float(progress)
        self.update()

    def frame(self, progress: float | None = None) -> BirdFrame:
        return artwork_frame(self._available, self._progress if progress is None else progress)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        paint_startup_artwork(painter, self._pixmap, QRectF(self.rect()), self._progress,
                              layers=self._layers, pyramids=self._pyramids)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._owner and event.type() in (QEvent.Type.Close, QEvent.Type.Hide):
            self.cancel()
        return False

    def _owner_destroyed(self, _owner=None) -> None:
        self._owner = None
        self.cancel()

    def _application_quitting(self) -> None:
        self._quitting = True
        self.cancel()

    def cancel(self) -> None:
        self.finish(completed=False)

    def finish(self, *, completed: bool = True) -> None:
        if self._finished:
            return
        self._finished = True
        self.animation.stop()
        owner, self._owner = self._owner, None
        if owner is not None:
            owner.removeEventFilter(self)
            if getattr(owner, "_startup_bird_animation", None) is self:
                owner._startup_bird_animation = None
        try:
            # Open the main window before disposing of the only startup surface.
            # The last animation frame is already fully transparent at this point.
            if completed:
                self.completed.emit()
            elif not self._quitting:
                self.cancelled.emit()
        finally:
            self.hide()
            self._pyramids = None
            self.deleteLater()


def show_startup_animation(window: QWidget) -> StartupBirdAnimation | None:
    if not startup_animation_enabled() or window.isMinimized():
        return None
    existing = getattr(window, "_startup_bird_animation", None)
    if existing is not None:
        return existing
    app = QApplication.instance()
    screen = window.screen() or (app.primaryScreen() if app is not None else None)
    if screen is None:
        return None
    icon_path = Path(__file__).resolve().parent / "assets" / "reportflow_splash.png"
    if not icon_path.is_file():
        return None
    pixmap = QPixmap(str(icon_path))
    if pixmap.isNull() or (pixmap.width(), pixmap.height()) != ARTWORK_SIZE:
        return None
    layers = load_startup_layers()
    if layers is None:
        return None
    overlay = StartupBirdAnimation(pixmap, screen.availableGeometry(), window, screen=screen, layers=layers)
    window._startup_bird_animation = overlay
    overlay.start()
    return overlay


def open_workspace_with_startup_animation(window: QWidget) -> StartupBirdAnimation | None:
    """Keep the prepared workspace hidden until the complete startup animation ends."""
    existing = getattr(window, "_startup_bird_animation", None)
    if existing is not None:
        return existing
    if window.isVisible():
        return None
    prepare = getattr(window, "prepare_workspace", None)
    if callable(prepare):
        prepare()
    else:
        window.winId()
    overlay = show_startup_animation(window)
    if overlay is None:
        window.open_workspace()
        return None
    overlay.completed.connect(window.open_workspace)
    app = QApplication.instance()
    if app is not None:
        # A never-shown main window cannot trigger Qt's lastWindowClosed on cancel.
        overlay.cancelled.connect(app.quit)
    return overlay
