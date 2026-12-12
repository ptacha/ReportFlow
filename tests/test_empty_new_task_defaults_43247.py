from __future__ import annotations

import unittest
from pathlib import Path

from app.task_catalog import STEP_TEMPLATES


class EmptyNewTaskDefaults43247Tests(unittest.TestCase):
    def test_fake_transformation_examples_are_removed(self):
        self.assertEqual(STEP_TEMPLATES["convert_data_type"]["rules"], [])
        self.assertEqual(STEP_TEMPLATES["filter_rows"]["conditions"], [])
        self.assertEqual(STEP_TEMPLATES["sort_rows"]["columns"], [])
        self.assertEqual(STEP_TEMPLATES["data_join"]["keys"], [])
        self.assertEqual(STEP_TEMPLATES["multi_source_consolidate"]["keys"], [])

    def test_new_multi_input_tasks_are_not_auto_populated_in_ui(self):
        source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
        self.assertNotIn("defaults = self.available_outputs[-2:]", source)
        self.assertNotIn("self._add_reference_group(self.available_outputs[-1][1]", source)
        self.assertNotIn("while self._data_row_count() < 2", source)
        auto_block = source[source.index("def _update_for_type"):source.index("def _build_inputs")]
        self.assertNotIn("self.export_inputs_editor.set_default_reference(last_value)", auto_block)
        self.assertNotIn("self.multi_source_inputs_editor.set_default_reference(last_value)", auto_block)
        self.assertNotIn("self._set_combo_data(self.left_combo, last_value)", auto_block)
        self.assertNotIn("self._set_combo_data(self.right_combo", auto_block)

    def test_consolidation_key_editor_has_no_forced_blank_key_row(self):
        source = Path("app/ui/dialogs.py").read_text(encoding="utf-8")
        editor = source[source.index("class MultiSourceKeyEditor"):source.index("class MultiFileEditor")]
        self.assertNotIn("rows = [{}]", editor)
        init_block = editor[:editor.index("    def _add_inline_row(self) -> None:")]
        self.assertNotIn("self.add_row({}, emit=False)", init_block)


if __name__ == "__main__":
    unittest.main()
