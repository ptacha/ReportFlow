"""Structural regressions for the 7.2.0.2 editor/UI refinements.

These complement the real Qt widget tests on Windows: the source-only test
suite must also detect a return to modal exclusion editing or the unstyled
native integer input dialog.
"""
from __future__ import annotations

import ast
from pathlib import Path

from app.branding import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = ROOT / "app/ui/dialogs.py"
MAIN = ROOT / "app/ui/main_window.py"


def _class_methods(path: Path, class_name: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {method.name for method in node.body if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))}
    raise AssertionError(f"Missing class: {class_name}")


def test_release_version_and_direct_exclusion_methods():
    assert APP_VERSION == "7.5.1.2"
    methods = _class_methods(DIALOGS, "ExcludedPathsEditor")
    assert "_edit_values_dialog" not in methods
    assert {"_add_inline_row", "_browse_path", "_set_data_item", "_cell_value", "_path_changed"} <= methods
    code = DIALOGS.read_text(encoding="utf-8")
    part = code.split("class ExcludedPathsEditor(SimpleTableEditor):", 1)[1].split("class InlineChoiceTableEditor", 1)[0]
    assert 'TYPE_COLUMN_WIDTH = 122' in part
    assert 'QHeaderView.ResizeMode.Fixed' in part
    assert 'QHeaderView.ResizeMode.Stretch' in part
    assert 'QFileDialog.getExistingDirectory' in part
    assert 'QFileDialog.getOpenFileName' in part
    assert 'self.add_row(["file", ""])' in part
    assert 'self._edit_values_dialog(' not in part


def test_direct_position_dialog_uses_shared_controls_not_native_getint():
    dialog_methods = _class_methods(DIALOGS, "TaskPositionDialog")
    assert {"__init__", "chosen_position"} <= dialog_methods
    code = DIALOGS.read_text(encoding="utf-8")
    part = code.split("class TaskPositionDialog(QDialog):", 1)[1].split("class NameDialog", 1)[0]
    assert 'configure_line_edit(QLineEdit(str(current), self))' in part
    assert 'standardize_text_buttons(self)' in part
    assert 'exec_fixed_dialog(self)' in part
    assert 'TaskPositionInput' in part and 'TaskPositionButtons' in part
    assert 'QIntValidator(1, maximum, self.position_edit)' in part
    assert 'QSpinBox(self)' not in part
    main = MAIN.read_text(encoding="utf-8")
    assert 'QInputDialog.getInt' not in main
    assert 'TaskPositionDialog(row + 1, len(steps), self).chosen_position()' in main


def test_exclusion_browser_is_a_neutral_action_not_a_path_cell_control():
    source = DIALOGS.read_text(encoding="utf-8")
    part = source.split("class ExcludedPathsEditor(SimpleTableEditor):", 1)[1].split("class InlineChoiceTableEditor", 1)[0]
    cell = part.split("def _set_action_cell", 1)[1].split("def _edit_row", 1)[0]
    path = part.split("def _set_data_item", 1)[1].split("def _type_changed", 1)[0]
    assert 'browse=lambda _checked=False, r=row: self._browse_row(r)' in cell
    assert 'remove=lambda _checked=False, r=row: self._remove_row(r)' in cell
    assert 'move_up=' not in cell and 'move_down=' not in cell
    assert 'QStyle.StandardPixmap.SP_DirOpenIcon' not in path
    assert 'browse = QToolButton(host)' not in path
    shared_action = source.split('def _table_action_cell(', 1)[1].split('def _readonly_table_item(', 1)[0]
    assert '_table_action_button("folder", browse)' in shared_action


def test_task_card_arrows_are_enabled_by_list_boundaries_not_by_dependencies():
    code = (ROOT / "app/ui/step_chain.py").read_text(encoding="utf-8")
    assert 'can_move_up=index > 1' in code
    assert 'can_move_down=index < len(steps)' in code
    assert 'can_swap_with_previous(steps, index - 1)' not in code
    assert 'can_swap_with_next(steps, index - 1)' not in code
