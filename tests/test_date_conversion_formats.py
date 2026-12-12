from __future__ import annotations

import copy
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from app.disk_table import RunTableStore
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


class DateConversionFormatTests(unittest.TestCase):
    def _environment(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return temp, root, paths, ScenarioRepository(paths)

    def test_source_date_format_dd_mm_slash_parses_ambiguity_explicitly(self):
        temp, root, paths, repo = self._environment()
        try:
            source = root / "input.csv"
            source.write_text("Datum\n07/02/2026\n", encoding="utf-8")
            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            csv_settings.update({"file": str(source), "delimiter": ";", "discovered_columns": ["Datum"], "selected_columns": ["Datum"]})
            convert = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
            convert.update({
                "rules": [{"column": "Datum", "operations": ["to_date"]}],
                "source_date_format": "%d/%m/%Y",
                "target_date_format": "%d.%m.%Y",
            })
            output = root / "date1.xlsx"
            excel = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{"input": "source", "sheet_name": "Datum", "selected_columns": ["Datum"], "selected_columns_order": ["Datum"], "rename_columns": {}}],
            })
            scenario = {"id": "date1", "name": "Date", "options": {}, "steps": [
                {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Datum"], "settings": csv_settings},
                {"id": "2", "name": "Datum", "type": "convert_data_type", "inputs": {"source": "a"}, "output": "b", "schema": ["Datum"], "settings": convert},
                {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "b"}, "output": "c", "schema": ["Datum"], "settings": excel},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="date1")
            try:
                result = runner.run()
                ref = runner.values["b"]
                self.assertEqual(ref.logical_types["Datum"], "date")
                self.assertEqual(ref.display_formats["Datum"], "%d.%m.%Y")
                self.assertEqual(ref.head(1).iloc[0]["Datum"], date(2026, 2, 7))
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")
        finally:
            temp.cleanup()

    def test_source_date_format_mm_dd_slash_produces_different_date(self):
        series = pd.Series(["07/02/2026"])
        from app.core.types import coerce_series_to_logical_type
        result = coerce_series_to_logical_type(series, "date", date_format="%m/%d/%Y", errors="raise")
        self.assertEqual(result.iloc[0], date(2026, 7, 2))

    def test_display_format_survives_sqlite_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            store = RunTableStore(Path(directory) / "pipeline.sqlite")
            try:
                store.append_frame(
                    "dates",
                    pd.DataFrame({"Datum": [date(2026, 2, 7)]}),
                    create=True,
                    logical_types={"Datum": "date"},
                    display_formats={"Datum": "%d.%m.%Y"},
                )
                ref = store.ref("dates")
                self.assertEqual(ref.display_formats, {"Datum": "%d.%m.%Y"})
                copied = store.copy(ref, "copy")
                self.assertEqual(copied.display_formats, {"Datum": "%d.%m.%Y"})
            finally:
                store.close()

    def test_target_date_format_is_applied_in_excel(self):
        temp, root, paths, repo = self._environment()
        try:
            source = root / "input.csv"
            output = root / "date.xlsx"
            source.write_text("Datum\n07/02/2026\n", encoding="utf-8")
            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            csv_settings.update({"file": str(source), "delimiter": ";", "discovered_columns": ["Datum"], "selected_columns": ["Datum"]})
            convert = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
            convert.update({
                "rules": [{"column": "Datum", "operations": ["to_date"]}],
                "source_date_format": "%d/%m/%Y",
                "target_date_format": "%d.%m.%Y",
            })
            excel = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{"input": "source", "sheet_name": "Datum", "selected_columns": ["Datum"], "selected_columns_order": ["Datum"], "rename_columns": {}}],
            })
            scenario = {"id": "date2", "name": "Date Excel", "options": {}, "steps": [
                {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Datum"], "settings": csv_settings},
                {"id": "2", "name": "Datum", "type": "convert_data_type", "inputs": {"source": "a"}, "output": "b", "schema": ["Datum"], "settings": convert},
                {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "b"}, "output": "c", "schema": ["Datum"], "settings": excel},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="date2")
            try:
                result = runner.run()
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")
            workbook = import_openpyxl().load_workbook(output, read_only=False, data_only=True)
            try:
                cell = workbook["Datum"]["A2"]
                self.assertIn(cell.value, (date(2026, 2, 7), datetime(2026, 2, 7)))
                self.assertEqual(cell.number_format, "dd.mm.yyyy")
            finally:
                workbook.close()
        finally:
            temp.cleanup()


    def test_target_datetime_format_uses_lowercase_ui_convention_and_excel_style(self):
        self.assertEqual(ScenarioRunner._excel_number_format("%d.%m.%Y %H:%M:%S"), "dd.mm.yyyy hh:mm:ss")

    def test_type_conversion_ui_uses_fixed_formats_and_rounding_examples(self):
        source = (Path(__file__).parents[1] / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
        block = source[source.index("def _build_convert_data_type"):source.index("def _build_filter_rows")]
        self.assertIn('Abrunden (1,9 -> 1)', block)
        self.assertIn('Aufrunden (1,1 -> 2)', block)
        self.assertIn('Mathematisches Runden (1,5 -> 2; 1,4 -> 1)', block)
        self.assertIn('(\"hh:mm:ss\", \"%H:%M:%S\")'.replace('\\"','\"'), block)
        self.assertIn('Benutzerdefiniert', block)
        self.assertIn('%#H', block)
        self.assertIn('%p', block)
        self.assertNotIn('Automatisch', block)

    def test_type_conversion_defaults_have_only_fixed_formats(self):
        settings = STEP_TEMPLATES["convert_data_type"]
        self.assertEqual(settings["source_date_format"], "%d.%m.%Y")
        self.assertEqual(settings["target_date_format"], "%d.%m.%Y")
        self.assertEqual(settings["source_time_format"], "%H:%M:%S")
        self.assertEqual(settings["target_time_format"], "%H:%M:%S")
        self.assertIn("source_date_format_custom", settings)
        self.assertIn("target_date_format_custom", settings)

    def test_custom_compact_timestamp_can_be_converted_to_date(self):
        temp, root, paths, repo = self._environment()
        try:
            runner = ScenarioRunner(repo, paths, {"id": "custom_date", "name": "Custom", "steps": []}, run_id="custom_date")
            try:
                ref = runner._persist_tabular_value(pd.DataFrame({"Zeitstempel": [260602143139]}), "src")
                runner.values["src"] = ref
                settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
                settings.update({
                    "rules": [{"column": "Zeitstempel", "operations": ["to_date"]}],
                    "source_date_format": "%y%m%d%H%M%S",
                    "target_date_format": "%d.%m.%Y",
                })
                converted = runner._convert_data_types({
                    "output": "converted",
                    "inputs": {"source": "src"},
                    "settings": settings,
                })
                self.assertEqual(converted.head(1).iloc[0]["Zeitstempel"], date(2026, 6, 2))
                self.assertEqual(converted.display_formats["Zeitstempel"], "%d.%m.%Y")
            finally:
                runner.close()
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
