from __future__ import annotations

import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def _block(start: str, end: str) -> str:
    begin = DIALOGS.index(start)
    finish = DIALOGS.index(end, begin)
    return DIALOGS[begin:finish]


class InlineSingleValueStaticTests(unittest.TestCase):
    def test_custom_column_names_are_edited_inline(self):
        block = _block("class StringListEditor(QWidget):", "def normalize_extension_text")
        self.assertNotIn("QInputDialog.getText", block)
        self.assertNotIn("QDialog(", block)
        self.assertIn("def _begin_inline_edit", block)
        self.assertIn('editor.setObjectName("StringListInlineEditor")', block)
        self.assertIn("self.table.setCellWidget(row, 0, host)", block)
        self.assertIn("self._begin_inline_edit(row, is_new_row=True)", block)
        self.assertIn("self._begin_inline_edit(row)", block)

    def test_multi_source_data_sources_are_selected_inline(self):
        block = _block("class MultiSourceInputsEditor(QWidget):", "class ExportInputsEditor(QWidget):")
        self.assertNotIn("Datenquelle hinzufügen", block)
        self.assertNotIn("Datenquelle bearbeiten", block)
        self.assertNotIn("QDialog(", block)
        self.assertIn("def _install_reference_combo", block)
        self.assertIn("def _add_inline_row", block)
        self.assertIn("self.table.setCellWidget(row, 0, self._control_host(combo))", block)
        self.assertIn("combo.showPopup()", block)

    def test_no_remaining_qinputdialog_in_dialogs_module(self):
        self.assertNotIn("QInputDialog", DIALOGS)


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    HAS_QT = True
except Exception:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PySide6 ist in diesem Testsystem nicht installiert")
class InlineSingleValueGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["reportflow-test"])

    def test_custom_column_add_roundtrip(self):
        from app.ui.dialogs import StringListEditor

        editor = StringListEditor("Spaltenname", [])
        try:
            editor._add()
            self.app.processEvents()
            host = editor.table.cellWidget(0, 0)
            self.assertIsNotNone(host)
            inline = host.findChild(QLineEdit, "StringListInlineEditor")
            self.assertIsNotNone(inline)
            inline.setText("Kundennummer")
            QTest.keyClick(inline, Qt.Key.Key_Return)
            self.app.processEvents()
            self.assertEqual(editor.values(), ["Kundennummer"])
        finally:
            editor.close()

    def test_multi_source_add_roundtrip(self):
        from app.ui.dialogs import MultiSourceInputsEditor

        editor = MultiSourceInputsEditor(
            [
                {"label": "Tabelle A", "value": "a"},
                {"label": "Tabelle B", "value": "b"},
            ],
            {},
        )
        try:
            editor._add_inline_row()
            self.app.processEvents()
            combo = editor._reference_combo_at(0)
            self.assertIsInstance(combo, QComboBox)
            combo.setCurrentIndex(combo.findData("b"))
            self.app.processEvents()
            self.assertEqual(editor.value(), {"source_1": "b"})
        finally:
            editor.close()


if __name__ == "__main__":
    unittest.main()
