from __future__ import annotations

import unittest

from app.core.scenario_analysis import analyze_scenario
from app.core.scenario_validation import validate_scenario
from app.core.schema_state import (
    AUTOMATIC_SCHEMA_TYPES,
    FIXED_SCHEMA_TYPES,
    MANUAL_STRUCTURE_TYPES,
    MULTI_INPUT_SCHEMA_TYPES,
    manual_structure_ready,
)
from app.task_catalog import CREATABLE_TASK_TYPES


def step(step_id: str, step_type: str, output: str = "", *, inputs=None, settings=None, name=None):
    return {
        "id": step_id,
        "name": name or step_id,
        "type": step_type,
        "output": output,
        "inputs": inputs or {},
        "settings": settings or {},
    }


def csv_source(step_id: str, output: str, columns: list[str]):
    return step(
        step_id,
        "csv_load",
        output,
        settings={
            "file": f"{step_id}.csv",
            "discovered_columns": list(columns),
            "selected_columns": list(columns),
        },
    )


class SchemaLifecycleTests(unittest.TestCase):
    def test_176_every_task_has_exactly_one_schema_mode(self):
        creatable = set(CREATABLE_TASK_TYPES)
        self.assertEqual(creatable, set(MANUAL_STRUCTURE_TYPES) | set(FIXED_SCHEMA_TYPES) | set(AUTOMATIC_SCHEMA_TYPES))
        self.assertFalse(set(MANUAL_STRUCTURE_TYPES) & set(FIXED_SCHEMA_TYPES))
        self.assertFalse(set(MANUAL_STRUCTURE_TYPES) & set(AUTOMATIC_SCHEMA_TYPES))
        self.assertFalse(set(FIXED_SCHEMA_TYPES) & set(AUTOMATIC_SCHEMA_TYPES))

    def test_178_multi_input_tasks_are_automatic_and_source_specific(self):
        self.assertTrue(set(MULTI_INPUT_SCHEMA_TYPES) <= set(AUTOMATIC_SCHEMA_TYPES))
        self.assertEqual(
            set(MULTI_INPUT_SCHEMA_TYPES),
            {"data_join", "multi_source_consolidate", "append_tables", "excel_export"},
        )

    def test_179_manual_structure_readiness_is_central(self):
        self.assertFalse(manual_structure_ready("csv_load", {"file": "a.csv"}))
        self.assertTrue(manual_structure_ready("csv_load", {"discovered_columns": ["A"]}))
        self.assertFalse(manual_structure_ready("mdb_load", {"table": "T"}))
        self.assertTrue(manual_structure_ready("mdb_load", {"table": "T", "discovered_columns": ["ID"]}))
        self.assertFalse(manual_structure_ready("xml_read", {"mappings": [{"column": "A", "path": "/a"}]}))
        self.assertTrue(manual_structure_ready("xml_read", {"discovered_xml_paths": ["/a"]}))

    def test_180_runner_validation_rejects_manual_task_without_structure(self):
        scenario = {"steps": [step("merge", "csv_merge", "out", settings={"source_directory": "C:/data"})]}
        errors = validate_scenario(scenario, require_export=False)
        self.assertTrue(any("Struktur" in message for message in errors), errors)

    def test_181_validation_rejects_incomplete_join_even_without_editor(self):
        scenario = {
            "steps": [
                csv_source("a", "a_out", ["ID", "A"]),
                csv_source("b", "b_out", ["ID", "B"]),
                step(
                    "join", "data_join", "joined",
                    inputs={"left": "a_out", "right": "b_out"},
                    settings={"keys": [], "left_columns_mode": "all", "right_columns_mode": "all"},
                ),
            ]
        }
        errors = validate_scenario(scenario, require_export=False)
        self.assertTrue(any("Verknüpfungsschlüssel" in message for message in errors), errors)

    def test_182_validation_rejects_incomplete_consolidation_key(self):
        scenario = {
            "steps": [
                csv_source("a", "a_out", ["ID", "A"]),
                csv_source("b", "b_out", ["ID", "B"]),
                step(
                    "con", "multi_source_consolidate", "out",
                    inputs={"source_1": "a_out", "source_2": "b_out"},
                    settings={"keys": [{"source_1": "ID"}]},
                ),
            ]
        }
        errors = validate_scenario(scenario, require_export=False)
        self.assertTrue(any("Konsolidierungsschlüssel" in message for message in errors), errors)

    def test_183_validation_rejects_empty_selected_dedup_columns(self):
        scenario = {
            "steps": [
                csv_source("a", "a_out", ["ID"]),
                step(
                    "d", "deduplicate", "out", inputs={"source": "a_out"},
                    settings={"deduplication": {"columns_mode": "selected", "columns": []}},
                ),
            ]
        }
        errors = validate_scenario(scenario, require_export=False)
        self.assertTrue(any("Schlüsselspalte" in message for message in errors), errors)

    def test_184_validation_rejects_excel_input_without_own_sheet_config(self):
        scenario = {
            "steps": [
                csv_source("a", "a_out", ["A"]),
                csv_source("b", "b_out", ["B"]),
                step(
                    "x", "excel_export", "excel_out",
                    inputs={"source": "a_out", "sheet_2": "b_out"},
                    settings={
                        "output_file_name": "x.xlsx",
                        "sheets": [{"input": "source", "sheet_name": "A", "selected_columns": ["A"]}],
                    },
                ),
            ]
        }
        errors = validate_scenario(scenario, require_export=False)
        self.assertTrue(any("eigene Spalteneinstellungen" in message for message in errors), errors)

    def test_185_xml_automatic_schema_has_no_stale_field_mapping(self):
        scenario = {
            "steps": [
                step("files", "file_list", "files_out", settings={"source_directory": "C:/data"}),
                step("xml", "xml_read", "xml_out", inputs={"source": "files_out"},
                     settings={"discovered_xml_paths": ["root.id", "root.name"],
                               "structure_mode": "strict", "multiple_mode": "separate"}),
            ]
        }
        issues = analyze_scenario(scenario, require_export=False, check_local_paths=False)
        self.assertFalse(any(issue.code == "missing_column" for issue in issues), issues)

    def test_186_scenario_check_validates_excel_rename_against_its_source_only(self):
        scenario = {
            "steps": [
                csv_source("a", "a_out", ["A"]),
                csv_source("b", "b_out", ["B"]),
                step(
                    "x", "excel_export", "excel_out",
                    inputs={"source": "a_out", "sheet_2": "b_out"},
                    settings={
                        "output_file_name": "x.xlsx",
                        "sheets": [
                            {"input": "source", "sheet_name": "A", "selected_columns": ["A"], "rename_columns": {}},
                            {"input": "sheet_2", "sheet_name": "B", "selected_columns": ["B"], "rename_columns": {"A": "Falsch"}},
                        ],
                    },
                ),
            ]
        }
        issues = analyze_scenario(scenario, require_export=False, check_local_paths=False)
        self.assertTrue(any(issue.code == "missing_column" and "Excel-Umbenennung" in issue.message for issue in issues), issues)

    def test_187_strict_append_checks_each_input_schema(self):
        scenario = {
            "steps": [
                csv_source("a", "a_out", ["ID", "A"]),
                csv_source("b", "b_out", ["ID", "B"]),
                step(
                    "append", "append_tables", "out",
                    inputs={"source_1": "a_out", "source_2": "b_out"},
                    settings={"column_structure_mode": "strict"},
                ),
            ]
        }
        issues = analyze_scenario(scenario, require_export=False, check_local_paths=False)
        self.assertTrue(any(issue.code == "append_schema_mismatch" for issue in issues), issues)


if __name__ == "__main__":
    unittest.main()
