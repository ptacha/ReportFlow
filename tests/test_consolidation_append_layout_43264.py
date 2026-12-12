from pathlib import Path
import unittest


class ConsolidationAppendLayout43264Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path('app/ui/dialogs.py').read_text(encoding='utf-8')

    def test_consolidation_key_table_keeps_full_width_when_sources_are_empty(self):
        start = self.source.index('class MultiSourceKeyEditor')
        end = self.source.index('class MultiFileEditor', start)
        block = self.source[start:end]
        self.assertIn('data_columns = max(1, source_count)', block)
        self.assertIn('source_headers = [source["label"] for source in self._sources] if self._sources else ["Schlüssel"]', block)
        self.assertIn('return max(1, len(self._sources))', block)
        self.assertIn('configure_task_table_row_numbers(self.table)', block)
        self.assertNotIn('setMinimumWidth(36)', block)
        self.assertNotIn('setVerticalHeaderLabels', block)
        # Новая пустая задача не получает фиктивную строку при построении;
        # пустая строка создаётся только по явному нажатию пользователем на +.
        init_block = block[:block.index('    def _add_inline_row(self) -> None:')]
        self.assertNotIn('self.add_row({}, emit=False)', init_block)
        self.assertNotIn('rows = [{}]', block)
        self.assertIn('self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)', block)
        self.assertIn('MIN_SOURCE_COLUMN_WIDTH = 190', block)

    def test_consolidation_conflicts_and_separator_are_inline(self):
        start = self.source.index('    def _build_multi_source_consolidate(self) -> None:')
        end = self.source.index('    def _build_append_tables(self) -> None:', start)
        block = self.source[start:end]
        self.assertIn('conflict = InlineRadioChoice(', block)
        self.assertIn('values_form.addRow(conflict)', block)
        self.assertNotIn('values_form.addRow("Wertekonflikte:", conflict)', block)
        self.assertIn('separator_mode.append_inline_widget(custom_separator)', block)
        self.assertIn('separator_form.addRow(separator_mode)', block)
        self.assertIn('separator_section.setEnabled(is_merging)', block)
        self.assertNotIn('values_form.addRow("Eigenes Trennzeichen:", custom_separator)', block)

    def test_append_tables_uses_one_compact_section(self):
        start = self.source.index('    def _build_append_tables(self) -> None:')
        end = self.source.index('    def _build_csv_row_export(self) -> None:', start)
        block = self.source[start:end]
        self.assertEqual(block.count('self._form_group('), 1)
        self.assertIn('self._form_group("Zusammenführung")', block)
        self.assertNotIn('self._form_group("Zusätzliche Angaben")', block)
        self.assertIn('form.addRow(self._check("add_source_table_column"', block)
        self.assertIn('form.addRow("Leere Tabellen:", empty_mode)', block)


if __name__ == '__main__':
    unittest.main()
