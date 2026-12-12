from pathlib import Path


def test_csv_merge_replacement_uses_inline_radio_choice_with_custom_field() -> None:
    source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
    start = source.index("    def _build_csv_merge(self) -> None:")
    end = source.index("    def set_external_input_selected", start)
    block = source[start:end]

    assert "missing_mode = InlineRadioChoice(" in block
    assert "CSV_MISSING_VALUE_ITEMS" in block
    assert 'missing_custom = self._line("missing_value_custom", "Benutzerdefiniert")' in block
    assert "missing_custom.setFixedWidth(220)" in block
    assert "missing_mode.append_inline_widget(missing_custom)" in block
    assert 'flexible.addRow("Ersatzwert:", missing_mode)' in block
    assert 'flexible.addRow("Eigener Wert:", missing_custom)' not in block


def test_previous_startup_geometry_becomes_window_minimum() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    start = source.index("    def _apply_initial_workspace_geometry(self) -> None:")
    end = source.index("    @staticmethod\n    def _format_run_time", start)
    block = source[start:end]

    # Qt uses the same logical coordinates for the monitor and the minimum size.
    assert block.count("self.setMinimumSize(width, height)") == 1
    assert "self.showMaximized()" in source
