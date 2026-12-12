"""Direct, dependency-safe task repositioning in the constructor (7.2.0.2)."""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from app.dependencies import move_step_to_index
from app.task_catalog import STEP_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]


def make_steps(count: int = 20):
    return [
        {
            "id": f"step_{number}",
            "name": f"Aufgabe {number}",
            "type": "file_list",
            "output": f"out_{number}",
            "inputs": {},
            "settings": copy.deepcopy(STEP_TEMPLATES["file_list"]),
        }
        for number in range(1, count + 1)
    ]


def test_move_twentieth_task_directly_to_first_in_single_operation():
    tasks = make_steps()
    assert move_step_to_index(tasks, 19, 0)
    assert [step["id"] for step in tasks] == ["step_20"] + [f"step_{x}" for x in range(1, 20)]
    assert len(tasks) == 20


def test_move_first_to_last_keeps_every_other_task_in_original_order():
    tasks = make_steps()
    assert move_step_to_index(tasks, 0, 19)
    assert [step["id"] for step in tasks] == [f"step_{x}" for x in range(2, 21)] + ["step_1"]


def test_move_to_same_position_is_noop():
    tasks = make_steps(6)
    original_ids = [id(step) for step in tasks]
    assert move_step_to_index(tasks, 3, 3)
    assert [id(step) for step in tasks] == original_ids


@pytest.mark.parametrize("source,target", [(-1, 0), (0, -1), (20, 1), (1, 20)])
def test_invalid_index_rejected_without_changes(source, target):
    tasks = make_steps()
    before = list(tasks)
    with pytest.raises(ValueError, match="Ungültige Aufgabenposition"):
        move_step_to_index(tasks, source, target)
    assert tasks == before


def test_refuses_moving_consumer_before_required_producer_without_mutating():
    tasks = make_steps(20)
    tasks[19]["inputs"] = {"table": "out_5"}
    original = list(tasks)
    assert not move_step_to_index(tasks, 19, 0)
    assert tasks == original
    assert [id(step) for step in tasks] == [id(step) for step in original]
    assert move_step_to_index(tasks, 19, 5)
    assert tasks[5]["id"] == "step_20"


def test_refuses_moving_producer_after_its_consumer_without_mutating():
    tasks = make_steps(8)
    tasks[7]["inputs"] = {"table": "out_3"}
    before = list(tasks)
    assert not move_step_to_index(tasks, 2, 7)
    assert tasks == before
    assert move_step_to_index(tasks, 2, 6)
    assert tasks[6]["id"] == "step_3"


def test_additional_result_references_are_respected_during_direct_move():
    from app.source_exclusions import EXCLUDED_OUTPUT_KEY
    tasks = make_steps(5)
    tasks[0]["settings"][EXCLUDED_OUTPUT_KEY] = "skipped"
    tasks[1]["inputs"] = {"table": "skipped"}
    before = list(tasks)
    assert not move_step_to_index(tasks, 1, 0)
    assert tasks == before
    assert move_step_to_index(tasks, 1, 2)
    assert tasks[2]["id"] == "step_2"


