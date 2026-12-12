from pathlib import Path
import unittest


class ScenarioSearchSourceTests(unittest.TestCase):
    def test_scenario_tab_has_live_search(self) -> None:
        source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('self.scenario_search = QLineEdit(tab)', source)
        self.assertIn('self.scenario_search.setPlaceholderText("Szenario suchen…")', source)
        self.assertIn('self.scenario_search.setClearButtonEnabled(True)', source)
        self.assertIn('self.scenario_search.textChanged.connect(self._apply_scenario_search)', source)

    def test_search_is_name_based_and_keeps_create_tile_visible(self) -> None:
        source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('query = str(text or "").strip().casefold()', source)
        self.assertIn('name = str(getattr(card, "search_name", "") or "").casefold()', source)
        self.assertIn('card.setVisible(not query or query in name)', source)
        self.assertIn('if not isinstance(tile, ScenarioCard):', source)
        self.assertIn('tile.setVisible(True)', source)

    def test_filter_reapplies_after_refresh(self) -> None:
        source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('self._apply_scenario_search(self.scenario_search.text())', source)


if __name__ == "__main__":
    unittest.main()
