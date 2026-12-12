from pathlib import Path


def test_scenario_cards_have_fixed_width_for_five_column_minimum_layout() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert "SCENARIO_CARD_WIDTH = 350" in source
    assert "SCENARIO_GRID_SPACING = 10" in source
    assert "self.setFixedWidth(SCENARIO_CARD_WIDTH)" in source
    assert "wrapper.setFixedSize(SCENARIO_CARD_WIDTH, SCENARIO_CARD_HEIGHT)" in source
    assert "(SCENARIO_CARD_WIDTH + SCENARIO_GRID_SPACING)" in source


def test_five_fixed_cards_need_1790_pixels_inside_grid() -> None:
    card_width = 350
    spacing = 10
    assert card_width * 5 + spacing * 4 == 1790
