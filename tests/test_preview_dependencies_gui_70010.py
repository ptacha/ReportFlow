"""Exercise the real MainWindow handler when PySide6 is available (Windows build)."""
from __future__ import annotations

import copy
import pytest


def test_main_window_submits_only_needed_tasks_to_preview_worker():
    pytest.importorskip("PySide6")
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.main_window import MainWindow

    steps = [
        {
            "id": f"unused_{i}", "name": f"unused_{i}", "type": "csv_load",
            "inputs": {}, "output": f"output_{i}",
            "settings": {**copy.deepcopy(STEP_TEMPLATES["csv_load"]), "file": "not_read.csv", "automatic_columns": ["Wert"]},
        }
        for i in range(19)
    ]
    steps.append({
        "id": "twentieth", "name": "twentieth", "type": "csv_load", "inputs": {},
        "output": "twentieth_output",
        "settings": {**copy.deepcopy(STEP_TEMPLATES["csv_load"]), "file": "twentieth.csv", "automatic_columns": ["Wert"]},
    })

    class PreviewWindowStub:
        current_scenario = {"id": "preview_70010", "name": "Preview", "steps": steps, "options": {}}
        _step_editor_active = False

        def __init__(self):
            self.called = None

        def _selected_scenario_id(self):
            return "preview_70010"

        def _scenario_worker(self, _scenario_id):
            return None

        def _selected_step_row(self):
            return 19

        def _start_worker(self, mode, target, count, **kwargs):
            self.called = (mode, target, count, kwargs["snapshot_override"])

    window = PreviewWindowStub()
    MainWindow.preview_step(window)
    assert window.called is not None
    mode, target, count, scenario = window.called
    assert mode == "preview"
    assert target == "twentieth"
    assert count == 1
    assert [step["id"] for step in scenario["steps"]] == ["twentieth"]
    assert len(window.current_scenario["steps"]) == 20
