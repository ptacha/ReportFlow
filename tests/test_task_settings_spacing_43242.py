from pathlib import Path


DIALOGS = Path(__file__).resolve().parents[1] / "app" / "ui" / "dialogs.py"


def test_all_task_settings_share_fixed_lower_spacing():
    source = DIALOGS.read_text(encoding="utf-8")
    build = source[source.index("def _build_settings_page"):source.index("def _activate_settings")]
    assert "QSpacerItem" in build
    assert "QSizePolicy.Policy.Fixed" in build
    assert "QSizePolicy.Policy.Expanding" not in build[build.index("self._settings_bottom_spacer"):build.index("scroll.setWidget(content)")]


def test_task_activation_does_not_reintroduce_type_specific_expanding_gap():
    source = DIALOGS.read_text(encoding="utf-8")
    block = source[source.index("def _activate_settings"):source.index("def _update_for_type")]
    spacer = block[block.index("if self._settings_bottom_spacer is not None:"):block.index("if self._input_group is not None:")]
    assert "QSizePolicy.Policy.Fixed" in spacer
    assert "QSizePolicy.Policy.Expanding" not in spacer
    assert 'step_type == "convert_data_type"' not in spacer