def test_editor_wires_position_button_without_changing_existing_arrows():
    chain = (ROOT / "app/ui/step_chain.py").read_text(encoding="utf-8")
    main = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
    icons = (ROOT / "app/ui/task_visuals.py").read_text(encoding="utf-8")
    assert 'configure_action_tool_button(position_button, "position")' in chain
    assert 'position_button.setObjectName("stepMoveToPositionButton")' in chain
    assert 'position_button.clicked.connect(lambda: self.move_to_position_requested.emit(self.step_id))' in chain
    assert 'card.move_to_position_requested.connect(self.move_to_position_requested.emit)' in chain
    assert 'self.step_chain.move_to_position_requested.connect(self.move_step_to_position_by_id)' in main
    assert 'TaskPositionDialog(row + 1, len(steps), self).chosen_position()' in main
    assert 'class TaskPositionDialog(QDialog):' in (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    assert 'self._save_current_scenario(select_row=target)' in main
    assert 'elif key == "position":' in icons
    assert 'up_button.clicked.connect(lambda: self.move_requested.emit(self.step_id, -1))' in chain
    assert 'down_button.clicked.connect(lambda: self.move_requested.emit(self.step_id, 1))' in chain


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires real Qt GUI")
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication(["reportflow-position-dialog-test"])


def _process(qt_app):
    for _ in range(5):
        qt_app.processEvents()


def test_position_dialog_moves_task_keeps_selection_scroll_and_persists(qt_app, tmp_path, monkeypatch):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QToolButton
    from types import SimpleNamespace
    import app.ui.main_window as main_window_module
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow

    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Jump Test")
    scenario["steps"] = make_steps(20)
    repo.save_scenario(scenario)
    window = MainWindow(repo, paths)
    try:
        window.resize(1750, 850)
        window.show()
        window.tabs.setCurrentWidget(window.constructor_tab)
        _process(qt_app)
        chain = window.step_chain
        chain.select_step("step_20")
        chain.verticalScrollBar().setValue(chain.verticalScrollBar().maximum())
        _process(qt_app)
        seen = []

        def position_dialog(current, maximum, parent):
            seen.append((current, maximum, parent))
            return SimpleNamespace(chosen_position=lambda: (1, True))

        monkeypatch.setattr(main_window_module, "TaskPositionDialog", position_dialog)
        button = chain._cards["step_20"].findChild(QToolButton, "stepMoveToPositionButton")
        assert button is not None and button.isEnabled()
        button.click()
        _process(qt_app)
        assert seen == [(20, 20, window)]
        assert window.current_scenario["steps"][0]["id"] == "step_20"
        assert chain.selected_step_id() == "step_20"
        card_y = chain._cards["step_20"].mapTo(chain.viewport(), QPoint(0, 0)).y()
        assert -10 <= card_y < chain.viewport().height()
        stored = repo.get_scenario(str(window.current_scenario["id"]))
        assert stored["steps"][0]["id"] == "step_20"
    finally:
        window.close()


def test_position_dialog_cancel_and_unchanged_position_leave_order_intact(qt_app, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import app.ui.main_window as main_window_module
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow

    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Jump Cancel Test")
    scenario["steps"] = make_steps(5)
    repo.save_scenario(scenario)
    window = MainWindow(repo, paths)
    try:
        for returned in [(1, False), (3, True)]:
            monkeypatch.setattr(main_window_module, "TaskPositionDialog", lambda *args, value=returned: SimpleNamespace(chosen_position=lambda: value))
            original = [step["id"] for step in window.current_scenario["steps"]]
            window.move_step_to_position_by_id("step_3")
            assert [step["id"] for step in window.current_scenario["steps"]] == original
    finally:
        window.close()


def test_position_dialog_plain_input_matches_reportflow_and_validates_range(qt_app):
    from PySide6.QtWidgets import QDialogButtonBox, QPushButton, QLineEdit, QSpinBox
    from app.ui.dialogs import FORM_CONTROL_HEIGHT, TaskPositionDialog

    dialog = TaskPositionDialog(20, 20)
    try:
        edit = dialog.findChild(QLineEdit, "TaskPositionInput")
        actions = dialog.findChild(QDialogButtonBox, "TaskPositionButtons")
        assert edit is not None
        assert actions is not None
        assert dialog.findChildren(QSpinBox) == []
        assert edit.height() == FORM_CONTROL_HEIGHT
        assert edit.width() == 90
        assert "padding-left: 9px" in edit.styleSheet()
        assert edit.validator() is not None
        assert edit.text() == "20"
        ok = actions.button(QDialogButtonBox.StandardButton.Ok)
        for invalid in ("", "0", "21", "1.5", "abc"):
            edit.setText(invalid)
            assert not ok.isEnabled()
            assert dialog._position_value() is None
        for valid in ("1", "20"):
            edit.setText(valid)
            assert ok.isEnabled()
            assert dialog._position_value() == int(valid)
        assert all(button.height() == FORM_CONTROL_HEIGHT for button in actions.findChildren(QPushButton))
        assert actions.button(QDialogButtonBox.StandardButton.Cancel).text() == "Abbrechen"
    finally:
        dialog.close()


def test_up_and_down_arrows_remain_clickable_for_dependent_neighbours(qt_app):
    from PySide6.QtWidgets import QToolButton
    from app.ui.step_chain import StepChainWidget

    tasks = make_steps(3)
    tasks[1]["inputs"] = {"table": tasks[0]["output"]}
    chain = StepChainWidget()
    try:
        chain.set_steps(
            tasks, rows_by_id={}, additional_rows_by_id={},
            type_categories={}, output_labels={},
        )
        first = chain._cards["step_1"]
        second = chain._cards["step_2"]
        third = chain._cards["step_3"]
        assert not first.findChild(QToolButton, "stepMoveUpButton").isEnabled()
        assert first.findChild(QToolButton, "stepMoveDownButton").isEnabled()
        # A dependency conflict will be explained by the window on click,
        # rather than making the control inexplicably grey.
        assert second.findChild(QToolButton, "stepMoveUpButton").isEnabled()
        assert second.findChild(QToolButton, "stepMoveDownButton").isEnabled()
        assert third.findChild(QToolButton, "stepMoveUpButton").isEnabled()
        assert not third.findChild(QToolButton, "stepMoveDownButton").isEnabled()
    finally:
        chain.close()


def test_arrow_move_rejects_dependency_violation_with_message(qt_app, tmp_path, monkeypatch):
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.ui.main_window import MainWindow
    from PySide6.QtWidgets import QMessageBox
    import app.ui.main_window as main_window_module

    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    scenario = repo.create_scenario("Dependency Move Test")
    tasks = make_steps(3)
    tasks[1]["inputs"] = {"table": tasks[0]["output"]}
    scenario["steps"] = tasks
    repo.save_scenario(scenario)
    window = MainWindow(repo, paths)
    messages = []
    monkeypatch.setattr(
        main_window_module.QMessageBox, "information",
        lambda *_args: messages.append(_args[2]),
    )
    try:
        before = [task["id"] for task in window.current_scenario["steps"]]
        window.move_step_by_id("step_2", -1)
        assert [task["id"] for task in window.current_scenario["steps"]] == before
        assert len(messages) == 1 and "Ergebnistabellen" in messages[0]
    finally:
        window.close()
