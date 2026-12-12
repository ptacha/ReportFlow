from __future__ import annotations

import unittest
from datetime import date, datetime

import pandas as pd

from app.core.types import (
    infer_series_logical_type,
    normalize_logical_type,
    restore_series_type,
    sqlite_type_for,
    value_compatible_with_type,
)


class TypeSystemTests(unittest.TestCase):
    def test_01_normalize_aliases(self):
        self.assertEqual(normalize_logical_type("STRING"), "text")
        self.assertEqual(normalize_logical_type("int"), "integer")
        self.assertEqual(normalize_logical_type("timestamp"), "datetime")

    def test_02_unknown_type_is_empty(self):
        self.assertEqual(normalize_logical_type("money"), "")

    def test_03_sqlite_types(self):
        self.assertEqual(sqlite_type_for("text"), "TEXT")
        self.assertEqual(sqlite_type_for("integer"), "INTEGER")
        self.assertEqual(sqlite_type_for("datetime"), "TIMESTAMP")

    def test_04_infer_core_pandas_types(self):
        self.assertEqual(infer_series_logical_type(pd.Series([1, 2], dtype="Int64")), "integer")
        self.assertEqual(infer_series_logical_type(pd.Series([1.5, 2.5], dtype="Float64")), "float")
        self.assertEqual(infer_series_logical_type(pd.Series([True, False], dtype="boolean")), "boolean")

    def test_05_infer_date_object(self):
        series = pd.Series([date(2026, 1, 1), date(2026, 1, 2)], dtype=object)
        self.assertEqual(infer_series_logical_type(series), "date")

    def test_06_infer_datetime_object(self):
        series = pd.Series([datetime(2026, 1, 1, 10), datetime(2026, 1, 2, 11)], dtype=object)
        self.assertEqual(infer_series_logical_type(series), "datetime")

    def test_07_restore_date(self):
        result = restore_series_type(pd.Series(["2026-01-03", None]), "date")
        self.assertEqual(result.iloc[0], date(2026, 1, 3))
        self.assertIsNone(result.iloc[1])

    def test_08_restore_boolean(self):
        result = restore_series_type(pd.Series([1, 0, None]), "boolean")
        self.assertEqual(result.astype("object").tolist()[:2], [True, False])
        self.assertTrue(pd.isna(result.iloc[2]))

    def test_09_value_compatibility(self):
        self.assertTrue(value_compatible_with_type("42", "integer"))
        self.assertTrue(value_compatible_with_type("1,25", "float"))
        self.assertTrue(value_compatible_with_type("31.12.2026", "date"))
        self.assertFalse(value_compatible_with_type("abc", "integer"))

    def test_10_text_accepts_codes_with_leading_zero(self):
        self.assertTrue(value_compatible_with_type("001", "text"))
        restored = restore_series_type(pd.Series(["001", "002"]), "text")
        self.assertEqual(restored.tolist(), ["001", "002"])


if __name__ == "__main__":
    unittest.main()
