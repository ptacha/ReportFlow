from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from app.core.atomic_json import atomic_write_json, load_json_with_backup
from app.core.column_resolution import resolve_physical_column
from app.core.date_parsing import parse_datetime_flexible
from app.core.extended_selftest import run_extended_selftest
from app.core.scenario_validation import _validate_scenario_container
from app.core.preview_limits import normalise_preview_row_limit
from app.tasks.excel_input_runtime import (
    _read_xls_row_values,
    _reconcile_excel_row_width,
    _require_excel_sheet_name,
)
from app.tasks.join_runtime import _require_sqlite_outer_join_support
from tools.verify_windows_bundle import verify_bundle


class Regression50116Tests(unittest.TestCase):
    def test_corrupt_settings_are_reported_before_specific_validation(self):
        errors = _validate_scenario_container({"steps": [{"settings": []}]})
        self.assertTrue(errors)
        self.assertTrue(any("settings" in message.lower() for message in errors))

    def test_german_date_is_day_first(self):
        parsed = parse_datetime_flexible("01.02.2026")
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2026, 2, 1))

    def test_date_already_in_iso_target_is_accepted(self):
        parsed = parse_datetime_flexible("2026-02-07")
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2026, 2, 7))

    def test_preview_limits_are_preserved_and_bounded(self):
        for value in (1, 5, 17, 100, 500):
            self.assertEqual(normalise_preview_row_limit(value), value)
        self.assertEqual(normalise_preview_row_limit(0), 1)
        self.assertEqual(normalise_preview_row_limit(10001), 10000)

    def test_missing_excel_sheet_does_not_fall_back(self):
        self.assertEqual(_require_excel_sheet_name(["First", "Second"], "Second"), "Second")
        with self.assertRaises(ValueError):
            _require_excel_sheet_name(["First", "Second"], "DoesNotExist")

    def test_xls_date_cells_are_converted(self):
        fake_xlrd = SimpleNamespace(
            XL_CELL_DATE=3,
            xldate_as_datetime=lambda value, datemode: datetime(2026, 2, 1),
        )
        cells = [SimpleNamespace(value=46000.0, ctype=3), SimpleNamespace(value="x", ctype=1)]
        sheet = SimpleNamespace(ncols=2, cell=lambda row, col: cells[col])
        workbook = SimpleNamespace(datemode=0)
        values = _read_xls_row_values(sheet, 0, workbook, fake_xlrd)
        self.assertEqual(values[0], datetime(2026, 2, 1))
        self.assertEqual(values[1], "x")

    def test_excel_extra_cells_raise_in_strict_mode(self):
        with self.assertRaises(ValueError):
            _reconcile_excel_row_width(["A"], [[1, 2]], strict=True)
        columns, rows = _reconcile_excel_row_width(["A"], [[1, 2]], strict=False)
        self.assertEqual(columns, ["A", "Spalte_2"])
        self.assertEqual(rows, [[1, 2]])

    def test_outer_join_old_sqlite_has_readable_error(self):
        with self.assertRaisesRegex(RuntimeError, r"3\.39\.0"):
            _require_sqlite_outer_join_support("FULL", (3, 38, 5), "3.38.5")
        _require_sqlite_outer_join_support("LEFT", (3, 1, 0), "3.1.0")

    def test_atomic_json_recovers_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            atomic_write_json(path, {"version": 1})
            atomic_write_json(path, {"version": 2})
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(load_json_with_backup(path, expected_type=dict), {"version": 2})

    def test_exact_column_mapping_preserves_case(self):
        mapping = {"abc": "physical_1", "ABC": "physical_2"}
        self.assertEqual(resolve_physical_column("abc", mapping), "physical_1")
        self.assertEqual(resolve_physical_column("ABC", mapping), "physical_2")

    def test_bundle_verifier_requires_internal_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            errors = verify_bundle(directory)
            self.assertTrue(any("EXE" in message for message in errors))
            self.assertTrue(any("_internal" in message for message in errors))

    def test_extended_selftest(self):
        self.assertTrue(run_extended_selftest()["ok"])


if __name__ == "__main__":
    unittest.main()
