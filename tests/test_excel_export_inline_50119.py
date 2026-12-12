from __future__ import annotations

import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def export_editor_block() -> str:
    start = DIALOGS.index("class ExportInputsEditor(QWidget):")
    end = DIALOGS.index("\ndef set_combo(", start)
    return DIALOGS[start:end]


class ExcelExportInlineSourceTests(unittest.TestCase):
    def test_export_sheet_add_and_edit_no_longer_use_modal_dialog(self):
        block = export_editor_block()
        self.assertIn("def _add_inline_row", block)
        self.assertIn("def _install_reference_combo", block)
        self.assertIn("def _install_sheet_editor", block)
        self.assertNotIn("Tabellenblatt hinzufügen", block)
        self.assertNotIn("Tabellenblatt bearbeiten", block)
        self.assertNotIn("def _edit_values_dialog", block)
        self.assertNotIn("QDialog(", block)

    def test_source_and_sheet_name_are_cell_widgets(self):
        block = export_editor_block()
        self.assertIn("self.table.setCellWidget(row, 0, self._control_host(combo))", block)
        self.assertIn("self.table.setCellWidget(row, 1, self._control_host(editor))", block)
        self.assertIn("_table_action_cell(", block)
        self.assertIn("move_up=", block)
        self.assertIn("move_down=", block)
        self.assertIn("remove=", block)


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    HAS_QT = True
except Exception:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PySide6 ist in diesem Testsystem nicht installiert")
class ExcelExportInlineGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["reportflow-test"])

    def test_add_row_is_inline_and_value_roundtrip_works(self):
        from app.ui.dialogs import ExportInputsEditor

        editor = ExportInputsEditor(
            [
                {"label": "Tabelle A", "value": "a", "schema": ["A"]},
                {"label": "Tabelle B", "value": "b", "schema": ["B"]},
            ],
            {},
            {},
        )
        try:
            editor._add_inline_row()
            self.assertEqual(editor._data_row_count(), 1)
            combo = editor._reference_combo_at(0)
            name = editor._sheet_editor_at(0)
            self.assertIsInstance(combo, QComboBox)
            self.assertIsInstance(name, QLineEdit)
            combo.setCurrentIndex(combo.findData("b"))
            name.setText("Details")
            name.editingFinished.emit()
            inputs, sheets = editor.value()
            self.assertEqual(inputs, {"source": "b"})
            self.assertEqual(sheets, [{"input": "source", "sheet_name": "Details"}])
        finally:
            editor.close()

    def test_move_keeps_stable_input_identity(self):
        from app.ui.dialogs import ExportInputsEditor

        editor = ExportInputsEditor(
            [
                {"label": "A", "value": "a", "schema": ["A"]},
                {"label": "B", "value": "b", "schema": ["B"]},
            ],
            {"source": "a", "sheet_2": "b"},
            {"sheets": [
                {"input": "source", "sheet_name": "A"},
                {"input": "sheet_2", "sheet_name": "B"},
            ]},
        )
        try:
            editor._move_row(0, 1)
            inputs, sheets = editor.value()
            self.assertEqual(inputs["source"], "a")
            self.assertEqual(inputs["sheet_2"], "b")
            self.assertEqual([item["input"] for item in sheets], ["sheet_2", "source"])
        finally:
            editor.close()


if __name__ == "__main__":
    unittest.main()
