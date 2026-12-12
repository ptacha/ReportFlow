"""Startup decoration preserves transparency, responsiveness and normal window lifetime."""
from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, QRect, QRectF, QTimer, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import QApplication, QDialog

from app.qt_callback_guard import capture_qt_callback_exceptions
from app.ui import startup_animation as startup


ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "app/ui/assets/reportflow_splash.png"


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["startup-bird-tests"])


@pytest.fixture
def window(application):
    with capture_qt_callback_exceptions() as errors:
        dialog = QDialog()
        dialog.resize(800, 600)
        dialog.show()
        application.processEvents()
        try:
            yield application, dialog
        finally:
            dialog.close()
            dialog.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            application.processEvents()
    assert not errors


def make_overlay(window):
    _app, dialog = window
    overlay = startup.StartupBirdAnimation(QPixmap(str(ICON)), QRect(0, 0, 800, 600), dialog)
    dialog._startup_bird_animation = overlay
    return overlay


def render_centered_artwork(progress):
    """Keep the settled artwork at source resolution for an exact comparison."""
    pixmap = QPixmap(str(ICON))
    width, height = pixmap.width(), pixmap.height()
    available_height = 1818 / 0.30
    center = startup.COMPOSITION_SOURCE_RECT.center()
    available = QRectF(center.x() - 4000, center.y() - available_height / 2,
                       8000, available_height)
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    startup.paint_startup_artwork(painter, pixmap, available, progress)
    painter.end()
    original = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    original.fill(Qt.GlobalColor.transparent)
    painter = QPainter(original)
    frame = startup.artwork_frame(available, progress)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setOpacity(frame.opacity)
    painter.drawPixmap(frame.rect, pixmap, QRectF(pixmap.rect()))
    painter.end()
    return image, original


@pytest.mark.parametrize("elapsed_ms", [4900, 5000])
def test_arrived_bird_has_no_signature_before_stamp(application, elapsed_ms):
    progress = elapsed_ms / startup.STARTUP_ANIMATION_DURATION_MS
    image, original = render_centered_artwork(progress)
    # The lower letters are clear of the bird's tail and overlapping feet.
    region = QRect(300, 2450, 3100, 700)
    expected = original.copy(region).convertToFormat(QImage.Format.Format_RGBA8888)
    actual = image.copy(region).convertToFormat(QImage.Format.Format_RGBA8888)
    assert sum(alpha >= 8 for alpha in bytes(expected.constBits())[3::4]) > 30000
    assert max(bytes(actual.constBits())[3::4]) < 8
    # The beak and wing remain present while the lettering waits.
    bird_region = QRect(1530, 569, 2120, 1300)
    assert image.copy(bird_region) == original.copy(bird_region)


@pytest.mark.parametrize("size", [(1920, 1152), (960, 600)])
def test_before_stamp_screen_scaling_does_not_reveal_letter_edges(application, size):
    """Scaling a clipped full PNG used to sample hidden golden letter pixels."""
    pixmap = QPixmap(str(ICON))
    layers = startup.load_startup_layers()
    assert layers is not None
    pyramids = tuple(startup.build_artwork_pyramid(layer) for layer in (pixmap, *layers))
    available = QRectF(0, 0, *size)
    progress = 5000 / startup.STARTUP_ANIMATION_DURATION_MS
    actual = QImage(*size, QImage.Format.Format_ARGB32_Premultiplied)
    actual.fill(Qt.GlobalColor.transparent)
    painter = QPainter(actual)
    startup.paint_startup_artwork(painter, pixmap, available, progress, layers=layers, pyramids=pyramids)
    painter.end()
    frame = startup.artwork_frame(available, progress)
    # The eye remains above this source-coordinate boundary. Below it, a clean
    # arriving bird has cyan feet and dark outlines but no golden lettering.
    lower = QRectF(frame.rect.left(), frame.rect.top() + frame.rect.height() * 1900 / 3500,
                   frame.rect.width(), frame.rect.height() * 1600 / 3500)
    pixels = actual.copy(lower.toAlignedRect().intersected(actual.rect())).convertToFormat(QImage.Format.Format_RGBA8888)
    data = bytes(pixels.constBits())
    visible = 0
    golden = 0
    for red, green, blue, alpha in zip(data[0::4], data[1::4], data[2::4], data[3::4]):
        visible += alpha > 32
        golden += alpha > 32 and red - blue > 35 and green - blue > 15
    assert visible > 20
    assert golden == 0


