from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TerminalSessionIsolation43246Tests(unittest.TestCase):
    def test_live_and_history_views_are_isolated(self):
        source = (ROOT / "app" / "ui" / "terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn('self._live_entries: list[tuple[str, str, str]] = []', source)
        self.assertIn('self._view_mode = "live"', source)
        self.assertIn('self._view_mode = "current" if current_scenario else "details"', source)
        self.assertIn('if self._view_mode in {"live", "current", "check"}:', source)
        self.assertIn('self._live_entries.append(entry)', source)
        self.assertIn('def _append_visible_log', source)

    def test_history_render_does_not_append_to_live_buffer(self):
        source = (ROOT / "app" / "ui" / "terminal_tab.py").read_text(encoding="utf-8")
        block = source[source.index("def _render_history_page"):source.index("def _run_detail_entries")]
        self.assertIn("self._append_visible_log", block)
        self.assertNotIn("self.append_log(", block)

    def test_live_session_restores_only_the_visible_tail(self):
        source = (ROOT / "app" / "ui" / "terminal_tab.py").read_text(encoding="utf-8")
        self.assertIn('self._live_session_id = str(run_id or "")', source)
        block = source[source.index("def show_live_session"):source.index("def append_execution_log")]
        self.assertIn("for entry in _live_tail(self._live_entries)", block)
        self.assertIn("self._append_visible_log(*entry)", block)


if __name__ == "__main__":
    unittest.main()
