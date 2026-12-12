from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_release_version_61015():
    branding = (ROOT / "app" / "branding.py").read_text(encoding="utf-8")
    assert 'APP_VERSION = "7.5.1.2"' in branding


def test_terminal_supports_current_scenario_snapshot_mode():
    source = (ROOT / "app" / "ui" / "terminal_tab.py").read_text(encoding="utf-8")
    assert 'current_scenario: bool = False' in source
    assert 'self._view_mode = "current" if current_scenario else "details"' in source
    assert 'self._view_mode in {"live", "current", "check"}' in source
    assert 'def clear_display(self)' in source


def test_scenario_selection_refreshes_terminal_from_selected_scenario_only():
    source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    display = source[source.index("    def _display_current_scenario"):source.index("    def _update_constructor_lock_watermark")]
    assert "self._show_current_scenario_terminal()" in display
    helper = source[source.index("    def _show_current_scenario_terminal"):source.index("    def _update_constructor_lock_watermark")]
    assert 'self.repository.latest_run(scenario_id)' in helper
    assert 'current_scenario=True' in helper


def test_manual_info_action_remains_explicit():
    source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    block = source[source.index("    def show_run_details"):source.index("    def open_selected_result")]
    assert "self._selected_run()" in block
    assert "self.terminal_tab.show_run_details(run, STATUS_LABELS)" in block
    assert "current_scenario=True" not in block