def test_repaired_lettering_extends_under_feet_without_changing_other_pixels(application):
    layers = startup.load_startup_layers()
    assert layers is not None
    original = QPixmap(str(ICON)).toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    repairs = [QRect(2380, 2100, 270, 180), QRect(2860, 2260, 280, 170)]
    # Filled strokes now overlap the bird instead of carrying foot-shaped holes.
    for region in repairs:
        bird = layers[0].toImage().copy(region).convertToFormat(QImage.Format.Format_RGBA8888)
        lettering = layers[1].toImage().copy(region).convertToFormat(QImage.Format.Format_RGBA8888)
        bird_alpha = bytes(bird.constBits())[3::4]
        text = bytes(lettering.constBits())
        filled = sum(under_foot > 32 and alpha > 32 and red - blue > 35 and green - blue > 15
                     for under_foot, red, green, blue, alpha in
                     zip(bird_alpha, text[0::4], text[1::4], text[2::4], text[3::4]))
        assert filled > 80, (region, filled)
    recombined = QImage(original.size(), QImage.Format.Format_ARGB32_Premultiplied)
    recombined.fill(Qt.GlobalColor.transparent)
    painter = QPainter(recombined)
    for layer in reversed(layers):
        painter.drawPixmap(0, 0, layer)
    painter.end()
    # Repairing the hidden strokes leaves the rest of the supplied artwork exact.
    for image in (original, recombined):
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        for region in repairs:
            painter.fillRect(region, Qt.GlobalColor.transparent)
        painter.end()
    assert recombined == original


def test_stamping_letters_stay_behind_the_bird_and_feet(application):
    progress = 6400 / startup.STARTUP_ANIMATION_DURATION_MS
    actual, _original = render_centered_artwork(progress)
    pixmap = QPixmap(str(ICON))
    layers = startup.load_startup_layers()
    assert layers is not None
    available_height = 1818 / 0.30
    center = startup.COMPOSITION_SOURCE_RECT.center()
    available = QRectF(center.x() - 4000, center.y() - available_height / 2,
                       8000, available_height)
    frame = startup.artwork_frame(available, progress)
    stamp = startup.signature_frame(frame, progress)
    bounds = startup.signature_path(QRectF(pixmap.rect())).boundingRect()
    expected = QImage(actual.size(), QImage.Format.Format_ARGB32_Premultiplied)
    expected.fill(Qt.GlobalColor.transparent)
    painter = QPainter(expected)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.save()
    painter.translate(stamp.rect.center())
    painter.rotate(stamp.rotation)
    painter.scale(stamp.rect.width() / bounds.width(), stamp.rect.height() / bounds.height())
    painter.translate(-bounds.center())
    painter.setOpacity(stamp.opacity)
    painter.drawPixmap(0, 0, layers[1])
    painter.restore()
    painter.setOpacity(frame.opacity)
    painter.drawPixmap(frame.rect, layers[0], QRectF(layers[0].rect()))
    painter.end()
    assert actual == expected


def test_artwork_sampler_preserves_source_pixels_and_averages_small_details(application):
    # Thin periodic stripes alias to black if a large source is sampled directly.
    # Their correct reduced coverage is 25% white, independent of sample position.
    source = QImage(512, 64, QImage.Format.Format_ARGB32_Premultiplied)
    source.fill(Qt.GlobalColor.black)
    painter = QPainter(source)
    for x in range(3, 512, 16):
        painter.fillRect(x, 0, 4, 64, Qt.GlobalColor.white)
    painter.end()
    pixmap = QPixmap.fromImage(source)
    pyramid = startup.build_artwork_pyramid(pixmap)
    exact = QImage(source.size(), QImage.Format.Format_ARGB32_Premultiplied)
    exact.fill(Qt.GlobalColor.transparent)
    painter = QPainter(exact)
    startup.draw_artwork_pixmap(painter, pixmap, QRectF(source.rect()), pyramid=pyramid)
    painter.end()
    assert exact == source
    reduced = QImage(32, 4, QImage.Format.Format_ARGB32_Premultiplied)
    reduced.fill(Qt.GlobalColor.transparent)
    painter = QPainter(reduced)
    startup.draw_artwork_pixmap(painter, pixmap, QRectF(reduced.rect()), pyramid=pyramid)
    painter.end()
    for x in range(reduced.width()):
        color = reduced.pixelColor(x, 1)
        assert color.alpha() == 255
        assert 59 <= color.red() <= 69, (x, color.getRgb())
        assert color.red() == color.green() == color.blue()


