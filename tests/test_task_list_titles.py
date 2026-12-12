from __future__ import annotations

import unittest

from app.texts_de import TYPE_LABELS, task_list_display_name


class TaskListTitleTests(unittest.TestCase):
    def test_default_name_is_not_repeated(self):
        label = TYPE_LABELS["csv_merge"]
        self.assertEqual(task_list_display_name("csv_merge", label), label)

    def test_numbered_automatic_name_is_not_repeated(self):
        label = TYPE_LABELS["csv_merge"]
        self.assertEqual(task_list_display_name("csv_merge", f"{label} 1"), f"{label} 1")
        self.assertEqual(task_list_display_name("csv_merge", f"{label} 12"), f"{label} 12")

    def test_custom_name_is_prefixed_with_type(self):
        label = TYPE_LABELS["csv_merge"]
        self.assertEqual(task_list_display_name("csv_merge", "Kundendaten"), f"{label} - Kundendaten")

    def test_modified_standard_like_name_is_treated_as_custom(self):
        label = TYPE_LABELS["csv_merge"]
        self.assertEqual(task_list_display_name("csv_merge", f"{label} neu"), f"{label} - {label} neu")

    def test_old_csv_automatic_names_get_the_new_display_label(self):
        label = TYPE_LABELS["csv_row_export"]
        self.assertEqual(task_list_display_name("csv_row_export", "Export von Zeilen nach CSV"), label)
        self.assertEqual(task_list_display_name("csv_row_export", "Export von Zeilen nach CSV 2"), label + " 2")
        self.assertEqual(task_list_display_name("csv_row_export", "Kunden"), label + " - Kunden")

    def test_empty_name_falls_back_to_type(self):
        label = TYPE_LABELS["filter_rows"]
        self.assertEqual(task_list_display_name("filter_rows", ""), label)


if __name__ == "__main__":
    unittest.main()
