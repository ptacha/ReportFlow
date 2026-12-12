from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


class EndToEndTests(unittest.TestCase):
    def _environment(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        return temp, root, paths, ScenarioRepository(paths)

    @staticmethod
    def _rows(path: Path):
        workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook[workbook.sheetnames[0]]
            return list(worksheet.iter_rows(values_only=True))
        finally:
            workbook.close()

    def test_85_csv_convert_excel_roundtrip_preserves_code_and_number(self):
        temp, root, paths, repo = self._environment()
        try:
            source = root / "input.csv"
            output = root / "result.xlsx"
            source.write_text("Code;Betrag\n001;1,25\n002;2,50\n", encoding="utf-8")
            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            csv_settings.update({"file": str(source), "delimiter": ";", "discovered_columns": ["Code", "Betrag"], "selected_columns": ["Code", "Betrag"]})
            convert_settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
            convert_settings.update({"rules": [{"column": "Betrag", "operations": ["to_float"]}], "decimal_separator": ","})
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{
                    "input": "source", "sheet_name": "Ergebnis",
                    "selected_columns": ["Code", "Betrag"],
                    "selected_columns_order": ["Code", "Betrag"], "rename_columns": {},
                }],
            })
            scenario = {"id": "s85", "name": "E2E", "options": {}, "steps": [
                {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Code", "Betrag"], "settings": csv_settings},
                {"id": "2", "name": "Typ", "type": "convert_data_type", "inputs": {"source": "a"}, "output": "b", "schema": ["Code", "Betrag"], "settings": convert_settings},
                {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "b"}, "output": "c", "schema": ["Code", "Betrag"], "settings": excel_settings},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="run85")
            try:
                result = runner.run()
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")
            self.assertEqual(self._rows(output), [("Code", "Betrag"), ("001", 1.25), ("002", 2.5)])
        finally:
            temp.cleanup()

    def test_86_replacement_target_column_reaches_excel_without_fake_date(self):
        temp, root, paths, repo = self._environment()
        try:
            source = root / "input.csv"
            output = root / "result.xlsx"
            source.write_text("Status;Datum\nA;01.01.2026\nB;02.01.2026\n", encoding="utf-8")
            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            csv_settings.update({"file": str(source), "delimiter": ";", "discovered_columns": ["Status", "Datum"], "selected_columns": ["Status", "Datum"]})
            replace_settings = copy.deepcopy(STEP_TEMPLATES["replace_column_values"])
            replace_settings.update({"rules": [{"column": "Status", "old_value": "A", "new_value": "Aktiv", "target_column": "Status_neu"}]})
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [{
                    "input": "source", "sheet_name": "Ergebnis",
                    "selected_columns": ["Status", "Datum", "Status_neu"],
                    "selected_columns_order": ["Status", "Datum", "Status_neu"], "rename_columns": {},
                }],
            })
            scenario = {"id": "s86", "name": "E2E Replace", "options": {}, "steps": [
                {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Status", "Datum"], "settings": csv_settings},
                {"id": "2", "name": "Replace", "type": "replace_column_values", "inputs": {"source": "a"}, "output": "b", "schema": ["Status", "Datum", "Status_neu"], "settings": replace_settings},
                {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "b"}, "output": "c", "schema": ["Status", "Datum", "Status_neu"], "settings": excel_settings},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="run86")
            try:
                result = runner.run()
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")
            rows = self._rows(output)
            self.assertEqual(rows[0], ("Status", "Datum", "Status_neu"))
            self.assertEqual(rows[1][0], "A")
            self.assertEqual(rows[1][2], "Aktiv")
            self.assertEqual(rows[2][2], "B")
        finally:
            temp.cleanup()

    def test_144_excel_two_sources_use_independent_columns(self):
        temp, root, paths, repo = self._environment()
        try:
            left = root / "left.csv"
            right = root / "right.csv"
            output = root / "two_sources.xlsx"
            left.write_text("A;B\n1;left\n", encoding="utf-8")
            right.write_text("C;D\n2;right\n", encoding="utf-8")
            left_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            left_settings.update({"file": str(left), "delimiter": ";", "discovered_columns": ["A", "B"], "selected_columns": ["A", "B"]})
            right_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            right_settings.update({"file": str(right), "delimiter": ";", "discovered_columns": ["C", "D"], "selected_columns": ["C", "D"]})
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
            excel_settings.update({
                "output_file_name": str(output), "overwrite": True, "include_run_info": False,
                "sheets": [
                    {"input": "source", "sheet_name": "Links", "selected_columns": ["B"], "selected_columns_order": ["A", "B"], "rename_columns": {"B": "Text_links"}},
                    {"input": "sheet_2", "sheet_name": "Rechts", "selected_columns": ["D"], "selected_columns_order": ["C", "D"], "rename_columns": {"D": "Text_rechts"}},
                ],
            })
            scenario = {"id": "s144", "name": "Excel getrennt", "options": {}, "steps": [
                {"id": "1", "name": "Links", "type": "csv_load", "inputs": {}, "output": "left", "schema": ["A", "B"], "settings": left_settings},
                {"id": "2", "name": "Rechts", "type": "csv_load", "inputs": {}, "output": "right", "schema": ["C", "D"], "settings": right_settings},
                {"id": "3", "name": "Excel", "type": "excel_export", "inputs": {"source": "left", "sheet_2": "right"}, "output": "excel", "schema": ["Text_links"], "settings": excel_settings},
            ]}
            runner = ScenarioRunner(repo, paths, scenario, run_id="run144")
            try:
                result = runner.run()
            finally:
                runner.close()
            self.assertEqual(result["status"], "success")
            workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
            try:
                self.assertEqual(workbook.sheetnames, ["Links", "Rechts"])
                self.assertEqual(list(workbook["Links"].iter_rows(values_only=True)), [("Text_links",), ("left",)])
                self.assertEqual(list(workbook["Rechts"].iter_rows(values_only=True)), [("Text_rechts",), ("right",)])
            finally:
                workbook.close()
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
