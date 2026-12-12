"""Processor-chip worker icons are compact and use scenario border colors."""
from __future__ import annotations

from pathlib import Path

import pytest


PALETTE = {3: "#0F6CBD", 6: "#F57C00", 9: "#111111"}


def test_worker_chips_share_exact_scenario_border_palette() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    for count, color in PALETTE.items():
        assert f'{count}: "{color}"' in source
    assert 'button.setIcon(process_count_icon(workers, 24, accent))' in source
    assert 'accent = scenario_core_accent(workers)' in source
    assert 'button.setIconSize(QSize(24, 24))' in source
    assert '" background-color: rgba(' in source
    assert 'background: palette(highlight)' not in source


def test_number_replaces_micro_core_grid_without_modifying_worker_logic() -> None:
    source = Path("app/ui/task_visuals.py").read_text(encoding="utf-8")
    assert 'text_rect = QRectF(body)' in source
    assert 'text_rect.translate(0.0, -max(0.0, logical_size * 0.055 - 1.0))' in source
    assert 'painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, str(workers))' in source
    assert 'painter.drawRoundedRect(body' in source
    assert 'for fraction in (0.325, 0.5, 0.675)' in source
    assert 'pixmap.setDevicePixelRatio(scale)' in source
    assert 'rows = workers // columns' not in source
    assert 'for index in range(workers)' not in source[source.index('def process_count_icon'):source.index('def configure_action_tool_button')]
    from app.core.parallel_workers import WORKER_OPTIONS, normalise_parallel_workers
    assert WORKER_OPTIONS == (3, 6, 9)
    assert tuple(normalise_parallel_workers(x) for x in (1, 3, 4, 6, 7, 9)) == (3, 3, 6, 6, 9, 9)


def test_chip_paint_and_selector_high_dpi_offscreen() -> None:
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import ScenarioCard, scenario_core_accent
    from app.ui.task_visuals import process_count_icon

    app = QApplication.instance() or QApplication([])
    card = ScenarioCard(
        "chips", "Test", "", "pending", editable=True, locked=False,
        can_start=True, can_stop=False, parallel_workers=6,
    )
    try:
        assert tuple(card.parallel_buttons) == (3, 6, 9)
        assert card.parallel_buttons[6].isChecked()
        for count, hex_color in PALETTE.items():
            button = card.parallel_buttons[count]
            assert button.iconSize() == QSize(24, 24)
            assert button.accessibleName() == f"x{count} Worker"
            assert scenario_core_accent(count) == QColor(hex_color)
            icon = process_count_icon(count, 24, scenario_core_accent(count))
            assert not icon.isNull()
            pixmap = icon.pixmap(QSize(24, 24))
            assert not pixmap.isNull()
            image = pixmap.toImage()
            # On Windows, font hinting and device scaling move the glyph by
            # a pixel or two. Check for a visible patch of the chip fill,
            # rather than relying on a single pixel near the outline.
            target = QColor(hex_color)
            matching_pixels = 0
            for y in range(image.height()):
                for x in range(image.width()):
                    pixel = image.pixelColor(x, y)
                    if (pixel.alpha() > 220
                            and abs(pixel.red() - target.red()) < 30
                            and abs(pixel.green() - target.green()) < 30
                            and abs(pixel.blue() - target.blue()) < 30):
                        matching_pixels += 1
            assert matching_pixels >= 8, f'x{count}: chip fill did not render' 
        card.parallel_buttons[9].click()
        assert card.parallel_buttons[9].isChecked()
        assert card.parallel_buttons[9].iconSize() == QSize(24, 24)
        assert "#111111" in card.parallel_buttons[9].styleSheet()
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()
