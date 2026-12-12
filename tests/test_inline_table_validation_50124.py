from __future__ import annotations

import os
from pathlib import Path
import unittest

from app.branding import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def block(start: str, end: str) -> str:
    i = DIALOGS.index(start)
    j = DIALOGS.index(end, i)
    return DIALOGS[i:j]


def test_release_50124_marker():
    assert APP_VERSION == "7.5.1.1"


def test_calculation_dialog_is_neutral_aligned_and_operator_is_radio_choice():
    part = block("class CalculationRowsEditor(QWidget):", "class CalculatedColumnsEditor(SimpleTableEditor):")
    assert "name_layout.setContentsMargins(" in part
    assert "TABLE_CONTROL_VERTICAL_MARGIN" in part
    assert "value_frame.setFixedHeight(FORM_CONTROL_HEIGHT)" in part
    assert "value_combo.setFixedHeight(FORM_CONTROL_HEIGHT - 2)" in part
    assert 'form.addRow("Wert:", value_frame)' in part
    assert "operator_choice = WrappedRadioChoice(" in part
    assert "operator_combo = DeferredPopupComboBox" not in part
    assert "last_step_ready" in part
    assert "self._name_is_valid() and last_step_ready" in part
    assert 'self.name_edit.setStyleSheet("")' in part
    assert "item.setBackground(QBrush())" in part


def test_replacement_and_filter_are_inline_and_require_source_column():
    replacement = block("def _build_replace_column_values", "def _build_convert_data_type")
    filtering = block("def _build_filter_rows", "def _build_sort_rows")
    assert "ReplacementRulesEditor(" in replacement
    assert "required_combo_columns={0, 1}" in replacement
    assert "FilterConditionsEditor(" in filtering
    assert "class FilterConditionsEditor(InlineEntryTableEditor):" in DIALOGS
    assert "required_combo_columns={0, 1}" in filtering
    assert 'table.set_combo_options(table_column, columns)' in DIALOGS


def test_join_keys_are_fully_inline_without_row_dialog():
    part = block("class JoinKeyTableEditor(InlineChoiceTableEditor):", "class CalculationRowsEditor(QWidget):")
    assert "required_combo_columns={self.LEFT_COLUMN, self.RIGHT_COLUMN}" in part
    assert "TRANSFORM_ITEMS" in part
    assert "QDialog(" not in part
    assert "_edit_values_dialog" not in part


def test_consolidation_keys_are_inline_scrollable_and_have_minimum_source_width():
    part = block("class MultiSourceKeyEditor(QWidget):", "class MultiFileEditor(QWidget):")
    assert "MIN_SOURCE_COLUMN_WIDTH = 190" in part
    assert "ScrollBarAsNeeded" in part
    assert "ScrollPerPixel" in part
    assert "DeferredPopupComboBox(320, self.table)" in part
    assert "def _mapping_dialog" not in part
    assert "def has_incomplete_rows" in part
    assert "len(self._sources) >= 2 and not self.has_incomplete_rows()" in part


def test_required_dropdown_rows_gate_the_next_plus_button_globally():
    inline = block("class InlineChoiceTableEditor(SimpleTableEditor):", "class InlineEntryTableEditor(InlineChoiceTableEditor):")
    assert "required_combo_columns" in inline
    assert "def has_incomplete_required_rows" in inline
    assert "def _can_add_row" in inline
    assert "_set_full_width_add_enabled(self.table, self._can_add_row())" in inline

    multi_inputs = block("class MultiSourceInputsEditor(QWidget):", "class ExportInputsEditor(QWidget):")
    export_inputs = block("class ExportInputsEditor(QWidget):", "def set_combo(")
    assert "def has_incomplete_rows" in multi_inputs
    assert "def has_incomplete_rows" in export_inputs
    assert "not self.has_incomplete_rows()" in multi_inputs
    assert "not self.has_incomplete_rows()" in export_inputs


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication, QComboBox
    HAS_QT = True
except Exception:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PySide6 ist in diesem Testsystem nicht installiert")
class InlineValidationGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["reportflow-test"])

    def test_inline_required_combo_disables_next_plus_until_value_is_selected(self):
        from app.ui.dialogs import InlineEntryTableEditor, _full_width_add_button

        editor = InlineEntryTableEditor(
            ["Quellspalte", "Alter Wert"],
            {0: [("", "")]},
            required_combo_columns={0},
        )
        try:
            add = _full_width_add_button(editor.table)
            self.assertIsNotNone(add)
            self.assertFalse(add.isEnabled())
            editor.set_combo_options(0, ["A", "B"])
            self.assertTrue(add.isEnabled())
            editor._add_inline_row()
            self.assertFalse(add.isEnabled())
            combo = editor._combo_at(0, 0)
            self.assertIsInstance(combo, QComboBox)
            combo.setCurrentIndex(combo.findData("A"))
            self.app.processEvents()
            self.assertTrue(add.isEnabled())
        finally:
            editor.close()

    def test_calculation_plus_requires_result_column_name(self):
        from app.ui.dialogs import CalculationRowsEditor, _full_width_add_button

        editor = CalculationRowsEditor(["A"])
        try:
            add = _full_width_add_button(editor.table)
            self.assertIsNotNone(add)
            self.assertFalse(add.isEnabled())
            editor.set_name("Summe")
            self.app.processEvents()
            self.assertTrue(add.isEnabled())
        finally:
            editor.close()


if __name__ == "__main__":
    unittest.main()
