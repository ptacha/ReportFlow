from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN_WINDOW = ROOT / "app" / "ui" / "main_window.py"
STEP_CHAIN = ROOT / "app" / "ui" / "step_chain.py"


def test_constructor_preview_and_settings_keep_half_screen_minimum_width():
    source = MAIN_WINDOW.read_text(encoding="utf-8")
    assert "CONSTRUCTOR_WORKSPACE_MIN_SCREEN_RATIO = 0.50" in source
    assert "screen.availableGeometry().width()" in source
    assert "screen_width * CONSTRUCTOR_WORKSPACE_MIN_SCREEN_RATIO" in source
    assert "workspace.setMinimumWidth(self._constructor_workspace_minimum_width())" in source
    assert "self._update_constructor_workspace_minimum_width()" in source
    # Both preview and task settings live in this one constrained stack.
    assert "self.right_workspace_stack.addWidget(self.preview_panel)" in source
    assert "self.right_workspace_stack.addWidget(self.step_editor_host)" in source


def test_constructor_minimum_is_refreshed_when_main_window_resizes():
    source = MAIN_WINDOW.read_text(encoding="utf-8")
    start = source.index("    def resizeEvent(self, event) -> None:")
    end = source.index("\n    def closeEvent", start)
    block = source[start:end]
    assert "self._update_constructor_workspace_minimum_width()" in block


def test_line_mode_uses_correct_dotted_label_and_quieter_inactive_stroke():
    source = STEP_CHAIN.read_text(encoding="utf-8")
    assert 'self._dotted_lines_button.setText("Nebenlinien")' in source
    assert "width = 3.0 if active else 1.0" in source
    assert "width = 3.0 if active else 2.0" not in source


def test_constructor_reacts_when_dense_routing_increases_task_area_minimum():
    source = MAIN_WINDOW.read_text(encoding="utf-8")
    assert "self.step_chain.minimum_width_changed.connect(self._constructor_step_chain_minimum_changed)" in source
    assert "QTimer.singleShot(0, self._apply_initial_constructor_splitter_size)" in source
