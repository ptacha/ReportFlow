from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


class UiCleanup43267Tests(unittest.TestCase):
    def test_source_hints_and_pdf_analysis_note_are_removed(self):
        self.assertNotIn("CSV-Dateien können aus einer vorherigen Dateiliste", DIALOGS)
        self.assertNotIn("XML-Dateien können aus einer vorherigen Dateiliste", DIALOGS)
        self.assertNotIn("PDF-Dateien können aus einer vorherigen Dateiliste", DIALOGS)
        start = DIALOGS.index("    def _build_pdf_page_count(self) -> None:")
        end = DIALOGS.index("    def _build_pdf_barcode_scan(self) -> None:", start)
        block = DIALOGS[start:end]
        self.assertNotIn('_append_flow_block("Analyse"', block)

    def test_csv_merge_uses_the_standard_csv_delimiter_choices(self):
        start = DIALOGS.index("    def _csv_common(")
        end = DIALOGS.index("    def _file_loader_source", start)
        block = DIALOGS[start:end]
        assert 'self._csv_delimiter_selector(format_form)' in block
        assert '"delimiter_custom"' not in block
        assert 'delimiter.append_inline_widget(custom_delimiter)' not in block

    def test_filter_table_has_no_redundant_bedingungen_label(self):
        start = DIALOGS.index("    def _build_filter_rows(self) -> None:")
        end = DIALOGS.index("    def _build_sort_rows(self) -> None:", start)
        block = DIALOGS[start:end]
        self.assertIn("form.addRow(table)", block)
        self.assertNotIn('form.addRow("Bedingungen:"', block)

    def test_consolidation_keys_and_transform_are_compact(self):
        start = DIALOGS.index("    def _build_multi_source_consolidate(self) -> None:")
        end = DIALOGS.index("    def _build_append_tables(self) -> None:", start)
        block = DIALOGS[start:end]
        self.assertIn('self._form_group("Schlüsselvergleich")', block)
        self.assertIn("ConsolidationKeyTransformEditor(self.original", block)
        self.assertIn("keys_form.addRow(keys)", block)
        self.assertNotIn('keys_form.addRow("Schlüssel:"', block)
        self.assertIn('values_form.addRow(conflict)', block)
        self.assertIn('separator_section.setEnabled(is_merging)', block)
        self.assertNotIn('self._form_group("Doppelte Schlüssel")', block)
        self.assertNotIn('values_form.addRow("Wertekonflikte:", conflict)', block)
        self.assertIn("separator_mode.append_inline_widget(custom_separator)", block)

    def test_multi_source_input_stack_does_not_absorb_vertical_space(self):
        start = DIALOGS.index("    def _sync_input_stack_height(self) -> None:")
        end = DIALOGS.index("    def _connect_settings_page_signals", start)
        block = DIALOGS[start:end]
        self.assertIn("elif index == 3:", block)
        self.assertIn("QSizePolicy.Policy.Maximum", block)

    def test_selection_buttons_have_horizontal_padding_and_compact_gap(self):
        start = DIALOGS.index("class CheckableColumnEditor")
        end = DIALOGS.index("class MultiSourceKeyEditor", start)
        block = DIALOGS[start:end]
        self.assertIn("layout.setSpacing(2)", block)
        self.assertIn("padding-left: 16px; padding-right: 16px", block)


if __name__ == "__main__":
    unittest.main()
