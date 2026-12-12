"""Bookmark divider stays clear of the scrollbar and still covers every card."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.ui.main_window import MainWindow, SCENARIO_CARD_WIDTH


@pytest.mark.parametrize("many_cards", [False, True])
def test_divider_gap_survives_scrollbar_and_repeated_grow_shrink(tmp_path: Path, many_cards: bool):
    app = QApplication.instance() or QApplication([])
    data = tmp_path / "data"
    (data / "scenarios").mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    favorite = repo.create_scenario("Favorite")
    repo.set_scenario_favorite(str(favorite["id"]), True)
    for index in range(20 if many_cards else 1):
        repo.create_scenario(f"Other {index:02d}")
    window = MainWindow(repository=repo, paths=paths)
    window.show()
    selected = str(window.current_scenario["id"])
    try:
        for width in (1220, 1132, 1460, 980, 1800, 1132, 1220):
            window.resize(width, 680)
            for _ in range(3):
                app.processEvents()
            viewport = window.scenario_scroll.viewport()
            divider = window._favorites_separator
            assert divider.isVisible()
            assert window.scenario_scroll.verticalScrollBar().isVisible() is many_cards
            start = divider.mapTo(viewport, QPoint()).x()
            rendered = divider.grab().toImage()
            center_y = rendered.height() // 2
            black_pixels = [
                x for x in range(rendered.width())
                if rendered.pixelColor(x, center_y).alpha() == 255
                and rendered.pixelColor(x, center_y).red() == 0
                and rendered.pixelColor(x, center_y).green() == 0
                and rendered.pixelColor(x, center_y).blue() == 0
            ]
            assert black_pixels and black_pixels[0] == 0
            painted_width = (black_pixels[-1] + 1) / rendered.devicePixelRatio()
            pixel = 1 / rendered.devicePixelRatio()
            end = start + painted_width
            margins = window.scenario_grid.contentsMargins()
            page_inset = window.scenarios_tab.layout().contentsMargins().left()
            cards_end = max(
                tile.mapTo(viewport, QPoint()).x() + tile.width()
                for tile in window._scenario_tiles if not tile.isHidden()
            )
            expected_gap = min(margins.right() + page_inset, viewport.width() - cards_end)
            actual_gap = viewport.width() - end
            assert start == margins.left(), (width, start)
            assert abs(actual_gap - expected_gap) <= pixel, (width, actual_gap, expected_gap)
            assert actual_gap + pixel >= margins.right(), (width, actual_gap)
            assert end + pixel >= cards_end, (width, end, cards_end)
            assert window._scenario_grid_columns == window._scenario_grid_column_count()
            assert all(card.width() == SCENARIO_CARD_WIDTH for card in window._scenario_cards.values())
            assert str(window.current_scenario["id"]) == selected
        window.scenario_search.setText("Favorite")
        app.processEvents()
        assert not window._favorites_separator.isVisible()
        window.scenario_search.clear()
        app.processEvents()
        assert window._favorites_separator.isVisible()
    finally:
        window.close()
