from __future__ import annotations

import unittest

from app.excel_outputs import configured_excel_sources, ensure_excel_passthrough_specs
from app.schema import infer_step_schema, recalculate_scenario_schemas


class SchemaAndExcelTests(unittest.TestCase):
    def test_29_replacement_target_is_in_schema(self):
        step = {
            "type": "replace_column_values",
            "inputs": {"source": "input"},
            "settings": {"rules": [{"column": "Status", "target_column": "Status_neu"}]},
        }
        result = infer_step_schema(step, {"input": ["ID", "Status"]})
        self.assertEqual(result, ["ID", "Status", "Status_neu"])

    def test_30_join_can_select_left_columns(self):
        step = {
            "type": "data_join",
            "inputs": {"left": "L", "right": "R"},
            "settings": {"left_columns": ["ID"], "right_columns": ["Value"]},
        }
        self.assertEqual(infer_step_schema(step, {"L": ["ID", "Name"], "R": ["ID", "Value"]}), ["ID", "Value"])

    def test_31_excel_selected_columns(self):
        step = {
            "type": "excel_export",
            "inputs": {"source": "T"},
            "settings": {"sheets": [{"input": "source", "sheet_name": "Ergebnis", "selected_columns": ["B"], "rename_columns": {}}]},
        }
        self.assertEqual(infer_step_schema(step, {"T": ["A", "B"]}), ["B"])

    def test_32_excel_rename_columns(self):
        step = {
            "type": "excel_export",
            "inputs": {"source": "T"},
            "settings": {"sheets": [{"input": "source", "sheet_name": "Ergebnis", "selected_columns": ["A", "B"], "rename_columns": {"B": "Neu"}}]},
        }
        self.assertEqual(infer_step_schema(step, {"T": ["A", "B"]}), ["A", "Neu"])

    def test_33_configured_excel_sources_respects_removed_sheet(self):
        step = {
            "type": "excel_export",
            "inputs": {"source": "clean", "sheet_2": "dupes"},
            "settings": {"sheets": [{"input": "source", "sheet_name": "Clean"}]},
        }
        sources = configured_excel_sources(step)
        self.assertEqual(sources, [{"input": "source", "source": "clean", "sheet_name": "Clean"}])

    def test_34_excel_passthrough_does_not_readd_removed_sheet(self):
        step = {
            "type": "excel_export",
            "output": "excel_out",
            "inputs": {"source": "clean", "sheet_2": "dupes"},
            "settings": {"sheets": [{"input": "source", "sheet_name": "Clean"}]},
        }
        specs = ensure_excel_passthrough_specs(step, sources=configured_excel_sources(step))
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]["source"], "clean")

    def test_35_recalculate_scenario_propagates_new_replacement_column_to_excel(self):
        scenario = {
            "steps": [
                {"id": "1", "type": "csv_merge", "output": "a", "inputs": {}, "settings": {"discovered_columns": ["Status"]}},
                {"id": "2", "type": "replace_column_values", "output": "b", "inputs": {"source": "a"}, "settings": {"rules": [{"column": "Status", "target_column": "Status_neu"}]}},
                {"id": "3", "type": "excel_export", "output": "c", "inputs": {"source": "b"}, "settings": {"sheets": [{"input": "source", "sheet_name": "Ergebnis", "selected_columns": ["Status", "Status_neu"], "rename_columns": {}}]}},
            ]
        }
        recalculate_scenario_schemas(scenario)
        self.assertEqual(scenario["steps"][1]["schema"], ["Status", "Status_neu"])
        self.assertEqual(scenario["steps"][2]["schema"], ["Status", "Status_neu"])

    def test_143_excel_each_sheet_has_own_column_selection(self):
        scenario = {
            "steps": [
                {"id": "1", "type": "csv_load", "output": "left", "inputs": {}, "settings": {"discovered_columns": ["A", "B"], "selected_columns": ["A", "B"]}},
                {"id": "2", "type": "csv_load", "output": "right", "inputs": {}, "settings": {"discovered_columns": ["C", "D"], "selected_columns": ["C", "D"]}},
                {
                    "id": "3", "type": "excel_export", "output": "excel",
                    "inputs": {"source": "left", "sheet_2": "right"},
                    "settings": {
                        "sheets": [
                            {"input": "source", "sheet_name": "Links", "selected_columns": ["B"], "rename_columns": {"B": "B_neu"}},
                            {"input": "sheet_2", "sheet_name": "Rechts", "selected_columns": ["D"], "rename_columns": {"D": "D_neu"}},
                        ]
                    },
                },
            ]
        }
        recalculate_scenario_schemas(scenario)
        excel = scenario["steps"][2]
        specs = ensure_excel_passthrough_specs(excel, sources=configured_excel_sources(excel))
        self.assertEqual(excel["schema"], ["B_neu"])
        self.assertEqual(len(specs), 2)
        scenario["steps"].append({"id": "4", "type": "filter_rows", "output": "x", "inputs": {"source": specs[1]["output"]}, "settings": {"conditions": []}})
        recalculate_scenario_schemas(scenario)
        self.assertEqual(scenario["steps"][3]["schema"], ["D_neu"])


if __name__ == "__main__":
    unittest.main()
