from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "tests" / "test_connection_mode_toggle_62032.py"


def test_connection_mode_visual_geometry_is_optional_but_functional_gui_stays_mandatory():
    source = TARGET.read_text(encoding="utf-8")

    assert 'REPORTFLOW_RUN_OPTIONAL_VISUAL_GUI_TESTS' in source
    assert source.count('@optional_visual_gui_test') == 3

    # The actual mode switching is release-critical and must not be decorated away.
    functional = 'def test_real_mode_switch_is_exclusive_sticky_and_changes_only_direct_edges(qt_app):'
    assert functional in source
    before = source[: source.index(functional)]
    assert not before.rstrip().endswith('@optional_visual_gui_test')

    # Only pure visual/layout behaviour is optional.
    for name in (
        'test_real_mode_bar_is_centered_in_task_column_and_scrolls_away',
        'test_real_mode_bar_fits_minimum_task_column_width',
        'test_real_mode_bar_uses_preferred_padding_when_task_column_has_room',
    ):
        assert f'@optional_visual_gui_test\ndef {name}(' in source


def test_release_controller_forces_optional_visual_gui_tests_off():
    from tools import run_release_tests as runner

    env = runner._child_env()
    assert env["REPORTFLOW_RUN_OPTIONAL_VISUAL_GUI_TESTS"] == "0"
