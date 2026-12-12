from __future__ import annotations

import copy
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

from app.branding import APP_RELEASE_DATE, APP_VERSION
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import (
    DATEIENDUNG,
    DATEINAME,
    DATEINAME_IM_ARCHIV,
    DATEINAME_OHNE_ENDUNG,
    FILE_LIST_SCHEMA,
    ZIP_CONTENT_SCHEMA,
)


class Release50115Tests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(
            root,
            root / "data",
            root / "data" / "scenarios",
            root / "data" / "logs",
            True,
        )
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "release_50115", "name": "Release 7.2.0.2 Core", "steps": [], "options": {}}
        runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="release_50115")
        return temp, root, runner

    def test_release_identity(self):
        self.assertEqual(APP_VERSION, "7.5.1.1")
        self.assertEqual(APP_RELEASE_DATE, "28.11.2026")

    def test_file_list_returns_name_variants_and_extension_with_dot(self):
        temp, root, runner = self._runner()
        try:
            (root / "Report.CSV").write_text("A\n1\n", encoding="utf-8")
            ref = runner._file_list({
                "output": "files",
                "settings": {
                    "source_directory": str(root),
                    "recursive": False,
                    "include_extensions": [".csv"],
                    "exclude_extensions": [],
                    "include_hidden_files": True,
                },
            })
            frame = runner._store().head(ref, 10)
            self.assertEqual(list(ref.columns), FILE_LIST_SCHEMA)
            self.assertEqual(frame.iloc[0][DATEINAME], "Report.CSV")
            self.assertEqual(frame.iloc[0][DATEINAME_OHNE_ENDUNG], "Report")
            self.assertEqual(frame.iloc[0][DATEIENDUNG], ".csv")
        finally:
            runner.close()
            temp.cleanup()

    def test_extension_filters_are_normalized_to_leading_dot_form(self):
        temp, _root, runner = self._runner()
        try:
            self.assertEqual(
                runner._normalize_extensions(["csv", "*.TXT", ".Pdf", "", " .CSV "]),
                {".csv", ".txt", ".pdf"},
            )
            self.assertEqual(STEP_TEMPLATES["file_list"]["include_extensions"], [".pdf", ".zip", ".csv"])
        finally:
            runner.close()
            temp.cleanup()

    def test_zip_content_returns_name_variants_and_extension_with_dot(self):
        temp, root, runner = self._runner()
        try:
            archive = root / "sample.zip"
            with zipfile.ZipFile(archive, "w") as handle:
                handle.writestr("folder/a.txt", "a")
                handle.writestr("nested/archive.tar.GZ", "x")
                handle.writestr("README", "readme")

            ref = runner._zip_content({
                "output": "zip",
                "settings": {"source_directory": str(root), "recursive": False},
            })
            frame = runner._store().head(ref, 10).set_index(DATEINAME_IM_ARCHIV)

            self.assertEqual(list(ref.columns), ZIP_CONTENT_SCHEMA)
            self.assertEqual(frame.loc["a.txt", DATEINAME_OHNE_ENDUNG], "a")
            self.assertEqual(frame.loc["a.txt", DATEIENDUNG], ".txt")
            self.assertEqual(frame.loc["archive.tar.GZ", DATEINAME_OHNE_ENDUNG], "archive.tar")
            self.assertEqual(frame.loc["archive.tar.GZ", DATEIENDUNG], ".gz")
            self.assertEqual(frame.loc["README", DATEINAME_OHNE_ENDUNG], "README")
            self.assertEqual(frame.loc["README", DATEIENDUNG], "")
        finally:
            runner.close()
            temp.cleanup()

    def test_zip_content_without_archives_returns_typed_empty_table(self):
        temp, root, runner = self._runner()
        try:
            empty_folder = root / "empty"
            empty_folder.mkdir()
            (empty_folder / "not-an-archive.txt").write_text("x", encoding="utf-8")

            ref = runner._zip_content({
                "output": "empty_zip",
                "settings": {"source_directory": str(empty_folder), "recursive": False},
            })

            self.assertEqual(ref.row_count, 0)
            self.assertEqual(list(ref.columns), ZIP_CONTENT_SCHEMA)
        finally:
            runner.close()
            temp.cleanup()

    def test_append_strict_skips_one_empty_zip_list(self):
        temp, root, runner = self._runner()
        try:
            populated_folder = root / "populated"
            empty_folder = root / "empty"
            populated_folder.mkdir()
            empty_folder.mkdir()
            with zipfile.ZipFile(populated_folder / "sample.zip", "w") as handle:
                handle.writestr("a.txt", "a")

            populated = runner._zip_content({
                "output": "zip_populated",
                "settings": {"source_directory": str(populated_folder), "recursive": False},
            })
            empty = runner._zip_content({
                "output": "zip_empty",
                "settings": {"source_directory": str(empty_folder), "recursive": False},
            })
            runner.values["zip_populated"] = populated
            runner.values["zip_empty"] = empty

            outcome = runner._append_tables({
                "inputs": {"source_1": "zip_populated", "source_2": "zip_empty"},
                "settings": {"column_structure_mode": "strict", "empty_table_action": "skip"},
            })

            self.assertEqual(outcome.value.row_count, 1)
            self.assertEqual(list(outcome.value.columns), ZIP_CONTENT_SCHEMA)
            self.assertIn("1 leere Tabelle übersprungen", outcome.message)
            self.assertIn("1 von 2 Tabellen", outcome.message)
        finally:
            runner.close()
            temp.cleanup()

    def test_append_error_mode_rejects_one_empty_zip_list(self):
        temp, root, runner = self._runner()
        try:
            populated = runner._persist_tabular_value(pd.DataFrame({"A": [1]}), "populated")
            empty = runner._persist_tabular_value(pd.DataFrame(columns=["A"]), "empty")
            runner.values["populated"] = populated
            runner.values["empty"] = empty

            with self.assertRaisesRegex(ValueError, "Mindestens eine ausgewählte Tabelle ist leer"):
                runner._append_tables({
                    "inputs": {"source_1": "populated", "source_2": "empty"},
                    "settings": {"column_structure_mode": "strict", "empty_table_action": "error"},
                })
        finally:
            runner.close()
            temp.cleanup()

    def test_date_conversion_accepts_source_and_already_target_format(self):
        temp, _root, runner = self._runner()
        try:
            source = runner._persist_tabular_value(
                pd.DataFrame({"Datum": ["2026-02-07", "08.02.2026"]}),
                "mixed_dates",
            )
            runner.values["mixed_dates"] = source
            settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
            settings.update({
                "rules": [{"column": "Datum", "operations": ["to_date"]}],
                "source_date_format": "%Y-%m-%d",
                "target_date_format": "%d.%m.%Y",
                "conversion_error_mode": "error",
            })

            converted = runner._convert_data_types({
                "output": "converted",
                "inputs": {"source": "mixed_dates"},
                "settings": settings,
            })
            frame = runner._store().head(converted, 10)

            self.assertEqual(frame["Datum"].tolist(), [date(2026, 2, 7), date(2026, 2, 8)])
            self.assertEqual(converted.logical_types["Datum"], "date")
            self.assertEqual(converted.display_formats["Datum"], "%d.%m.%Y")
        finally:
            runner.close()
            temp.cleanup()

    def test_date_conversion_still_rejects_unrelated_invalid_value(self):
        temp, _root, runner = self._runner()
        try:
            source = runner._persist_tabular_value(pd.DataFrame({"Datum": ["kein Datum"]}), "invalid_date")
            runner.values["invalid_date"] = source
            settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
            settings.update({
                "rules": [{"column": "Datum", "operations": ["to_date"]}],
                "source_date_format": "%Y-%m-%d",
                "target_date_format": "%d.%m.%Y",
                "conversion_error_mode": "error",
            })

            with self.assertRaisesRegex(ValueError, "kein Datum"):
                runner._convert_data_types({
                    "output": "converted",
                    "inputs": {"source": "invalid_date"},
                    "settings": settings,
                })
        finally:
            runner.close()
            temp.cleanup()

    def test_ui_control_geometry_and_native_border_protection_are_encoded(self):
        root = Path(__file__).resolve().parents[1]
        dialogs = (root / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
        visuals = (root / "app" / "ui" / "task_visuals.py").read_text(encoding="utf-8")

        self.assertIn("FORM_CONTROL_HEIGHT = 36", dialogs)
        self.assertIn("TABLE_CONTROL_VERTICAL_MARGIN = 2", dialogs)
        self.assertIn("header.setDefaultSectionSize(TABLE_CONTROL_ROW_HEIGHT)", dialogs)
        self.assertIn("header.setMinimumSectionSize(TABLE_CONTROL_ROW_HEIGHT)", dialogs)
        self.assertIn("self.table.setRowHeight(row, max(self.table.rowHeight(row), TABLE_CONTROL_ROW_HEIGHT))", dialogs)
        self.assertIn('(\"QComboBox\", \"QLineEdit\", \"QAbstractSpinBox\")', visuals)
        self.assertIn("continue", visuals[visuals.index('embedded.inherits(class_name)'):])


if __name__ == "__main__":
    unittest.main()