@pytest.mark.parametrize("elapsed_ms", [7000, 7350])
def test_settled_stamp_restores_the_exact_original_icon(application, elapsed_ms):
    progress = elapsed_ms / startup.STARTUP_ANIMATION_DURATION_MS
    image, original = render_centered_artwork(progress)
    assert image == original


def test_signature_stamps_after_arrival_and_bounces_into_its_original_position():
    available = QRectF(-2560, 0, 2560, 1440)
    duration = startup.STARTUP_ANIMATION_DURATION_MS
    arrived = startup.artwork_frame(available, 5000 / duration)
    assert startup.signature_frame(arrived, 5000 / duration).opacity == 0
    falling = startup.signature_frame(arrived, 5600 / duration)
    pressed = startup.signature_frame(arrived, 6400 / duration)
    rebound = startup.signature_frame(arrived, 6700 / duration)
    settled = startup.signature_frame(arrived, 7000 / duration)
    target = startup.signature_path(arrived.rect).boundingRect()
    assert falling.rect.center().y() < settled.rect.center().y()
    assert falling.rect.width() > settled.rect.width()
    assert falling.rotation < 0
    assert pressed.rect.width() < settled.rect.width() < rebound.rect.width()
    assert settled.rect == target
    assert settled.rotation == 0
    assert settled.opacity == 1
    assert startup.artwork_frame(available, 7000 / duration).rect == arrived.rect


def test_bird_and_stamped_signature_fade_out_together():
    available = QRectF(0, 0, 1920, 1080)
    fading = startup.artwork_frame(available, 0.93)
    assert 0 < fading.opacity < 1
    assert startup.signature_frame(fading, 0.93).opacity == fading.opacity
    finished = startup.artwork_frame(available, 1.0)
    assert startup.signature_frame(finished, 1.0).opacity == finished.opacity == 0


@pytest.mark.parametrize("available", [
    QRectF(0, 0, 1920, 1080),
    QRectF(-2560, -1440, 2560, 1440),
    QRectF(1920, 200, 900, 1600),
    QRectF(-320, 0, 320, 480),
])
def test_flight_stays_on_selected_screen_and_finishes_at_thirty_percent(available):
    initial = startup.bird_frame(available, 0)
    final = startup.bird_frame(available, 5000 / startup.STARTUP_ANIMATION_DURATION_MS)
    assert initial.rect.width() <= 32
    assert initial.rect.center().x() < available.center().x()
    assert initial.rect.center().y() > available.center().y()
    assert abs(final.rect.height() - available.height() * 0.30) < 0.01
    assert abs(final.rect.center().x() - available.center().x()) < 0.01
    assert abs(final.rect.center().y() - available.center().y()) < 0.01
    for index in range(101):
        frame = startup.bird_frame(available, index / 100)
        assert available.contains(frame.rect), frame
        assert 0 <= frame.opacity <= 1
    assert initial.opacity == 0
    assert final.opacity == 1
    assert startup.bird_frame(available, 1).opacity == 0


@pytest.mark.parametrize("available", [
    QRectF(0, 0, 1920, 1080),
    QRectF(-2560, -1440, 2560, 1440),
    QRectF(1920, 200, 900, 1600),
    QRectF(-320, 0, 320, 480),
])
def test_complete_artwork_and_rotated_stamp_fit_selected_screen(available):
    for elapsed_ms in range(0, 7701, 50):
        progress = elapsed_ms / startup.STARTUP_ANIMATION_DURATION_MS
        frame = startup.artwork_frame(available, progress)
        transform = QTransform()
        transform.translate(frame.rect.left(), frame.rect.top())
        transform.scale(frame.rect.width() / startup.ARTWORK_SIZE[0],
                        frame.rect.height() / startup.ARTWORK_SIZE[1])
        visible_bird = transform.mapRect(startup.BIRD_SOURCE_RECT)
        assert available.contains(visible_bird), (elapsed_ms, visible_bird)
        assert visible_bird.height() <= available.height() * 0.30 + 0.01
        if elapsed_ms >= 5000:
            composition = transform.mapRect(startup.COMPOSITION_SOURCE_RECT)
            assert abs(composition.center().x() - available.center().x()) < 0.01
            assert abs(composition.center().y() - available.center().y()) < 0.01
        stamp = startup.signature_frame(frame, progress)
        if stamp.opacity > 0:
            rotated = QTransform()
            rotated.translate(stamp.rect.center().x(), stamp.rect.center().y())
            rotated.rotate(stamp.rotation)
            bounds = rotated.mapRect(QRectF(-stamp.rect.width() / 2, -stamp.rect.height() / 2,
                                             stamp.rect.width(), stamp.rect.height()))
            assert available.contains(bounds), (elapsed_ms, bounds)


