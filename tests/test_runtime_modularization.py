from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

import pandas as pd

from app.paths import AppPaths
from app.runner import CREATABLE_TASK_TYPES, ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import SEITENANZAHL
from app.tasks.csv_runtime import CsvTaskRuntimeMixin
from app.tasks.excel_input_runtime import ExcelInputTaskRuntimeMixin
from app.tasks.excel_runtime import ExcelTaskRuntimeMixin
from app.tasks.file_runtime import FileTaskRuntimeMixin
from app.tasks.mdb_runtime import MdbTaskRuntimeMixin
from app.tasks.pdf_runtime import PdfTaskRuntimeMixin
from app.tasks.xml_runtime import XmlTaskRuntimeMixin
from app.core.run_context import RunContextMixin
from app.core.run_logging import RunLoggingMixin
from app.core.output_planning import OutputPlanningMixin
from app.core.source_protection import SourceProtectionMixin
from app.tasks.join_runtime import JoinTaskRuntimeMixin
from app.tasks.append_runtime import AppendTaskRuntimeMixin
from app.tasks.consolidate_runtime import ConsolidateTaskRuntimeMixin
from app.tasks.registry import handler_name_for
from app.tasks.transform_runtime import TransformTaskRuntimeMixin
from app.tasks.calculation_runtime import CalculationTaskRuntimeMixin
from app.tasks.type_conversion_runtime import TypeConversionTaskRuntimeMixin
from app.tasks.replacement_runtime import ReplacementTaskRuntimeMixin
from app.tasks.row_transform_runtime import RowTransformTaskRuntimeMixin


