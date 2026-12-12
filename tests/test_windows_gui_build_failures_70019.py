"""Regressions for the Windows GUI test failures reported in 7.0.0.16.

The full Qt widget behaviour is verified by the original GUI tests on Windows.
These platform-independent tests guard the two false test failures and the
required deferred scroll restore contract when Qt's new range is not ready.
"""
from __future__ import annotations

from pathlib import Path

from app.core.scenario_validation import validate_scenario
from app.dependencies import preview_dependency_steps
from app.task_catalog import STEP_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]


def test_independent_csv_preview_validates_only_selected_ready_task():
    steps = [
        {"id": f"step_{n}", "name": f"Step {n}", "type": "csv_load",
         "inputs": {}, "output": f"out_{n}",
         "settings": {**STEP_TEMPLATES["csv_load"], "file": f"unused_{n}.csv"}}
        for n in range(19)
    ]
    steps.append({
        "id": "last", "name": "Last", "type": "csv_load", "inputs": {},
        "output": "last_out",
        "settings": {**STEP_TEMPLATES["csv_load"], "file": "last.csv",
                     "automatic_columns": ["Spalte1"]},
    })
    selected = preview_dependency_steps(steps, "last")
    assert [step["id"] for step in selected] == ["last"]
    assert validate_scenario({"steps": selected}, require_export=False) == []
    # A truly incomplete CSV task must still be rejected by validation:
    invalid = {**selected[0], "settings": {**selected[0]["settings"], "automatic_columns": []}}
    assert validate_scenario({"steps": [invalid]}, require_export=False)


def test_exclusion_button_test_uses_pyside6_property_accessor():
    source = (ROOT / "tests/test_source_exclusion_editor_gui_7009.py").read_text(encoding="utf-8")
    assert "browse.autoRaise()" in source
    assert "isAutoRaise()" not in source


def test_scroll_restoration_awaits_final_windows_scrollbar_range():
    source = (ROOT / "app/ui/step_chain.py").read_text(encoding="utf-8")
    assert "self.verticalScrollBar().rangeChanged.connect(self._on_scroll_range_changed)" in source
    assert "return abs(actual_y - viewport_y) <= 2" in source
    assert "self._pending_scroll_snapshot = snapshot" in source
    assert "self._pending_reveal_step_id = selected_id" in source
    assert "self.select_step(selected_id, emit=False, ensure_visible=False)" in source
    assert "self._scroll_restore_timer = QTimer(self)" in source
