"""Editing and reordering tasks must not jump the constructor to its top."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from app.task_catalog import STEP_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]


def test_scroll_restoration_is_anchored_to_task_id_not_row_or_absolute_scroll():
    source = (ROOT / "app/ui/step_chain.py").read_text(encoding="utf-8")
    main = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'card.mapTo(self.viewport(), QPoint(0, 0)).y()' in source
    assert 'scrollbar.setValue(int(scrollbar.value() + current_y - viewport_y))' in source
    assert 'self.restore_scroll_snapshot(scroll_snapshot)' in source
    assert 'self._scroll_restore_timer = QTimer(self)' in source
    assert 'self.verticalScrollBar().rangeChanged.connect(self._on_scroll_range_changed)' in source
    assert 'self._pending_reveal_step_id = selected_id' in source
    assert 'self._step_editor_scroll_snapshot = (' in main
    assert 'self.step_chain.restore_scroll_snapshot(self._step_editor_scroll_snapshot)' in main
    assert 'scroll_snapshot=snapshot' in main


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires a real Windows/Qt widget layout")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-step-scroll-test"])
    yield app


def make_steps(count=22):
    return [
        {
            "id": f"step_{index}",
            "type": "file_list",
            "name": f"Aufgabe {index}",
            "inputs": {},
            "output": f"files_{index}",
            "settings": copy.deepcopy(STEP_TEMPLATES["file_list"]),
        }
        for index in range(count)
    ]


def fill_chain(chain, steps, selected_id):
    chain.set_steps(
        steps,
        rows_by_id={},
        additional_rows_by_id={},
        type_categories={"file_list": "Datenquellen"},
        output_labels={},
        selected_step_id=selected_id,
    )


def process_layout(qt_app):
    for _ in range(4):
        qt_app.processEvents()


def put_card_near_top(chain, qt_app, step_id, margin=95):
    from PySide6.QtCore import QPoint
    process_layout(qt_app)
    card = chain._cards[step_id]
    content_y = card.mapTo(chain.container, QPoint(0, 0)).y()
    bar = chain.verticalScrollBar()
    assert bar.maximum() > 300, "The test must exercise a genuinely scrollable task list"
    bar.setValue(max(0, min(bar.maximum(), content_y - margin)))
    process_layout(qt_app)
    viewport_y = card.mapTo(chain.viewport(), QPoint(0, 0)).y()
    assert bar.value() > 0
    assert 0 <= viewport_y < chain.viewport().height()
    return viewport_y


def assert_card_remains_in_place(chain, qt_app, step_id, original_y, tolerance=10):
    from PySide6.QtCore import QPoint
    process_layout(qt_app)
    viewport_y = chain._cards[step_id].mapTo(chain.viewport(), QPoint(0, 0)).y()
    assert abs(viewport_y - original_y) <= tolerance, (
        f"Task {step_id} moved to viewport y={viewport_y}, previously {original_y}"
    )
    assert chain.selected_step_id() == step_id
    assert chain.verticalScrollBar().value() > 0


def test_reordering_selected_task_up_or_down_keeps_it_at_same_viewport_position(qt_app):
    from app.ui.step_chain import StepChainWidget
    steps = make_steps()
    chain = StepChainWidget()
    chain.resize(850, 420)
    chain.show()
    fill_chain(chain, steps, "step_10")
    original_y = put_card_near_top(chain, qt_app, "step_10")

    steps[9], steps[10] = steps[10], steps[9]
    fill_chain(chain, steps, "step_10")
    assert_card_remains_in_place(chain, qt_app, "step_10", original_y)

    steps[9], steps[10] = steps[10], steps[9]
    fill_chain(chain, steps, "step_10")
    assert_card_remains_in_place(chain, qt_app, "step_10", original_y)
    chain.close()


def test_editing_a_task_with_changed_description_preserves_the_card_anchor(qt_app):
    from app.ui.step_chain import StepChainWidget
    steps = make_steps()
    chain = StepChainWidget()
    chain.resize(850, 420)
    chain.show()
    fill_chain(chain, steps, "step_12")
    original_y = put_card_near_top(chain, qt_app, "step_12")

    steps[12]["name"] = "Bearbeitete Aufgabe"
    steps[12]["description"] = "Langer Kommentar " * 25
    fill_chain(chain, steps, "step_12")
    assert_card_remains_in_place(chain, qt_app, "step_12", original_y)
    chain.close()


def test_copy_still_reveals_new_task_without_forcing_old_card_position(qt_app):
    from PySide6.QtCore import QPoint
    from app.ui.step_chain import StepChainWidget
    steps = make_steps()
    chain = StepChainWidget()
    chain.resize(850, 420)
    chain.show()
    fill_chain(chain, steps, "step_13")
    put_card_near_top(chain, qt_app, "step_13")

    duplicate = copy.deepcopy(steps[13])
    duplicate["id"] = "copied_step"
    duplicate["output"] = "copied_files"
    steps.insert(14, duplicate)
    fill_chain(chain, steps, "copied_step")
    process_layout(qt_app)
    assert chain.selected_step_id() == "copied_step"
    card_y = chain._cards["copied_step"].mapTo(chain.viewport(), QPoint(0, 0)).y()
    assert -10 < card_y < chain.viewport().height(), "The newly copied task must remain visible"
    chain.close()


def test_main_window_edit_cancel_and_save_return_to_edited_task(qt_app, tmp_path):
    from PySide6.QtCore import QPoint
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow

    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Scroll Test")
    scenario["steps"] = make_steps(18)
    repo.save_scenario(scenario)

    window = MainWindow(repo, paths)
    window.resize(1750, 820)
    window.show()
    window.tabs.setCurrentWidget(window.constructor_tab)
    process_layout(qt_app)
    anchor_id = "step_10"
    chain = window.step_chain
    chain.select_step(anchor_id)
    original_y = put_card_near_top(chain, qt_app, anchor_id)

    window.edit_step_by_id(anchor_id)
    assert window._step_editor_active
    window._cancel_step_editor()
    assert_card_remains_in_place(chain, qt_app, anchor_id, original_y)

    window.edit_step_by_id(anchor_id)
    assert window._step_editor_active
    window._save_step_editor()
    assert_card_remains_in_place(chain, qt_app, anchor_id, original_y)

    window.move_step_by_id(anchor_id, -1)
    assert [step["id"] for step in window.current_scenario["steps"]].index(anchor_id) == 9
    assert_card_remains_in_place(chain, qt_app, anchor_id, original_y)
    window.move_step_by_id(anchor_id, 1)
    assert [step["id"] for step in window.current_scenario["steps"]].index(anchor_id) == 10
    assert_card_remains_in_place(chain, qt_app, anchor_id, original_y)
    window.close()
