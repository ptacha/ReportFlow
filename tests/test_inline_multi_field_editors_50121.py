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


class InlineMultiFieldStaticTests(unittest.TestCase):
    def test_sort_and_type_conversion_use_inline_choice_editor(self):
        type_block = _block("def _build_convert_data_type", "def _build_filter_rows")
        sort_block = _block("def _build_sort_rows", "def _build_deduplicate")
        self.assertIn('InlineChoiceTableEditor(["Spalte", "Zieltyp"]', type_block)
        self.assertIn('InlineChoiceTableEditor(["Spalte", "Richtung"]', sort_block)
        self.assertNotIn('SimpleTableEditor(["Spalte", "Zieltyp"]', type_block)
        self.assertNotIn('SimpleTableEditor(["Spalte", "Richtung"]', sort_block)

    def test_inline_choice_editor_add_and_edit_do_not_open_dialog(self):
        block = _block("class InlineChoiceTableEditor(SimpleTableEditor):", "class InlineEntryTableEditor(InlineChoiceTableEditor):")
        self.assertIn("def _add_inline_row", block)
        self.assertIn("def _edit_row", block)
        self.assertIn("combo.showPopup()", block)
        self.assertNotIn("_edit_values_dialog", block)
        self.assertNotIn("QDialog(", block)

    def test_excel_rename_uses_readonly_source_and_inline_target(self):
        build_block = _block("def _build_excel_export", "def _sync_excel_rename_options")
        editor_block = _block("class ExcelRenameTableEditor(SimpleTableEditor):", "class JoinKeyTableEditor(InlineChoiceTableEditor):")
        self.assertIn("rename = ExcelRenameTableEditor()", build_block)
        self.assertIn('editor.setObjectName("ExcelRenameInlineEditor")', editor_block)
        self.assertIn('combo.setObjectName("ExcelRenameSourcePicker")', editor_block)
        self.assertIn("_readonly_table_item(raw, raw)", editor_block)
        self.assertNotIn("_edit_values_dialog", editor_block)
        self.assertNotIn("QDialog(", editor_block)


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit
    HAS_QT = True
except Exception:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PySide6 ist in diesem Testsystem nicht installiert")
class InlineMultiFieldGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["reportflow-test"])

    def test_inline_choice_row_roundtrip(self):
        from app.ui.dialogs import InlineChoiceTableEditor

        editor = InlineChoiceTableEditor(
            ["Spalte", "Richtung"],
            {0: [("", "")], 1: [("Aufsteigend", "asc"), ("Absteigend", "desc")]},
        )
        try:
            editor.set_combo_options(0, ["Kunde", "Betrag"])
            editor._add_inline_row()
            self.app.processEvents()
            source = editor._combo_at(0, 0)
            direction = editor._combo_at(0, 1)
            self.assertIsInstance(source, QComboBox)
            self.assertIsInstance(direction, QComboBox)
            source.setCurrentIndex(source.findData("Betrag"))
            direction.setCurrentIndex(direction.findData("desc"))
            self.app.processEvents()
            self.assertEqual(editor.rows(), [["Betrag", "desc"]])
        finally:
            editor.close()

    def test_excel_rename_source_freezes_and_target_stays_inline(self):
        from app.ui.dialogs import ExcelRenameTableEditor

        editor = ExcelRenameTableEditor()
        try:
            editor.set_combo_options(0, ["Kunde", "Betrag"])
            editor._add_inline_row()
            self.app.processEvents()
            source_host = editor.table.cellWidget(0, 0)
            picker = source_host.findChild(QComboBox, "ExcelRenameSourcePicker")
            self.assertIsNotNone(picker)
            picker.setCurrentIndex(picker.findData("Kunde"))
            self.app.processEvents()
            self.assertIsNone(editor.table.cellWidget(0, 0))
            target_host = editor.table.cellWidget(0, 1)
            target = target_host.findChild(QLineEdit, "ExcelRenameInlineEditor")
            self.assertIsNotNone(target)
            target.setText("Kundenname")
            QTest.keyClick(target, Qt.Key.Key_Return)
            self.app.processEvents()
            self.assertEqual(editor.rows(), [["Kunde", "Kundenname"]])
        finally:
            editor.close()


if __name__ == "__main__":
    unittest.main()
