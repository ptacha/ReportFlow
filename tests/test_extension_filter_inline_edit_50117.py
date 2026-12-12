from __future__ import annotations

import unittest
from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION


ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def _block(start: str, end: str) -> str:
    start_index = DIALOGS.index(start)
    end_index = DIALOGS.index(end, start_index)
    return DIALOGS[start_index:end_index]


class ExtensionFilterInlineStaticTests(unittest.TestCase):
    def test_release_identity_50117(self):
        self.assertEqual(APP_VERSION, "7.5.1.2")
        self.assertEqual(APP_RELEASE_DATE, "28.11.2026")

    def test_extension_filter_uses_inline_table_editing_without_input_dialog(self):
        editor = _block("class ExtensionFilterEditor(QWidget):", "class DiscoveredColumnViewer(QWidget):")
        self.assertNotIn('QInputDialog.getText(self, "Dateiendung hinzufügen"', editor)
        self.assertNotIn('QInputDialog.getText(self, "Dateiendung bearbeiten"', editor)
        self.assertIn('self._insert_data_row("", "include")', editor)
        self.assertIn("self._begin_inline_edit(row, is_new_row=True)", editor)
        self.assertIn("self._begin_inline_edit(row)", editor)
        self.assertIn("self.table.setCellWidget(row, 0, host)", editor)

    def test_inline_extension_editor_uses_shared_height_and_table_margin(self):
        line_edit = _block("class InlineExtensionLineEdit(QLineEdit):", "class ExtensionFilterEditor(QWidget):")
        self.assertIn("cancelRequested = Signal()", line_edit)
        self.assertIn("Qt.Key.Key_Escape", line_edit)

        editor = _block("class ExtensionFilterEditor(QWidget):", "class DiscoveredColumnViewer(QWidget):")
        self.assertIn("configure_line_edit(InlineExtensionLineEdit(self.table))", editor)
        self.assertIn('editor.setObjectName("ExtensionInlineEditor")', editor)
        self.assertIn("TABLE_CONTROL_VERTICAL_MARGIN", editor)
        self.assertIn("EXTENSION_INLINE_ROW_HEIGHT", editor)
        self.assertIn("self.table.verticalHeader().setDefaultSectionSize(EXTENSION_INLINE_ROW_HEIGHT)", editor)
        self.assertIn("self.table.verticalHeader().setMinimumSectionSize(EXTENSION_INLINE_ROW_HEIGHT)", editor)
        self.assertIn("editor.editingFinished.connect(self._commit_inline_edit)", editor)
        self.assertIn("EXTENSION_INLINE_ROW_HEIGHT = TABLE_CONTROL_ROW_HEIGHT + 2", DIALOGS)

    def test_extension_values_are_normalized_duplicate_checked_and_committed_before_save(self):
        editor = _block("class ExtensionFilterEditor(QWidget):", "class DiscoveredColumnViewer(QWidget):")
        self.assertIn("extension = normalize_extension_text(editor.text())", editor)
        self.assertIn("normalize_extension_text(other_item.text()).casefold() == extension.casefold()", editor)
        self.assertIn('QMessageBox.information(self, "Dateiendung", f"{extension} ist bereits vorhanden")', editor)
        self.assertIn("def values(self) -> tuple[list[str], list[str]]:\n        self._commit_inline_edit()", editor)

    def test_generic_string_list_editing_is_not_treated_as_a_file_extension(self):
        editor = _block("class StringListEditor(QWidget):", "def normalize_extension_text")
        self.assertNotIn("normalize_extension_text(value)", editor)
        self.assertNotIn("self._rows_data()", editor)
        self.assertIn("updated = editor.text().strip()", editor)
        self.assertNotIn("QInputDialog.getText", editor)


if __name__ == "__main__":
    unittest.main()
