from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from app.disk_table import RunTableStore


class DiskTableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = RunTableStore(Path(self.temp.name) / "pipeline.sqlite", chunk_size=100)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_21_roundtrip_basic_frame(self):
        frame = pd.DataFrame({"A": [1, 2], "B": ["x", "y"]})
        ref = self.store.from_frame(frame, "basic")
        self.assertEqual(list(ref.columns), ["A", "B"])
        self.assertEqual(ref.head(2)["B"].tolist(), ["x", "y"])

    def test_22_case_only_column_names_roundtrip(self):
        frame = pd.DataFrame([[1, 2]], columns=["abc", "ABC"])
        ref = self.store.from_frame(frame, "case")
        self.assertEqual(list(ref.columns), ["abc", "ABC"])
        self.assertEqual(ref.head(1).iloc[0].tolist(), [1, 2])

    def test_23_date_roundtrip(self):
        frame = pd.DataFrame({"D": [date(2026, 8, 12), date(2026, 8, 13)]})
        name = self.store.new_name("dates")
        self.store.append_frame(name, frame, create=True, logical_types={"D": "date"})
        result = self.store.ref(name).head(2)
        self.assertEqual(result["D"].tolist(), [date(2026, 8, 12), date(2026, 8, 13)])

    def test_24_datetime_roundtrip(self):
        frame = pd.DataFrame({"D": [datetime(2026, 8, 12, 10, 30)]})
        name = self.store.new_name("datetime")
        self.store.append_frame(name, frame, create=True, logical_types={"D": "datetime"})
        result = self.store.ref(name).head(1)
        self.assertEqual(pd.Timestamp(result["D"].iloc[0]), pd.Timestamp("2026-08-12 10:30:00"))

    def test_25_boolean_roundtrip(self):
        frame = pd.DataFrame({"B": pd.Series([True, False, pd.NA], dtype="boolean")})
        ref = self.store.from_frame(frame, "bool")
        result = ref.head(3)["B"]
        self.assertEqual(result.iloc[0], True)
        self.assertEqual(result.iloc[1], False)
        self.assertTrue(pd.isna(result.iloc[2]))

    def test_26_append_new_column(self):
        name = self.store.new_name("append")
        self.store.append_frame(name, pd.DataFrame({"A": [1]}), create=True)
        self.store.append_frame(name, pd.DataFrame({"A": [2], "B": ["new"]}), create=False)
        ref = self.store.ref(name)
        self.assertEqual(list(ref.columns), ["A", "B"])
        self.assertEqual(ref.row_count, 2)

    def test_27_iter_chunks_respects_logical_names(self):
        frame = pd.DataFrame([[1, 2], [3, 4]], columns=["abc", "ABC"])
        ref = self.store.from_frame(frame, "chunks")
        chunks = list(self.store.iter_chunks(ref, chunk_size=1))
        self.assertEqual(list(chunks[0].columns), ["abc", "ABC"])
        self.assertEqual(len(chunks), 2)

    def test_28_close_releases_connections(self):
        connection_context = self.store.connect()
        connection = connection_context.__enter__()
        self.assertTrue(self.store._open_connections)
        self.store.close()
        self.assertFalse(self.store._open_connections)
        connection_context.__exit__(None, None, None)

    def test_131_chunk_types_do_not_narrow(self):
        table = self.store.new_name("types")
        self.store.append_frame(table, pd.DataFrame({"A": pd.Series([1.5], dtype="Float64")}), create=True)
        self.store.append_frame(table, pd.DataFrame({"A": pd.Series([2], dtype="Int64")}))
        self.assertEqual(self.store.ref(table).logical_types.get("A"), "float")

    def test_132_chunk_type_conflict_promotes_to_text(self):
        table = self.store.new_name("types")
        self.store.append_frame(table, pd.DataFrame({"A": pd.Series([1], dtype="Int64")}), create=True)
        self.store.append_frame(table, pd.DataFrame({"A": pd.Series(["X"], dtype="string")}))
        self.assertEqual(self.store.ref(table).logical_types.get("A"), "text")


if __name__ == "__main__":
    unittest.main()
