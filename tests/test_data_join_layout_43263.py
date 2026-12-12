from pathlib import Path
import unittest


class DataJoinLayout43263Tests(unittest.TestCase):
    def test_join_controls_use_compact_horizontal_layout(self):
        source = Path('app/ui/dialogs.py').read_text(encoding='utf-8')
        start = source.index('    def _build_data_join(self) -> None:')
        end = source.index('    def _build_multi_source_consolidate(self) -> None:', start)
        block = source[start:end]

        self.assertIn('join_type = InlineRadioChoice(', block)
        self.assertIn('multiple = InlineRadioChoice(', block)
        self.assertIn('relation.addRow("Verknüpfungsart:", join_type)', block)
        self.assertIn('columns_form.addRow("Mehrere Treffer:", multiple)', block)

        self.assertIn('conflict_action.insert_inline_widget_after(conflict_action.findData("suffix"), right_suffix)', block)
        self.assertIn('columns_form.addRow("Namenskonflikt:", conflict_action)', block)
        self.assertNotIn('suffix_label = QLabel("Suffix:")', block)
        self.assertNotIn('columns_form.addRow(suffix_row)', block)

        self.assertIn('self._form_group("Nicht zugeordnete Zeilen")', block)
        self.assertNotIn('Mindestübereinstimmung', block)
        self.assertNotIn('minimum_match_percent', block)

    def test_join_runtime_values_are_unchanged(self):
        source = Path('app/ui/dialogs.py').read_text(encoding='utf-8')
        start = source.index('    def _build_data_join(self) -> None:')
        end = source.index('    def _build_multi_source_consolidate(self) -> None:', start)
        block = source[start:end]
        for value in ('"left"', '"inner"', '"right"', '"outer"', '"expand"', '"first"', '"last"', '"error"'):
            self.assertIn(value, block)


if __name__ == '__main__':
    unittest.main()
