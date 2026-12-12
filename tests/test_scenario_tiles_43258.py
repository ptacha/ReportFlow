from pathlib import Path


def test_scenario_cards_are_tiles_again() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert "SCENARIO_CARD_HEIGHT = 228" in source
    assert "SCENARIO_CARD_WIDTH = 350" in source
    assert "self.setFixedWidth(SCENARIO_CARD_WIDTH)" in source
    assert "self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)" in source
    assert "return max(1, (usable_width + SCENARIO_GRID_SPACING) //" in source
    assert "self.scenario_grid.addWidget(tile, row, column, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)" in source
    assert "self.scenario_grid.addWidget(self._favorites_separator, row, 0, 1, columns)" in source


def test_search_uses_placeholder_without_separate_label() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'self.scenario_search.setPlaceholderText("Szenario suchen…")' in source
    assert 'QLabel("Szenario suchen' not in source
    assert "self._relayout_scenario_grid()" in source
