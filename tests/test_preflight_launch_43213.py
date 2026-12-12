from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PreflightLaunch43213Tests(unittest.TestCase):
    def test_scenario_check_is_mandatory_in_run_scenario(self) -> None:
        source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        fn = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "run_scenario")
        text = ast.get_source_segment(source, fn) or ""
        self.assertIn("self.tabs.setCurrentWidget(self.history_tab)", text)
        self.assertIn("self.terminal_tab.start_check", text)
        self.assertNotIn("ScenarioCheckDialog", text)
        completed = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_scenario_preflight_completed")
        completed_text = ast.get_source_segment(source, completed) or ""
        self.assertIn('getattr(summary, "runnable", False)', completed_text)
        self.assertIn("snapshot_override=snapshot", completed_text)

    def test_scenario_check_button_removed_from_task_list(self) -> None:
        source = (ROOT / "app/ui/step_chain.py").read_text(encoding="utf-8")
        self.assertNotIn("check_requested", source)
        self.assertNotIn("configure_round_scenario_check_button", source)
        self.assertNotIn('setToolTip("Szenarioprüfung")', source)

    def test_legacy_check_window_shell_is_removed_but_terminal_colors_remain(self) -> None:
        source = (ROOT / "app/ui/check_window.py").read_text(encoding="utf-8")
        self.assertIn('CHECK_BACKGROUND = "#050505"', source)
        self.assertNotIn("CheckWindowBase", source)
        self.assertNotIn("CHECK_WINDOW_WIDTH", source)
        self.assertNotIn("SegmentedProgressBar", source)

    def test_startup_check_is_removed_from_normal_program_start(self) -> None:
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("StartupCheckDialog", source)
        self.assertNotIn("startup_dialog.run_checks", source)
        self.assertFalse((ROOT / "app/ui/startup_screen.py").exists())


if __name__ == "__main__":
    unittest.main()
