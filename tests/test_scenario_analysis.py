from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY
from app.core.scenario_analysis import analyze_scenario, unused_result_refs


class ScenarioAnalysisTests(unittest.TestCase):
    def test_111_unused_result_is_detected(self):
        scenario = {"steps": [
            {"id": "1", "name": "Quelle", "type": "file_list", "inputs": {}, "output": "files", "settings": {"source_directory": "."}},
            {"id": "2", "name": "Quelle 2", "type": "file_list", "inputs": {}, "output": "unused", "settings": {"source_directory": "."}},
            {"id": "3", "name": "CSV", "type": "csv_merge", "inputs": {"source": "files"}, "output": "table", "settings": {}},
            {"id": "4", "name": "Excel", "type": "excel_export", "inputs": {"source": "table"}, "output": "excel", "settings": {"output_file_name": "x.xlsx"}},
        ]}
        self.assertEqual([ref for _step, ref in unused_result_refs(scenario)], ["unused"])

    def test_112_missing_local_source_is_error(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing.csv"
            scenario = {"steps": [{"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "settings": {"file": str(missing)}}]}
            issues = analyze_scenario(scenario, require_export=False)
            self.assertTrue(any(issue.code == "missing_source" and issue.severity == "error" for issue in issues))

    def test_113_unavailable_network_source_blocks_preflight(self):
        scenario = {"steps": [{"id": "1", "name": "CSV", "type": "csv_merge", "inputs": {}, "output": "a", "settings": {"source_directory": r"\\server\share\folder"}}]}
        with patch("app.core.scenario_analysis._probe_network_source", return_value=("unavailable", "Netzwerkname wurde nicht gefunden")):
            issues = analyze_scenario(scenario, require_export=False)
        self.assertTrue(any(issue.code == "network_source_unavailable" and issue.severity == "error" for issue in issues))
        self.assertFalse(any(issue.code == "network_path_deferred" for issue in issues))

    def test_113a_available_network_source_passes_source_check(self):
        scenario = {"steps": [{"id": "1", "name": "CSV", "type": "csv_merge", "inputs": {}, "output": "a", "settings": {"source_directory": r"\\server\share\folder"}}]}
        with patch("app.core.scenario_analysis._probe_network_source", return_value=("ok", "")):
            issues = analyze_scenario(scenario, require_export=False)
        self.assertFalse(any(issue.code.startswith("network_source_") for issue in issues))

    def test_113b_network_timeout_blocks_preflight(self):
        scenario = {"steps": [{"id": "1", "name": "CSV", "type": "csv_merge", "inputs": {}, "output": "a", "settings": {"source_directory": r"\\server\share\folder"}}]}
        with patch("app.core.scenario_analysis._probe_network_source", return_value=("timeout", "keine Antwort innerhalb von 15 s")):
            issues = analyze_scenario(scenario, require_export=False)
        self.assertTrue(any(issue.code == "network_source_timeout" and issue.severity == "error" for issue in issues))

    def test_114_busy_output_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.xlsx"
            GLOBAL_OUTPUT_RESOURCE_REGISTRY.reserve("other", [path], owner_label="Anderes Szenario")
            try:
                scenario = {"steps": [{"id": "1", "name": "Excel", "type": "excel_export", "inputs": {"source": "a"}, "output": "x", "settings": {"output_file_name": str(path)}}]}
                issues = analyze_scenario(scenario, require_export=False, results_dir=Path(temp), check_local_paths=False)
                self.assertTrue(any(issue.code == "output_busy" and "Anderes Szenario" in issue.message for issue in issues))
            finally:
                GLOBAL_OUTPUT_RESOURCE_REGISTRY.release_owner("other")

    def test_129_missing_configured_column_is_reported(self):
        scenario = {"steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "settings": {"file": __file__, "discovered_columns": ["A"], "selected_columns": ["A"]}},
            {"id": "2", "name": "Filter", "type": "filter_rows", "inputs": {"source": "a"}, "output": "b", "settings": {"conditions": [{"column": "B", "operator": "equals", "value": "x"}]}},
        ]}
        issues = analyze_scenario(scenario, require_export=False)
        self.assertTrue(any(issue.code == "missing_column" and "B" in issue.message for issue in issues))

    def test_130_existing_configured_column_is_not_reported(self):
        scenario = {"steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "settings": {"file": __file__, "discovered_columns": ["A"], "selected_columns": ["A"]}},
            {"id": "2", "name": "Filter", "type": "filter_rows", "inputs": {"source": "a"}, "output": "b", "settings": {"conditions": [{"column": "A", "operator": "equals", "value": "x"}]}},
        ]}
        issues = analyze_scenario(scenario, require_export=False)
        self.assertFalse(any(issue.code == "missing_column" for issue in issues))

    def test_139_excel_passthrough_uses_selected_and_renamed_schema(self):
        scenario = {"steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "settings": {"file": __file__, "discovered_columns": ["A", "B"], "selected_columns": ["A", "B"]}},
            {"id": "2", "name": "Excel", "type": "excel_export", "inputs": {"source": "a"}, "output": "excel_table", "settings": {"output_file_name": "x.xlsx", "sheets": [{"input": "source", "sheet_name": "Ergebnis", "selected_columns": ["A"], "rename_columns": {"A": "X"}}]}},
            {"id": "3", "name": "Filter", "type": "filter_rows", "inputs": {"source": "excel_table"}, "output": "b", "settings": {"conditions": [{"column": "X", "operator": "equals", "value": "1"}]}},
        ]}
        issues = analyze_scenario(scenario, require_export=False, check_local_paths=False)
        self.assertFalse(any(issue.code == "missing_column" and "X" in issue.message for issue in issues))

    def test_140_excel_passthrough_rejects_old_name_after_rename(self):
        scenario = {"steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "settings": {"file": __file__, "discovered_columns": ["A"], "selected_columns": ["A"]}},
            {"id": "2", "name": "Excel", "type": "excel_export", "inputs": {"source": "a"}, "output": "excel_table", "settings": {"output_file_name": "x.xlsx", "sheets": [{"input": "source", "sheet_name": "Ergebnis", "selected_columns": ["A"], "rename_columns": {"A": "X"}}]}},
            {"id": "3", "name": "Filter", "type": "filter_rows", "inputs": {"source": "excel_table"}, "output": "b", "settings": {"conditions": [{"column": "A", "operator": "equals", "value": "1"}]}},
        ]}
        issues = analyze_scenario(scenario, require_export=False, check_local_paths=False)
        self.assertTrue(any(issue.code == "missing_column" and "A" in issue.message for issue in issues))

    def test_141_optional_file_list_input_ignores_stale_direct_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = str(Path(temp) / "old_missing_folder")
            scenario = {"steps": [
                {"id": "1", "name": "Dateiliste", "type": "file_list", "inputs": {}, "output": "files", "settings": {"source_directory": temp}},
                {"id": "2", "name": "CSV", "type": "csv_merge", "inputs": {"source": "files"}, "output": "table", "settings": {"source_directory": missing}},
            ]}
            issues = analyze_scenario(scenario, require_export=False)
            self.assertFalse(any(issue.code == "missing_source" and missing in issue.message for issue in issues))


if __name__ == "__main__":
    unittest.main()
