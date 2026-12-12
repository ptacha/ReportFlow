from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ExecutionUi43220Tests(unittest.TestCase):
    def test_terminal_and_history_are_combined_with_vertical_splitter(self):
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('self.tabs.addTab(self.history_tab, "Terminal / Verlauf")', source)
        self.assertIn('splitter = ExecutionSplitter(Qt.Orientation.Vertical)', source)
        self.assertIn('splitter.addWidget(self.terminal_tab)', source)
        self.assertIn('splitter.addWidget(self.history_table)', source)
        self.assertNotIn('self.tabs.addTab(self.terminal_tab, "Terminal")', source)

    def test_run_details_use_terminal_instead_of_dialog(self):
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        block = source[source.index("def show_run_details"):source.index("def open_selected_result")]
        self.assertIn("self.terminal_tab.show_run_details", block)
        self.assertNotIn("QDialog", block)
        terminal = (ROOT / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn("def show_run_details", terminal)
        self.assertIn("Protokolldatei", terminal)

    def test_running_scenario_has_full_tab_watermark(self):
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('watermark.setText("SZENARIO WIRD AUSGEFÜHRT")', source)
        self.assertIn("running = self._current_scenario_is_running()", source)

    def test_filter_ui_exposes_character_count_conditions(self):
        source = (ROOT / "app/ui/dialogs.py").read_text(encoding="utf-8")
        for text in (
            "Zeichenanzahl gleich", "Zeichenanzahl größer als",
            "Zeichenanzahl kleiner als", "Zeichenanzahl zwischen",
        ):
            self.assertIn(text, source)


if __name__ == "__main__":
    unittest.main()