class RuntimeModularizationTests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "modular", "name": "Modular", "steps": [], "options": {}}
        return temp, root, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="modular_run")

    def test_87_runtime_handlers_are_not_defined_directly_on_runner(self):
        for step_type in CREATABLE_TASK_TYPES:
            self.assertNotIn(handler_name_for(step_type), ScenarioRunner.__dict__)

    def test_88_runtime_mixins_own_expected_handler_groups(self):
        self.assertIn("_file_list", FileTaskRuntimeMixin.__dict__)
        self.assertIn("_pdf_page_count", PdfTaskRuntimeMixin.__dict__)
        self.assertIn("_xml_read", XmlTaskRuntimeMixin.__dict__)
        self.assertIn("_mdb_load", MdbTaskRuntimeMixin.__dict__)
        self.assertIn("_csv_merge", CsvTaskRuntimeMixin.__dict__)
        self.assertIn("_excel_load", ExcelInputTaskRuntimeMixin.__dict__)
        self.assertIn("_replace_column_values", ReplacementTaskRuntimeMixin.__dict__)
        self.assertIn("_deduplicate", RowTransformTaskRuntimeMixin.__dict__)
        self.assertIn("_data_join", JoinTaskRuntimeMixin.__dict__)
        self.assertIn("_append_tables", AppendTaskRuntimeMixin.__dict__)
        self.assertIn("_multi_source_consolidate", ConsolidateTaskRuntimeMixin.__dict__)
        self.assertIn("_convert_data_types", TypeConversionTaskRuntimeMixin.__dict__)
        self.assertIn("_calculated_or_conditional_columns", CalculationTaskRuntimeMixin.__dict__)
        self.assertIn("_transform_table_chunks", TransformTaskRuntimeMixin.__dict__)
        self.assertIn("_excel_export", ExcelTaskRuntimeMixin.__dict__)

    def test_89_file_list_runtime_reads_local_folder(self):
        temp, root, runner = self._runner()
        try:
            (root / "a.csv").write_text("A\n1\n", encoding="utf-8")
            (root / "b.txt").write_text("x", encoding="utf-8")
            ref = runner._file_list({"output": "files", "settings": {
                "source_directory": str(root), "recursive": False,
                "include_extensions": [".csv"], "exclude_extensions": [], "include_hidden_files": True,
            }})
            frame = runner._store().head(ref, 10)
            self.assertEqual(ref.row_count, 1)
            self.assertEqual(frame.iloc[0]["_Service.Dateiname"], "a.csv")
        finally:
            runner.close(); temp.cleanup()

    def test_90_zip_runtime_lists_archive_members(self):
        temp, root, runner = self._runner()
        try:
            archive = root / "sample.zip"
            with zipfile.ZipFile(archive, "w") as handle:
                handle.writestr("folder/a.txt", "a")
                handle.writestr("b.csv", "x")
            ref = runner._zip_content({"output": "zip", "settings": {"source_directory": str(root), "recursive": False}})
            frame = runner._store().head(ref, 10)
            self.assertEqual(ref.row_count, 2)
            self.assertEqual(set(frame["_Service.Dateiname im Archiv"]), {"a.txt", "b.csv"})
        finally:
            runner.close(); temp.cleanup()

    def test_91_transform_runtime_filter_sort_deduplicate_chain(self):
        temp, root, runner = self._runner()
        try:
            ref = runner._persist_tabular_value(pd.DataFrame({"ID": [2, 1, 1], "Status": ["B", "A", "A"]}), "src")
            runner.values["src"] = ref
            filtered = runner._filter_rows({"inputs": {"source": "src"}, "settings": {
                "logic": "and", "keep_matches": True, "case_sensitive": False,
                "conditions": [{"column": "Status", "operator": "equals", "value": "A"}],
            }})
            runner.values["filtered"] = filtered
            sorted_ref = runner._sort_rows({"inputs": {"source": "filtered"}, "settings": {
                "columns": [{"column": "ID", "ascending": True}], "na_position": "last", "case_sensitive": False,
            }})
            runner.values["sorted"] = sorted_ref
            deduped = runner._deduplicate({"inputs": {"source": "sorted"}, "settings": {
                "deduplication": {"enabled": True, "columns": ["ID"], "keep": "first", "trim_strings": False,
                                  "case_sensitive": True, "empty_values_as_duplicates": True, "removed_output": ""},
            }}).value
            frame = runner._store().head(deduped, 10)
            self.assertEqual(frame.to_dict("records"), [{"ID": 1, "Status": "A"}])
        finally:
            runner.close(); temp.cleanup()


    def test_91b_filter_rows_supports_character_count_operators(self):
        temp, root, runner = self._runner()
        try:
            ref = runner._persist_tabular_value(
                pd.DataFrame({"Code": ["AB", "ABCDE", "123456", ""]}), "length_src"
            )
            runner.values["length_src"] = ref
            filtered = runner._filter_rows({
                "inputs": {"source": "length_src"},
                "output": "length_filtered",
                "settings": {
                    "logic": "and",
                    "keep_matches": True,
                    "case_sensitive": False,
                    "conditions": [{"column": "Code", "operator": "length_greater_equal", "value": 5}],
                },
            })
            self.assertEqual(runner._store().head(filtered, 10)["Code"].tolist(), ["ABCDE", "123456"])
        finally:
            runner.close(); temp.cleanup()

    def test_91c_sort_rows_places_blank_values_last_or_first(self):
        temp, root, runner = self._runner()
        try:
            ref = runner._persist_tabular_value(
                pd.DataFrame({"Code": ["", "B", None, "   ", "A", "C"]}), "sort_blank_src"
            )
            runner.values["sort_blank_src"] = ref

            sorted_last = runner._sort_rows({
                "inputs": {"source": "sort_blank_src"},
                "output": "sort_blank_last",
                "settings": {
                    "columns": [{"column": "Code", "ascending": True}],
                    "na_position": "last",
                    "case_sensitive": False,
                },
            })
            values_last = runner._store().head(sorted_last, 10)["Code"].tolist()
            self.assertEqual(values_last[:3], ["A", "B", "C"])
            self.assertTrue(all(pd.isna(value) or str(value).strip() == "" for value in values_last[3:]))

            sorted_first = runner._sort_rows({
                "inputs": {"source": "sort_blank_src"},
                "output": "sort_blank_first",
                "settings": {
                    "columns": [{"column": "Code", "ascending": False}],
                    "na_position": "first",
                    "case_sensitive": False,
                },
            })
            values_first = runner._store().head(sorted_first, 10)["Code"].tolist()
            self.assertTrue(all(pd.isna(value) or str(value).strip() == "" for value in values_first[:3]))
            self.assertEqual(values_first[3:], ["C", "B", "A"])
        finally:
            runner.close(); temp.cleanup()

    def test_92_join_runtime_combines_left_and_right_tables(self):
        temp, root, runner = self._runner()
        try:
            left = runner._persist_tabular_value(pd.DataFrame({"ID": [1, 2], "Name": ["A", "B"]}), "left")
            right = runner._persist_tabular_value(pd.DataFrame({"ID": [1, 3], "Value": [10, 30]}), "right")
            runner.values.update({"left_ref": left, "right_ref": right})
            outcome = runner._data_join({"inputs": {"left": "left_ref", "right": "right_ref"}, "settings": {
                "join_type": "left", "keys": [{"left_column": "ID", "right_column": "ID", "left_transformations": [], "right_transformations": []}],
                "left_columns": ["ID", "Name"], "right_columns": ["Value"], "right_suffix": "_right",
                "name_conflict_action": "suffix", "multiple_matches": "expand", "unmatched_output": "", "right_unmatched_output": "",
            }})
            frame = runner._store().head(outcome.value, 10)
            self.assertEqual(list(frame.columns), ["ID", "Name", "Value"])
            self.assertEqual(frame.iloc[0]["Value"], 10)
            self.assertTrue(pd.isna(frame.iloc[1]["Value"]))
        finally:
            runner.close(); temp.cleanup()

    def test_93_append_runtime_unions_flexible_schemas(self):
        temp, root, runner = self._runner()
        try:
            a = runner._persist_tabular_value(pd.DataFrame({"ID": [1], "A": ["x"]}), "a")
            b = runner._persist_tabular_value(pd.DataFrame({"ID": [2], "B": ["y"]}), "b")
            runner.values.update({"a_ref": a, "b_ref": b})
            outcome = runner._append_tables({"inputs": {"source_1": "a_ref", "source_2": "b_ref"}, "settings": {
                "column_structure_mode": "flexible", "add_source_table_column": False, "empty_table_action": "skip",
            }})
            frame = runner._store().head(outcome.value, 10)
            self.assertEqual(list(frame.columns), ["ID", "A", "B"])
            self.assertEqual(len(frame), 2)
            self.assertEqual(frame.iloc[0]["A"], "x")
            self.assertEqual(frame.iloc[1]["B"], "y")
        finally:
            runner.close(); temp.cleanup()

    def test_94_consolidation_runtime_merges_values_by_key(self):
        temp, root, runner = self._runner()
        try:
            a = runner._persist_tabular_value(pd.DataFrame({"ID": [1, 2], "Name": ["Alpha", "Beta"]}), "a")
            b = runner._persist_tabular_value(pd.DataFrame({"ID": [1, 3], "Code": ["X", "Z"]}), "b")
            runner.values.update({"a_ref": a, "b_ref": b})
            outcome = runner._multi_source_consolidate({"inputs": {"source_1": "a_ref", "source_2": "b_ref"}, "settings": {
                "keys": [{"source_1": "ID", "source_2": "ID"}], "key_transformation": "trim",
                "value_conflict": "first", "separator_mode": "linebreak", "custom_separator": "; ",
                "key_scope": "all", "duplicate_key_action": "error", "add_source_proof_column": False,
            }})
            frame = runner._store().head(outcome.value, 10)
            row = frame.loc[frame["ID"] == 1].iloc[0]
            self.assertEqual(row["Name"], "Alpha")
            self.assertEqual(row["Code"], "X")
        finally:
            runner.close(); temp.cleanup()

    def test_95_specialized_file_handlers_are_not_in_generic_file_runtime(self):
        self.assertNotIn("_pdf_page_count", FileTaskRuntimeMixin.__dict__)
        self.assertNotIn("_xml_read", FileTaskRuntimeMixin.__dict__)
        self.assertNotIn("_mdb_load", FileTaskRuntimeMixin.__dict__)
        self.assertIn("_zip_content", FileTaskRuntimeMixin.__dict__)

    def test_96_infrastructure_methods_are_outside_runner(self):
        for name in (
            "_init_table_store", "_register_source_file", "_assert_output_is_not_source",
            "_plan_and_reserve_outputs", "_log", "_warn", "_write_error_report",
        ):
            self.assertNotIn(name, ScenarioRunner.__dict__)
        self.assertIn("_init_table_store", RunContextMixin.__dict__)
        self.assertIn("_register_source_file", SourceProtectionMixin.__dict__)
        self.assertIn("_plan_and_reserve_outputs", OutputPlanningMixin.__dict__)
        self.assertIn("_log", RunLoggingMixin.__dict__)

    def test_97_task_registry_separates_pdf_xml_and_mdb_groups(self):
        from app.tasks.registry import TASK_GROUPS
        self.assertEqual(TASK_GROUPS["pdf"], {"pdf_page_count": "_pdf_page_count", "pdf_barcode_scan": "_pdf_barcode_scan"})
        self.assertEqual(TASK_GROUPS["xml"], {"xml_read": "_xml_read"})
        self.assertEqual(TASK_GROUPS["mdb"], {"mdb_load": "_mdb_load"})
        self.assertNotIn("pdf_page_count", TASK_GROUPS["file"])

    def test_98_source_overwrite_protection_retains_imported_path_after_change(self):
        temp, root, runner = self._runner()
        try:
            source = root / "source.csv"
            source.write_text("A\n1\n", encoding="utf-8")
            runner._register_source_file(source)
            source.write_text("A\n12345\n", encoding="utf-8")
            # The imported data owns its snapshot; later source changes do not
            # trigger another input pass. The original path stays protected.
            with self.assertRaises(PermissionError):
                runner._assert_output_is_not_source(source)
            runner._assert_output_is_not_source(root / "new_result.xlsx")
        finally:
            runner.close(); temp.cleanup()

    def test_99_xml_runtime_reads_auto_generated_columns(self):
        temp, root, runner = self._runner()
        try:
            xml = root / "sample.xml"
            xml.write_text("<root><name>Alpha</name><value>42</value></root>", encoding="utf-8")
            outcome = runner._xml_read({"output": "xml", "settings": {
                "source_directory": str(root), "recursive": False, "structure_mode": "strict",
                "multiple_mode": "separate", "prefix_to_remove": "root",
            }})
            frame = runner._store().head(outcome.value, 10)
            self.assertEqual(frame.iloc[0]["name"], "Alpha")
            self.assertEqual(frame.iloc[0]["value"], "42")
        finally:
            runner.close(); temp.cleanup()

    def test_100_pdf_runtime_reads_generated_pdf(self):
        from pypdf import PdfWriter
        temp, root, runner = self._runner()
        try:
            pdf = root / "sample.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=72, height=72)
            with pdf.open("wb") as handle:
                writer.write(handle)
            ref = runner._pdf_page_count({"output": "pdf", "settings": {
                "source_directory": str(root), "recursive": False,
            }})
            frame = runner._store().head(ref, 10)
            self.assertEqual(ref.row_count, 1)
            self.assertEqual(int(frame.iloc[0][SEITENANZAHL]), 1)
        finally:
            runner.close(); temp.cleanup()

    def test_101_run_logging_writes_execution_log(self):
        temp, root, runner = self._runner()
        try:
            runner._init_table_store()
            runner._log("Architekturtest")
            content = runner.execution_log_path.read_text(encoding="utf-8")
            self.assertIn("Architekturtest", content)
        finally:
            runner.close(); temp.cleanup()

    def test_102_runner_is_kept_below_orchestration_size_guard(self):
        runner_path = Path(__file__).resolve().parents[1] / "app" / "runner.py"
        self.assertLessEqual(len(runner_path.read_text(encoding="utf-8").splitlines()), 600)

    def test_103_excel_input_is_separated_from_csv_runtime(self):
        self.assertNotIn("_excel_load", CsvTaskRuntimeMixin.__dict__)
        self.assertIn("_excel_load", ExcelInputTaskRuntimeMixin.__dict__)

    def test_104_transform_handlers_are_separated_from_chunk_base(self):
        for name in ("_calculated_or_conditional_columns", "_convert_data_types", "_replace_column_values", "_filter_rows", "_sort_rows", "_deduplicate"):
            self.assertNotIn(name, TransformTaskRuntimeMixin.__dict__)
        self.assertIn("_transform_table_chunks", TransformTaskRuntimeMixin.__dict__)

    def test_105_join_append_and_consolidation_are_separate_runtimes(self):
        self.assertIn("_data_join", JoinTaskRuntimeMixin.__dict__)
        self.assertNotIn("_append_tables", JoinTaskRuntimeMixin.__dict__)
        self.assertNotIn("_multi_source_consolidate", JoinTaskRuntimeMixin.__dict__)
        self.assertIn("_append_tables", AppendTaskRuntimeMixin.__dict__)
        self.assertIn("_multi_source_consolidate", ConsolidateTaskRuntimeMixin.__dict__)

    def test_106_registry_has_explicit_runtime_groups(self):
        from app.tasks.registry import TASK_GROUPS
        expected = {"file", "pdf", "ocr", "xml", "mdb", "csv", "excel_input", "calculation", "column_concat", "text_extraction", "type_conversion", "replacement", "row_transform", "data_audit", "join", "append", "consolidate", "excel_output", "csv_row_output", "table_processing"}
        self.assertEqual(set(TASK_GROUPS), expected)
        self.assertEqual(TASK_GROUPS["text_extraction"], {"extract_text_parts": "_extract_text_parts"})
        self.assertEqual(handler_name_for("extract_text_parts"), "_extract_text_parts")
        self.assertEqual(handler_name_for("ocr_text_search"), "_ocr_text_search")
        self.assertEqual(handler_name_for("table_group"), "_table_group")
        self.assertEqual(handler_name_for("csv_table_export"), "_csv_table_export")

    def test_107_excel_input_runtime_reads_generated_workbook(self):
        from app.excel_compat import import_openpyxl
        temp, root, runner = self._runner()
        try:
            book = root / "source.xlsx"
            workbook = import_openpyxl().Workbook()
            worksheet = workbook.active
            worksheet.title = "Daten"
            worksheet.append(["Code", "Wert"])
            worksheet.append(["001", 10])
            workbook.save(book)
            workbook.close()
            ref = runner._excel_load({"output": "excel", "inputs": {}, "settings": {
                "file": str(book), "sheet": "Daten", "all_sheets": False,
                "header_mode": "first_row", "selected_columns": ["Code", "Wert"],
            }})
            from app.provenance import drop_internal_provenance
            frame = drop_internal_provenance(runner._store().head(ref, 10))
            self.assertEqual(frame.to_dict("records"), [{"Code": "001", "Wert": "10"}])
        finally:
            runner.close(); temp.cleanup()

    def test_108_calculation_runtime_creates_column(self):
        temp, root, runner = self._runner()
        try:
            source = runner._persist_tabular_value(pd.DataFrame({"A": [2, 3]}), "src")
            runner.values["src"] = source
            ref = runner._calculated_or_conditional_columns({"output": "calc", "inputs": {"source": "src"}, "settings": {
                "calculations": [{"name": "B", "rows": [
                    {"kind": "column", "column": "A", "operation": "mul"},
                    {"kind": "constant", "value": "2", "operation": ""},
                ]}]
            }})
            frame = runner._store().head(ref, 10)
            self.assertEqual(frame["B"].tolist(), [4.0, 6.0])
        finally:
            runner.close(); temp.cleanup()

    def test_109_task_runtime_modules_stay_below_monolith_guard(self):
        task_dir = Path(__file__).resolve().parents[1] / "app" / "tasks"
        runtime_files = list(task_dir.glob("*_runtime.py"))
        self.assertTrue(runtime_files)
        oversized = {path.name: len(path.read_text(encoding="utf-8").splitlines()) for path in runtime_files if len(path.read_text(encoding="utf-8").splitlines()) > 600}
        self.assertEqual(oversized, {})

    def test_110_runner_is_below_500_lines_after_infrastructure_split(self):
        runner_path = Path(__file__).resolve().parents[1] / "app" / "runner.py"
        self.assertLessEqual(len(runner_path.read_text(encoding="utf-8").splitlines()), 500)


if __name__ == "__main__":
    unittest.main()
