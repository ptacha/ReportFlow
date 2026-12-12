from __future__ import annotations

import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class UiStandardization43212Tests(unittest.TestCase):
    def test_terminal_is_log_only_and_legacy_check_dialog_is_removed(self) -> None:
        shell = (ROOT / "app/ui/check_window.py").read_text(encoding="utf-8")
        self.assertIn("CHECK_BACKGROUND", shell)
        self.assertNotIn("CheckWindowBase", shell)
        self.assertNotIn("SegmentedProgressBar", shell)
        terminal = (ROOT / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn("CHECK_BACKGROUND", terminal)
        self.assertNotIn("SegmentedProgressBar", terminal)
        self.assertNotIn("self.progress", terminal)
        self.assertNotIn("QProgressBar", terminal)
        shared = (ROOT / "app/ui/segmented_progress.py").read_text(encoding="utf-8")
        self.assertIn("preferred_segment_width", shared)
        self.assertIn("painter.drawRect", shared)

    def test_scenario_check_summary_has_compact_pipe_format(self) -> None:
        source = (ROOT / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn('details = f"{task_count} Aufgaben | {errors} Fehler | {warnings} Warnungen"', source)
        self.assertIn('prefix = "Szenario OK"', source)
        self.assertIn('prefix = "Szenario WARNUNG"', source)
        self.assertIn('prefix = "Szenario FEHLER"', source)

    def test_step_save_does_not_reload_all_scenarios(self) -> None:
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        target = next(
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_save_current_scenario"
        )
        calls = []
        for node in ast.walk(target):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    calls.append(node.func.attr)
                elif isinstance(node.func, ast.Name):
                    calls.append(node.func.id)
        self.assertNotIn("refresh_scenarios", calls)
        self.assertIn("refresh_steps", calls)
        self.assertIn("_update_scenario_card", calls)

    def test_task_options_use_nominalized_labels(self) -> None:
        source = (ROOT / "app/ui/dialogs.py").read_text(encoding="utf-8")
        expected = (
            "Abbruch der Ausführung",
            "Anlage einer leeren Spalte",
            "Einbeziehung von Unterordnern",
            "Beibehaltung passender Zeilen",
            "Entfernung passender Zeilen",
            "Separate Ausgabe entfernter Duplikate",
            "Quellennachweis als Zusatzspalte",
            "Textkonvertierung",
        )
        for label in expected:
            self.assertIn(label, source)
        obsolete = (
            '"Berücksichtigung versteckter Dateien"',
            '"Verarbeitung stoppen"',
            '"Unterordner durchsuchen"',
            '"Versteckte Dateien berücksichtigen"',
            '"Passende Zeilen behalten"',
            '"Passende Zeilen entfernen"',
            '"Kopfzeile fixieren"',
            '"Autofilter aktivieren"',
            '"Spaltenbreite automatisch anpassen"',
            '"Text in Zellen umbrechen"',
            '"Quelltabelle hinzufügen"',
        )
        for label in obsolete:
            self.assertNotIn(label, source)


if __name__ == "__main__":
    unittest.main()