@pytest.mark.parametrize("arguments,environment,enabled", [
    (["ReportFlow.exe"], {}, True),
    (["ReportFlow.exe"], {"QT_QPA_PLATFORM": "windows"}, True),
    (["ReportFlow.exe", "--self-test", "marker.txt"], {}, False),
    (["ReportFlow.exe", "--gui-smoke", "marker.txt"], {}, False),
    (["ReportFlow.exe"], {"QT_QPA_PLATFORM": "offscreen"}, False),
    (["ReportFlow.exe"], {"QT_QPA_PLATFORM": "minimal:example"}, False),
    (["ReportFlow.exe"], {"REPORTFLOW_DISABLE_STARTUP_ANIMATION": "true"}, False),
])
def test_automation_headless_and_disabled_launches_skip_decoration(arguments, environment, enabled):
    assert startup.startup_animation_enabled(arguments, environment) is enabled


def test_actual_headless_qt_platform_is_respected_without_environment_hint(application, monkeypatch):
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    if application.platformName().lower() not in {"offscreen", "minimal", "minimalegl", "vnc"}:
        pytest.skip("This regression exercises the headless platform used by the GUI worker")
    assert not startup.startup_animation_enabled(["ReportFlow.exe"])


def test_existing_icon_and_painted_overlay_keep_transparent_background(window):
    app, _dialog = window
    icon = QImage(str(ICON))
    assert icon.hasAlphaChannel()
    assert icon.pixelColor(0, 0).alpha() == 0
    overlay = make_overlay(window)
    overlay.show()
    overlay._set_progress(0.84)
    app.processEvents()
    image = overlay.grab().toImage()
    assert image.hasAlphaChannel()
    assert image.pixelColor(0, 0).alpha() == 0
    assert image.pixelColor(image.width() - 1, image.height() - 1).alpha() == 0
    frame = overlay.frame().rect
    visible = sum(image.pixelColor(x, y).alpha() > 0
                  for x in range(round(frame.left()), round(frame.right()), 5)
                  for y in range(round(frame.top()), round(frame.bottom()), 5))
    assert visible > 100
    overlay.finish()


def test_animation_is_nonblocking_click_through_and_cleans_up_after_flight_stamp_and_fade(window):
    app, dialog = window
    overlay = make_overlay(window)
    heartbeat = []
    QTimer.singleShot(0, lambda: heartbeat.append(True))
    started = time.monotonic()
    overlay.start()
    assert time.monotonic() - started < 1
    app.processEvents()
    assert heartbeat
    assert dialog.isVisible()
    assert overlay.animation.duration() == 7700
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    overlay.animation.setCurrentTime(4500)
    arrived = overlay.frame(5000 / startup.STARTUP_ANIMATION_DURATION_MS)
    assert overlay.frame().rect.center().x() < arrived.rect.center().x()
    overlay.animation.setCurrentTime(5000)
    assert startup.signature_frame(overlay.frame(), overlay._progress).opacity == 0
    frame = overlay.frame().rect
    scale = frame.width() / startup.ARTWORK_SIZE[0]
    composition_center = frame.topLeft() + startup.COMPOSITION_SOURCE_RECT.center() * scale
    assert abs(composition_center.x() - overlay._available.center().x()) < 0.01
    assert abs(composition_center.y() - overlay._available.center().y()) < 0.01
    overlay.animation.setCurrentTime(7000)
    assert startup.signature_frame(overlay.frame(), overlay._progress).opacity == 1
    assert dialog._startup_bird_animation is overlay
    assert overlay.isVisible()
    overlay.animation.setCurrentTime(7700)
    assert dialog._startup_bird_animation is None
    assert not overlay.isVisible()


def test_owner_hiding_cancels_animation_and_releases_reference(window):
    app, dialog = window
    overlay = make_overlay(window)
    overlay.start()
    app.processEvents()
    dialog.hide()
    assert dialog._startup_bird_animation is None
    assert not overlay.isVisible()


def test_missing_icon_does_not_create_a_decoration(window, monkeypatch):
    _app, dialog = window
    empty = QPixmap()
    monkeypatch.setattr(startup, "startup_animation_enabled", lambda: True)
    monkeypatch.setattr(startup, "QPixmap", lambda _path: empty)
    assert startup.show_startup_animation(dialog) is None
    assert not hasattr(dialog, "_startup_bird_animation")


