from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


class ExcelExportLayout43265Tests(unittest.TestCase):
    def test_output_file_is_plain_line_edit_without_picker_button(self):
        start = DIALOGS.index("    def _build_excel_export(self) -> None:")
        end = DIALOGS.index("    def _sync_excel_rename_options", start)
        block = DIALOGS[start:end]
        self.assertIn("output_file = QLineEdit()", block)
        self.assertIn("destination.addRow(output_file)", block)
        self.assertNotIn('PathPicker("save"', block)
        self.assertNotIn('destination.addRow("Excel-Datei:"', block)

    def test_table_selector_has_no_redundant_table_label(self):
        start = DIALOGS.index("    def _build_excel_export(self) -> None:")
        end = DIALOGS.index("    def _sync_excel_rename_options", start)
        block = DIALOGS[start:end]
        self.assertIn("columns_form.addRow(source_selector)", block)
        self.assertNotIn('columns_form.addRow("Tabelle:"', block)


if __name__ == "__main__":
    unittest.main()
