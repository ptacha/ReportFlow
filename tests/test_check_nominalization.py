from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class CheckWindowNominalizationTests(unittest.TestCase):
    def test_startup_check_module_is_removed(self) -> None:
        self.assertFalse((ROOT / "app" / "ui" / "startup_screen.py").exists())

    def test_scenario_check_uses_nominalized_status_texts(self) -> None:
        source = (ROOT / "app" / "ui" / "scenario_check_dialog.py").read_text(encoding="utf-8")
        for expected in (
            "Szenariovorbereitung",
            "Gültigkeit von Reihenfolge, Eingaben und Verbindungen",
            "Übereinstimmung gespeicherter Spalten mit den Quellschemas",
            "Lokale und Netzwerkquellen sind erreichbar",
            "Konfliktfreiheit der Ausgabedateien",
            "Verwendung der Ergebnistabellen",
        ):
            self.assertIn(expected, source)
        terminal = (ROOT / "app" / "ui" / "terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn('prefix = "Szenario OK"', terminal)
        self.assertIn('prefix = "Szenario WARNUNG"', terminal)
        self.assertIn('prefix = "Szenario FEHLER"', terminal)
        for obsolete in (
            "Szenario vorbereiten",
            "wird geprüft",
            "Szenarioprüfung abgeschlossen",
            "Szenario ist bereit zur Ausführung",
        ):
            self.assertNotIn(obsolete, source)


if __name__ == "__main__":
    unittest.main()
