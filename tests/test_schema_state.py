from __future__ import annotations

import unittest

from app.core.schema_state import (
    MANUAL_STRUCTURE_TYPES,
    MULTI_INPUT_SCHEMA_TYPES,
    find_schema_reference_issues,
)


class SchemaStateTests(unittest.TestCase):
    def test_155_xml_is_manual_structure_task(self):
        self.assertIn("xml_read", MANUAL_STRUCTURE_TYPES)

    def test_156_filter_old_column_is_rejected_after_source_change(self):
        issues = find_schema_reference_issues(
            "filter_rows",
            {"conditions": [{"column": "Status", "operator": "equals", "value": "A"}]},
            {"source": "new"},
            {"new": ["ID", "Datum"]},
        )
        self.assertEqual([(item.context, item.column) for item in issues], [("Filter", "Status")])

    def test_157_replacement_old_source_column_is_rejected(self):
        issues = find_schema_reference_issues(
            "replace_column_values",
            {"rules": [{"column": "Alt", "target_column": "Neu"}]},
            {"source": "new"},
            {"new": ["ID"]},
        )
        self.assertEqual([item.column for item in issues], ["Alt"])

    def test_158_calculation_checks_column_operands_only(self):
        issues = find_schema_reference_issues(
            "calculated_or_conditional_column",
            {"calculations": [{"name": "X", "rows": [
                {"kind": "column", "column": "Betrag", "operation": "add"},
                {"kind": "constant", "value": "2", "operation": ""},
            ]}]},
            {"source": "new"},
            {"new": ["ID"]},
        )
        self.assertEqual([item.column for item in issues], ["Betrag"])

    def test_159_deduplicate_checks_current_source_schema(self):
        issues = find_schema_reference_issues(
            "deduplicate",
            {"deduplication": {"columns": ["Kundennummer"]}},
            {"source": "new"},
            {"new": ["ID", "Name"]},
        )
        self.assertEqual([item.column for item in issues], ["Kundennummer"])

    def test_160_join_checks_left_and_right_separately(self):
        issues = find_schema_reference_issues(
            "data_join",
            {
                "keys": [{"left_column": "L_ID", "right_column": "R_ID"}],
                "left_columns": ["L_Name"],
                "right_columns": ["R_Value"],
            },
            {"left": "L", "right": "R"},
            {"L": ["L_ID", "L_Name"], "R": ["R_ID"]},
        )
        self.assertEqual([(item.input_name, item.column) for item in issues], [("right", "R_Value")])

    def test_161_multi_source_keys_are_checked_per_input(self):
        issues = find_schema_reference_issues(
            "multi_source_consolidate",
            {"keys": [{"source_1": "ID", "source_2": "Code"}]},
            {"source_1": "A", "source_2": "B"},
            {"A": ["ID"], "B": ["ID"]},
        )
        self.assertEqual([(item.input_name, item.column) for item in issues], [("source_2", "Code")])

    def test_162_excel_each_sheet_is_checked_against_own_source(self):
        issues = find_schema_reference_issues(
            "excel_export",
            {
                "sheets": [
                    {"input": "source", "sheet_name": "Links", "selected_columns": ["A"]},
                    {"input": "sheet_2", "sheet_name": "Rechts", "selected_columns": ["A"]},
                ]
            },
            {"source": "L", "sheet_2": "R"},
            {"L": ["A"], "R": ["C", "D"]},
        )
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0].input_name, "sheet_2")
        self.assertEqual(issues[0].column, "A")

    def test_163_excel_rename_source_is_checked_too(self):
        issues = find_schema_reference_issues(
            "excel_export",
            {"sheets": [{"input": "source", "sheet_name": "X", "selected_columns": ["A"], "rename_columns": {"Alt": "Neu"}}]},
            {"source": "T"},
            {"T": ["A"]},
        )
        self.assertEqual([item.column for item in issues], ["Alt"])

    def test_164_xml_automatic_columns_have_no_manual_path_references(self):
        issues = find_schema_reference_issues(
            "xml_read",
            {"discovered_xml_paths": ["root.id", "root.name"]}, {}, {},
        )
        self.assertEqual(issues, [])

    def test_165_multi_input_types_are_explicit(self):
        self.assertEqual(
            MULTI_INPUT_SCHEMA_TYPES,
            frozenset({"data_join", "multi_source_consolidate", "append_tables", "excel_export"}),
        )


if __name__ == "__main__":
    unittest.main()
