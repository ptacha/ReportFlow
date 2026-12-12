"""The favorites divider spans the cards with a clear gap before the scrollbar."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.paths import AppPaths
from app.storage import ScenarioRepository


ROOT = Path(__file__).resolve().parents[1]


def test_favorites_divider_uses_full_width_grid_contract() -> None:
    source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert "self.scenario_grid.setAlignment(Qt.AlignmentFlag.AlignTop)" in source
    assert "self.scenario_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)" not in source
    assert "self.scenario_grid.setColumnStretch(column, 1 if column == columns - 1 else 0)" in source
    assert "self.scenario_grid.addWidget(self._favorites_separator, row, 0, 1, columns)" in source
    assert "Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop" in source
    assert "self.scenario_grid.setContentsMargins(4, 4, 4, 4)" in source


def test_gui_favorites_divider_host_keeps_symmetric_grid_margins(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires an actual Qt layout to measure geometry")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow, ScenarioCard

    app = QApplication.instance() or QApplication([])
    data_dir = tmp_path / "data"
    scenarios_dir = data_dir / "scenarios"
    scenarios_dir.mkdir(parents=True)
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    paths = AppPaths(app_dir=tmp_path, data_dir=data_dir,
                     scenarios_dir=scenarios_dir, logs_dir=log_dir,
                     portable_mode=True)
    repo = ScenarioRepository(paths)
    favorite = repo.create_scenario("Alpha")
    for name in ("Beta", "Gamma", "Delta", "Epsilon"):
        repo.create_scenario(name)
    repo.set_scenario_favorite(str(favorite["id"]), True)

    window = MainWindow(repository=repo, paths=paths)
    try:
        window.show()
        for width in (980, 1220, 1460, 1800):
            window.resize(width, 790)
            app.processEvents()
            window._relayout_scenario_grid()
            app.processEvents()
            separator = window._favorites_separator
            assert separator.isVisible(), f"Missing divider at window width {width}"
            host = window.scenario_grid_host
            margins = window.scenario_grid.contentsMargins()
            left = separator.x()
            right = host.width() - (separator.x() + separator.width())
            assert abs(left - margins.left()) <= 2, (width, left, margins.left())
            expected_right = margins.right()
            assert abs(right - expected_right) <= 2, (width, right, expected_right)
            # A stretched final column must not change the fixed-size cards.
            cards = [tile for tile in window._scenario_tiles if isinstance(tile, ScenarioCard)]
            assert all(card.width() == 350 for card in cards)
            assert window.scenario_grid.columnStretch(window._scenario_grid_columns - 1) == 1

        window.scenario_search.setText("Alpha")
        app.processEvents()
        assert not window._favorites_separator.isVisible()
    finally:
        window.close()
