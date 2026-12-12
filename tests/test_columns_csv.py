from __future__ import annotations

import unittest

from app.columns import (
    clean_column_text,
    merge_column_order,
    merged_join_columns,
    normalize_column_names,
    unique_join_right_names,
)
from app.csv_schema import detect_csv_columns, prepare_csv_text


class ColumnsAndCsvTests(unittest.TestCase):
    def test_11_clean_bom_and_whitespace(self):
        self.assertEqual(clean_column_text("\ufeff  Kunde\n Name "), "Kunde Name")

    def test_12_normalize_blank_columns(self):
        self.assertEqual(normalize_column_names(["", "B"]), ["Spalte_1", "B"])

    def test_13_normalize_exact_case_is_distinct(self):
        self.assertEqual(normalize_column_names(["abc", "ABC"]), ["abc", "ABC"])

    def test_14_normalize_true_duplicates(self):
        self.assertEqual(normalize_column_names(["A", "A", "A"]), ["A", "A_2", "A_3"])

    def test_14b_normalize_extra_excel_columns_after_existing_headers(self):
        self.assertEqual(
            normalize_column_names(["", ""], existing=["Code", "Name"]),
            ["Spalte_3", "Spalte_4"],
        )
        self.assertEqual(
            normalize_column_names(["", "", "B"], existing=["A", "B", "Spalte_4"]),
            ["Spalte_4_2", "Spalte_5", "B_2"],
        )
        self.assertEqual(normalize_column_names(["X", "X"], existing=["X"]), ["X_2", "X_3"])

    def test_15_merge_column_order_preserves_saved_selection(self):
        self.assertEqual(merge_column_order(["A", "B", "C"], ["C", "A"]), ["C", "A", "B"])

    def test_16_join_names_are_unique(self):
        mapping = unique_join_right_names(["ID", "Name"], ["Name", "ID", "Value"], "_r")
        self.assertEqual(mapping, {"Name": "Name_r", "ID": "ID_r", "Value": "Value"})

    def test_17_merged_join_columns(self):
        self.assertEqual(merged_join_columns(["ID"], ["ID", "X"]), ["ID", "ID_right", "X"])

    def test_18_prepare_csv_sep_directive(self):
        text, delimiter = prepare_csv_text("\nsep=,\nA,B\n1,2", ";")
        self.assertEqual(delimiter, ",")
        self.assertTrue(text.startswith("A,B"))

    def test_19_detect_csv_columns_semicolon(self):
        columns, delimiter = detect_csv_columns("A;B;C\n1;2;3\n", configured_delimiter=";")
        self.assertEqual(columns, ["A", "B", "C"])
        self.assertEqual(delimiter, ";")

    def test_20_detect_csv_preserves_case_distinct_headers(self):
        columns, _ = detect_csv_columns("abc;ABC\n1;2\n", configured_delimiter=";")
        self.assertEqual(columns, ["abc", "ABC"])


if __name__ == "__main__":
    unittest.main()
