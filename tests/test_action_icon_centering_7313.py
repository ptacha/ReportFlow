"""Visible glyphs are centered in the existing compact action buttons."""
from __future__ import annotations

import os

import pytest

from app.version_history import VERSION_HISTORY_ROWS


@pytest.fixture(scope="module")
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-centered-icons-test"])
    yield app


def test_text_extraction_version_description_is_standalone_and_exact():
    versions = [version for version, _description in VERSION_HISTORY_ROWS]
    text_extraction_version = versions.index("7.3.1.4")
    assert VERSION_HISTORY_ROWS[text_extraction_version - 1][0] == "**7.3.1.3 Signatur**"
    assert VERSION_HISTORY_ROWS[text_extraction_version] == (
        "7.3.1.4",
        "Добавление новой задачи по извлечению частей текста по заданному параметру",
    )


@pytest.mark.parametrize("name", [
    "add", "back", "forward", "cancel", "save", "play", "stop", "copy",
    "edit", "delete", "up", "down", "position", "preview", "configure",
    "settings", "refresh", "info", "file", "folder", "lock", "unlock",
])
@pytest.mark.parametrize("size", [17, 18, 20])
def test_small_action_icon_visible_shape_is_centered(name, size, qt_app):
    from app.ui.task_visuals import action_icon

    assert qt_app is not None
    pixmap = action_icon(name, size).pixmap(size, size)
    image = pixmap.toImage()
    points = [
        (x, y) for y in range(image.height()) for x in range(image.width())
        if ((int(image.pixel(x, y)) >> 24) & 0xff) >= 16
    ]
    assert points, f"Icon {name} is empty"
    min_x, max_x = min(x for x, _ in points), max(x for x, _ in points)
    min_y, max_y = min(y for _, y in points), max(y for _, y in points)
    assert abs((min_x + max_x) / 2 - (image.width() - 1) / 2) <= 1, name
    assert abs((min_y + max_y) / 2 - (image.height() - 1) / 2) <= 1, name


@pytest.mark.parametrize("button_size,icon_size", [(26, 17), (28, 18)])
def test_compact_action_button_only_paints_icon_with_zero_widget_margins(button_size, icon_size, qt_app):
    from PySide6.QtCore import Qt, QSize
    from PySide6.QtWidgets import QToolButton
    from app.ui.task_visuals import configure_action_tool_button

    assert qt_app is not None
    button = QToolButton()
    configure_action_tool_button(button, "edit", button_size=button_size, icon_pixels=icon_size)
    assert button.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
    assert button.iconSize() == QSize(icon_size, icon_size)
    assert button.size() == QSize(button_size, button_size)
    margins = button.contentsMargins()
    assert (margins.left(), margins.top(), margins.right(), margins.bottom()) == (0, 0, 0, 0)
    button.close()
