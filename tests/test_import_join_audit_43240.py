from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository
from app.system_columns import QUELLBLATT, QUELLDATEI, QUELLPFAD, QUELLTABELLE, service_column_name


class ImportJoinAudit43240Tests(unittest.TestCase):
    def _runner(self):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
        paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        scenario = {"id": "import_join_audit", "name": "Import Join Audit", "steps": [], "options": {}}
        return temp, root, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="import_join_audit")

    @staticmethod
    def _put(runner: ScenarioRunner, name: str, frame: pd.DataFrame):
        ref = runner._persist_tabular_value(frame, name)
        runner.values[name] = ref
        return ref

    def _join(self, runner: ScenarioRunner, *, settings: dict, left="L", right="R", output="J"):
        base = {
            "join_type": "inner",
            "keys": [{"left_column": "K", "right_column": "K", "left_transformations": [], "right_transformations": []}],
            "left_columns_mode": "all", "left_columns": [],
            "right_columns_mode": "all", "right_columns": [],
            "right_suffix": "_right", "name_conflict_action": "suffix",
            "multiple_matches": "expand", "unmatched_output": "", "right_unmatched_output": "",
        }
        base.update(settings)
        return runner._data_join({"type": "data_join", "inputs": {"left": left, "right": right}, "output": output, "settings": base})

    def _consolidate(self, runner: ScenarioRunner, settings: dict, inputs=None, output="C"):
        base = {
            "keys": [{"source_1": "K", "source_2": "K"}],
            "key_transformation": "trim", "value_conflict": "first",
            "separator_mode": "linebreak", "custom_separator": "; ",
            "key_scope": "all", "duplicate_key_action": "error", "add_source_proof_column": False,
        }
        base.update(settings)
        return runner._multi_source_consolidate({
            "type": "multi_source_consolidate",
            "inputs": inputs or {"source_1": "A", "source_2": "B"},
            "output": output,
            "settings": base,
        })

    def test_csv_single_import_all_delimiters_encodings_headers_quotes_and_metadata(self):
        encodings = {
            "utf-8-sig": "München", "utf-8": "München", "cp1252": "München",
            "cp1251": "Москва", "latin-1": "München",
        }
        for encoding, text in encodings.items():
            temp, root, runner = self._runner()
            try:
                source = root / "enc.csv"
                source.write_bytes(f"ID;Text\n1;{text}\n".encode(encoding))
                settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
                settings["csv_format_mode"] = "manual"
                settings.update({"file": str(source), "encoding": encoding, "delimiter": ";", "header_mode": "first_row"})
                result = drop_internal_provenance(runner._csv_load({"inputs": {}, "output": "csv", "settings": settings}).head(5))
                self.assertEqual(result.iloc[0]["Text"], text)
            finally:
                runner.close(); temp.cleanup()

        for delimiter in (";", ",", "\t", "|", "~"):
            temp, root, runner = self._runner()
            try:
                source = root / "delimiter.csv"
                source.write_text(f"ID{delimiter}Text\n1{delimiter}Alpha\n", encoding="utf-8")
                settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
                settings["csv_format_mode"] = "manual"
                settings.update({"file": str(source), "delimiter": delimiter, "header_mode": "first_row"})
                result = drop_internal_provenance(runner._csv_load({"inputs": {}, "output": "csv", "settings": settings}).head(5))
                self.assertEqual(list(result.columns), ["ID", "Text"])
                self.assertEqual(result.iloc[0].tolist(), ["1", "Alpha"])
            finally:
                runner.close(); temp.cleanup()

        for quote, quoted in (("\"", '"A;B"'), ("'", "'A;B'")):
            temp, root, runner = self._runner()
            try:
                source = root / "quote.csv"
                source.write_text(f"ID;Text\n1;{quoted}\n", encoding="utf-8")
                settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
                settings["csv_format_mode"] = "manual"
                settings.update({"file": str(source), "delimiter": ";", "quote_character": quote, "header_mode": "first_row"})
                result = drop_internal_provenance(runner._csv_load({"inputs": {}, "output": "csv", "settings": settings}).head(5))
                self.assertEqual(result.iloc[0]["Text"], "A;B")
            finally:
                runner.close(); temp.cleanup()

        temp, root, runner = self._runner()
        try:
            source = root / "no_header.csv"
            source.write_text("1;Alpha\n2;Beta\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            settings["csv_format_mode"] = "manual"
            settings.update({
                "file": str(source), "delimiter": ";", "header_mode": "no_header",
                "custom_columns": ["ID", "Text"], "add_source_file_column": True, "add_source_path_column": True,
            })
            result = drop_internal_provenance(runner._csv_load({"inputs": {}, "output": "csv", "settings": settings}).head(5))
            self.assertEqual(list(result.columns), ["ID", "Text", QUELLDATEI, QUELLPFAD])
            self.assertEqual(result[QUELLDATEI].unique().tolist(), ["no_header.csv"])
            self.assertEqual(result[QUELLPFAD].unique().tolist(), [str(source.resolve())])
        finally:
            runner.close(); temp.cleanup()

        temp, root, runner = self._runner()
        try:
            source = root / "auto_header.csv"
            source.write_text("1;Alpha\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            settings["csv_format_mode"] = "manual"
            settings.update({"file": str(source), "delimiter": ";", "header_mode": "no_header", "custom_columns": []})
            result = drop_internal_provenance(runner._csv_load({"inputs": {}, "output": "csv", "settings": settings}).head(5))
            self.assertEqual(list(result.columns), ["Spalte_1", "Spalte_2"])
        finally:
            runner.close(); temp.cleanup()

    def test_csv_sep_directive_blank_lines_and_strict_width(self):
        temp, root, runner = self._runner()
        try:
            source = root / "sep.csv"
            source.write_text("\nsep=,\nID,Text\n1,Alpha\n\n2,Beta\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            settings["csv_format_mode"] = "automatic"
            settings.update({"file": str(source), "delimiter": ";", "header_mode": "first_row"})
            result = drop_internal_provenance(runner._csv_load({"inputs": {}, "output": "csv", "settings": settings}).head(10))
            self.assertEqual(result[["ID", "Text"]].values.tolist(), [["1", "Alpha"], ["2", "Beta"]])
        finally:
            runner.close(); temp.cleanup()

        temp, root, runner = self._runner()
        try:
            source = root / "bad.csv"
            source.write_text("A;B\n1;2;3\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
            settings["csv_format_mode"] = "manual"
            settings.update({"file": str(source), "delimiter": ";", "header_mode": "first_row"})
            with self.assertRaisesRegex(ValueError, "Gefundene Felder: 3"):
                runner._csv_load({"inputs": {}, "output": "csv", "settings": settings})
        finally:
            runner.close(); temp.cleanup()

    def test_csv_merge_flexible_case_insensitive_new_columns_and_missing_value_modes(self):
        for mode, expected in (("empty", ""), ("kein_wert", "kein Wert"), ("unbekannt", "unbekannt"), ("custom", "N/A")):
            temp, root, runner = self._runner()
            try:
                folder = root / "csv"; folder.mkdir()
                (folder / "a.csv").write_text("ID;Name;Code\n1;A;X\n", encoding="utf-8")
                (folder / "b.csv").write_text("id;NAME;Extra\n2;B;Y\n", encoding="utf-8")
                settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
                settings["csv_format_mode"] = "manual"
                settings.update({
                    "source_directory": str(folder), "header_mode": "each_file", "column_structure_mode": "flexible",
                    "column_name_comparison": "insensitive", "selected_columns": ["ID", "Name", "Code"],
                    "discovered_columns": ["ID", "Name", "Code"], "missing_column_action": "fill",
                    "missing_value_mode": mode, "missing_value_custom": "N/A", "include_new_columns": True,
                })
                result = drop_internal_provenance(runner._csv_merge({"inputs": {}, "output": "merged", "settings": settings}).head(10))
                self.assertEqual(list(result.columns), ["ID", "Name", "Code", "Extra"])
                self.assertEqual(result.iloc[1]["Code"], expected)
                self.assertEqual(result.iloc[1]["Extra"], "Y")
            finally:
                runner.close(); temp.cleanup()

    def test_csv_merge_missing_column_error_skip_and_no_header(self):
        temp, root, runner = self._runner()
        try:
            folder = root / "csv"; folder.mkdir()
            (folder / "a.csv").write_text("ID;Name\n1;A\n", encoding="utf-8")
            (folder / "b.csv").write_text("ID\n2\n", encoding="utf-8")
            base = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
            base["csv_format_mode"] = "manual"
            base.update({"source_directory": str(folder), "selected_columns": ["ID", "Name"], "discovered_columns": ["ID", "Name"]})
            with self.assertRaises(KeyError):
                runner._csv_merge({"inputs": {}, "output": "err", "settings": {**base, "missing_column_action": "error"}})
        finally:
            runner.close(); temp.cleanup()

        temp, root, runner = self._runner()
        try:
            folder = root / "csv"; folder.mkdir()
            (folder / "a.csv").write_text("ID;Name\n1;A\n", encoding="utf-8")
            (folder / "b.csv").write_text("ID\n2\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
            settings["csv_format_mode"] = "manual"
            settings.update({"source_directory": str(folder), "selected_columns": ["ID", "Name"], "discovered_columns": ["ID", "Name"], "missing_column_action": "skip"})
            result = drop_internal_provenance(runner._csv_merge({"inputs": {}, "output": "skip", "settings": settings}).head(10))
            self.assertEqual(result.values.tolist(), [["1", "A"]])
            self.assertTrue(any("übersprungen" in warning for warning in runner.warnings))
        finally:
            runner.close(); temp.cleanup()

        temp, root, runner = self._runner()
        try:
            folder = root / "csv"; folder.mkdir()
            (folder / "a.csv").write_text("1;A\n", encoding="utf-8")
            (folder / "b.csv").write_text("2;B\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
            settings["csv_format_mode"] = "manual"
            settings.update({"source_directory": str(folder), "header_mode": "no_header", "custom_columns": ["ID", "Name"]})
            result = drop_internal_provenance(runner._csv_merge({"inputs": {}, "output": "noheader", "settings": settings}).head(10))
            self.assertEqual(result[["ID", "Name"]].values.tolist(), [["1", "A"], ["2", "B"]])
        finally:
            runner.close(); temp.cleanup()


    def test_csv_merge_strict_and_exact_name_comparison(self):
        temp, root, runner = self._runner()
        try:
            folder = root / "csv"; folder.mkdir()
            (folder / "a.csv").write_text("ID;Name\n1;A\n", encoding="utf-8")
            (folder / "b.csv").write_text("id;Name\n2;B\n", encoding="utf-8")
            settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
            settings["csv_format_mode"] = "manual"
            settings.update({
                "source_directory": str(folder), "column_structure_mode": "strict",
                "column_name_comparison": "exact", "selected_columns": [],
            })
            result = drop_internal_provenance(runner._csv_merge({"inputs": {}, "output": "strict_exact", "settings": settings}).head(10))
            self.assertEqual(list(result.columns), ["ID", "Name", "id"])
            self.assertEqual(result.iloc[0]["ID"], "1")
            self.assertEqual(result.iloc[1]["id"], "2")
        finally:
            runner.close(); temp.cleanup()

    def test_excel_import_single_all_sheets_strict_flexible_no_header_and_metadata(self):
        temp, root, runner = self._runner()
        try:
            source = root / "book.xlsx"
            wb = import_openpyxl().Workbook()
            ws = wb.active; ws.title = "A"; ws.append(["ID", "Name"]); ws.append([1, "Alpha"])
            ws2 = wb.create_sheet("B"); ws2.append(["ID", "Extra"]); ws2.append([2, "Beta"])
            wb.save(source); wb.close()

            single = copy.deepcopy(STEP_TEMPLATES["excel_load"])
            single.update({"file": str(source), "sheet": "A", "all_sheets": False, "header_mode": "first_row", "add_source_file_column": True, "add_source_path_column": True, "add_source_sheet_column": True})
            result = drop_internal_provenance(runner._excel_load({"inputs": {}, "output": "single", "settings": single}).head(10))
            self.assertEqual(result.iloc[0]["ID"], "1")
            self.assertEqual(result.iloc[0][QUELLBLATT], "A")
            self.assertEqual(result.iloc[0][QUELLDATEI], "book.xlsx")
            self.assertEqual(result.iloc[0][QUELLPFAD], str(source.resolve()))

            strict = copy.deepcopy(STEP_TEMPLATES["excel_load"])
            strict.update({"file": str(source), "all_sheets": True, "all_sheets_structure_mode": "strict", "header_mode": "first_row"})
            with self.assertRaisesRegex(ValueError, "abweichende Spaltenstruktur"):
                runner._excel_load({"inputs": {}, "output": "strict", "settings": strict})

            flexible = copy.deepcopy(strict); flexible["all_sheets_structure_mode"] = "flexible"
            result = drop_internal_provenance(runner._excel_load({"inputs": {}, "output": "flex", "settings": flexible}).head(10))
            self.assertEqual(list(result.columns), ["ID", "Name", "Extra", QUELLBLATT])
            self.assertEqual(result["ID"].tolist(), ["1", "2"])
        finally:
            runner.close(); temp.cleanup()

        temp, root, runner = self._runner()
        try:
            source = root / "no_header.xlsx"
            wb = import_openpyxl().Workbook(); ws = wb.active; ws.append([1, "A"]); ws.append([2, "B"]); wb.save(source); wb.close()
            settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
            settings.update({"file": str(source), "header_mode": "no_header", "custom_columns": ["ID", "Name"]})
            result = drop_internal_provenance(runner._excel_load({"inputs": {}, "output": "excel", "settings": settings}).head(10))
            self.assertEqual(result[["ID", "Name"]].values.tolist(), [["1", "A"], ["2", "B"]])
        finally:
            runner.close(); temp.cleanup()

    def test_mdb_import_selection_metadata_and_empty_table_through_reader_contract(self):
        temp, root, runner = self._runner()
        try:
            source = root / "sample.mdb"; source.write_bytes(b"fake-mdb")

            def fake_chunks(*_args, **kwargs):
                cols = kwargs.get("selected_columns") or ["ID", "Name", "Ignored"]
                frame = pd.DataFrame({"ID": [1, 2], "Name": ["A", "B"], "Ignored": ["x", "y"]})[cols]
                frame.attrs["mdb_all_non_empty_counts"] = {column: int(frame[column].notna().sum()) for column in frame.columns}
                frame.attrs["mdb_decoded_columns"] = list(frame.columns)
                yield frame

            settings = copy.deepcopy(STEP_TEMPLATES["mdb_load"])
            settings.update({
                "file": str(source), "table": "T", "selected_columns": ["ID", "Name"], "discovered_columns": ["ID", "Name", "Ignored"],
                "add_source_file_column": True, "add_source_path_column": True, "add_source_table_column": True,
            })
            with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=fake_chunks):
                result = drop_internal_provenance(runner._mdb_load({"inputs": {}, "output": "mdb", "settings": settings}).head(10))
            self.assertEqual(list(result.columns), ["ID", "Name", QUELLDATEI, QUELLPFAD, QUELLTABELLE])
            self.assertEqual(result[QUELLTABELLE].unique().tolist(), ["T"])
        finally:
            runner.close(); temp.cleanup()

    def test_data_join_all_key_transformations_include_unicode_and_zero_key(self):
        cases = [
            ("", "A", "A"), ("to_string", 1, "1"), ("trim", " A ", "A"),
            ("uppercase", "ä", "Ä"), ("lowercase", "Ä", "ä"),
            ("remove_leading_zeros", "000", "0"), ("remove_leading_zeros", "001", "1"),
            ("digits_only", "AB-0012", "0012"),
        ]
        for transformation, left_value, right_value in cases:
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "L", pd.DataFrame({"K": [left_value], "Left": ["L"]}))
                self._put(runner, "R", pd.DataFrame({"K": [right_value], "Right": ["R"]}))
                result = self._join(runner, settings={"keys": [{
                    "left_column": "K", "right_column": "K",
                    "left_transformations": [transformation] if transformation else [],
                    "right_transformations": [transformation] if transformation else [],
                }]}).value
                self.assertEqual(result.row_count, 1, transformation)
            finally:
                runner.close(); temp.cleanup()

    def test_data_join_four_join_types_multiple_keys_blank_keys_and_column_modes(self):
        expected_rows = {"left": 2, "inner": 1, "right": 2, "outer": 3}
        for join_type, count in expected_rows.items():
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "L", pd.DataFrame({"K": [1, 2], "Name": ["A", "B"]}))
                self._put(runner, "R", pd.DataFrame({"K": [2, 3], "Value": [20, 30]}))
                result = self._join(runner, settings={"join_type": join_type}).value
                self.assertEqual(result.row_count, count)
            finally:
                runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "L", pd.DataFrame({"K": [1, 1, None, ""], "Region": ["DE", "FR", "DE", "DE"], "Name": ["A", "B", "C", "D"]}))
            self._put(runner, "R", pd.DataFrame({"K": [1, 1, None, ""], "Region": ["DE", "US", "DE", "DE"], "Value": [10, 20, 30, 40]}))
            result = self._join(runner, settings={
                "keys": [
                    {"left_column": "K", "right_column": "K", "left_transformations": [], "right_transformations": []},
                    {"left_column": "Region", "right_column": "Region", "left_transformations": [], "right_transformations": []},
                ],
                "left_columns_mode": "selected", "left_columns": ["Name"],
                "right_columns_mode": "selected", "right_columns": ["Value"],
            }).value.head(10)
            self.assertEqual(result.values.tolist(), [["A", 10]])
        finally:
            runner.close(); temp.cleanup()

    def test_data_join_multiple_matches_conflicts_and_unmatched_outputs(self):
        for mode, expected in (("expand", ["first", "last"]), ("first", ["first"]), ("last", ["last"])):
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "L", pd.DataFrame({"K": [1]}))
                self._put(runner, "R", pd.DataFrame({"K": [1, 1], "Value": ["first", "last"]}))
                result = self._join(runner, settings={"multiple_matches": mode, "right_columns_mode": "selected", "right_columns": ["Value"]}).value.head(10)
                self.assertEqual(result["Value"].tolist(), expected)
            finally:
                runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "L", pd.DataFrame({"K": [1]})); self._put(runner, "R", pd.DataFrame({"K": [1, 1]}))
            with self.assertRaisesRegex(ValueError, "Doppelte Schlüssel"):
                self._join(runner, settings={"multiple_matches": "error"})
        finally:
            runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "L", pd.DataFrame({"K": [1, 2], "K_right": ["occupied", "occupied2"]}))
            self._put(runner, "R", pd.DataFrame({"K": [2, 3]}))
            outcome = self._join(runner, settings={"join_type": "outer", "unmatched_output": "UL", "right_unmatched_output": "UR"})
            self.assertEqual(list(outcome.value.columns), ["K", "K_right", "K_right_2"])
            self.assertEqual(outcome.extras["UL"].head(10)["K"].tolist(), [1])
            self.assertEqual(outcome.extras["UR"].head(10)["K"].tolist(), [3])
        finally:
            runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "L", pd.DataFrame({"K": [1]})); self._put(runner, "R", pd.DataFrame({"K": [1]}))
            with self.assertRaisesRegex(ValueError, "Gleiche Spaltennamen"):
                self._join(runner, settings={"name_conflict_action": "error"})
        finally:
            runner.close(); temp.cleanup()


    def test_real_csv_and_excel_import_feed_join_by_normalized_key(self):
        temp, root, runner = self._runner()
        try:
            csv_path = root / "left.csv"
            csv_path.write_text("ID;Name\n001;Alpha\n002;Beta\n000;Zero\n", encoding="utf-8")
            xlsx_path = root / "right.xlsx"
            wb = import_openpyxl().Workbook(); ws = wb.active; ws.title = "Data"
            ws.append(["ID", "Value"]); ws.append([1, 10]); ws.append([2, 20]); ws.append([0, 99]); wb.save(xlsx_path); wb.close()

            csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])

            csv_settings["csv_format_mode"] = "manual"
            csv_settings.update({"file": str(csv_path), "delimiter": ";", "header_mode": "first_row"})
            excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
            excel_settings.update({"file": str(xlsx_path), "sheet": "Data", "all_sheets": False, "header_mode": "first_row"})
            left = runner._csv_load({"inputs": {}, "output": "left_import", "settings": csv_settings})
            right = runner._excel_load({"inputs": {}, "output": "right_import", "settings": excel_settings})
            runner.values.update({"L": left, "R": right})
            outcome = self._join(runner, settings={
                "join_type": "left",
                "keys": [{
                    "left_column": "ID", "right_column": "ID",
                    "left_transformations": ["remove_leading_zeros"],
                    "right_transformations": ["remove_leading_zeros"],
                }],
                "right_columns_mode": "selected", "right_columns": ["Value"],
            })
            result = outcome.value.head(10)
            self.assertEqual(result[["ID", "Name", "Value"]].values.tolist(), [
                ["001", "Alpha", "10"], ["002", "Beta", "20"], ["000", "Zero", "99"],
            ])
            self.assertEqual(outcome.message, "Übereinstimmung: 100.00%")
        finally:
            runner.close(); temp.cleanup()

    def test_consolidation_all_key_transformations(self):
        cases = [
            ("", "A", "A"), ("to_string", 1, "1"), ("trim", " A ", "A"),
            ("uppercase", "ä", "Ä"), ("lowercase", "Ä", "ä"),
            ("remove_leading_zeros", "000", "0"), ("digits_only", "AB-12", "12"),
        ]
        for transformation, a_key, b_key in cases:
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "A", pd.DataFrame({"K": [a_key], "A": ["x"]}))
                self._put(runner, "B", pd.DataFrame({"K": [b_key], "B": ["y"]}))
                result = self._consolidate(runner, {"key_transformation": transformation}).value
                self.assertEqual(result.row_count, 1, transformation)
            finally:
                runner.close(); temp.cleanup()

    def test_consolidation_value_conflicts_separators_scope_duplicates_proof_and_missing_keys(self):
        for mode, expected in (("first", "A"), ("last", "B")):
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "A", pd.DataFrame({"K": [1], "Value": ["A"]}))
                self._put(runner, "B", pd.DataFrame({"K": [1], "Value": ["B"]}))
                result = self._consolidate(runner, {"value_conflict": mode}).value.head(10)
                self.assertEqual(result.iloc[0]["Value"], expected)
            finally:
                runner.close(); temp.cleanup()

        separators = {"linebreak": "A\nB", "semicolon": "A; B", "comma": "A, B", "pipe": "A | B", "custom": "A/B"}
        for separator_mode, expected in separators.items():
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "A", pd.DataFrame({"K": [1], "Value": ["A"]}))
                self._put(runner, "B", pd.DataFrame({"K": [1], "Value": ["B"]}))
                result_ref = self._consolidate(runner, {"value_conflict": "join_unique", "separator_mode": separator_mode, "custom_separator": "/"}).value
                result = result_ref.head(10)
                self.assertEqual(result.iloc[0]["Value"], expected)
                self.assertEqual(result_ref.logical_types.get("Value"), "text")
            finally:
                runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "A", pd.DataFrame({"K": [1], "Value": ["A"]})); self._put(runner, "B", pd.DataFrame({"K": [1], "Value": ["B"]}))
            with self.assertRaisesRegex(ValueError, "Unterschiedliche nicht leere Werte"):
                self._consolidate(runner, {"value_conflict": "error"})
        finally:
            runner.close(); temp.cleanup()

        for scope, count in (("all", 3), ("common", 1)):
            temp, _root, runner = self._runner()
            try:
                self._put(runner, "A", pd.DataFrame({"K": [1, 2], "A": ["a1", "a2"]}))
                self._put(runner, "B", pd.DataFrame({"K": [2, 3], "B": ["b2", "b3"]}))
                result = self._consolidate(runner, {"key_scope": scope}).value
                self.assertEqual(result.row_count, count)
            finally:
                runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "A", pd.DataFrame({"K": [1, 1], "A": ["first", "last"]}))
            self._put(runner, "B", pd.DataFrame({"K": [1], "B": ["x"]}))
            with self.assertRaisesRegex(ValueError, "Doppelte Schlüssel"):
                self._consolidate(runner, {})
            for obsolete in ("first", "last"):
                with self.assertRaisesRegex(ValueError, "nicht mehr verfügbar"):
                    self._consolidate(runner, {"duplicate_key_action": obsolete})
        finally:
            runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "A", pd.DataFrame({"K": ["", "  "], "A": ["blank1", "blank2"]}))
            self._put(runner, "B", pd.DataFrame({"K": ["1"], "B": ["x"]}))
            outcome = self._consolidate(runner, {})
            result = outcome.value.head(10)
            self.assertEqual(outcome.value.row_count, 3)
            self.assertEqual(sorted(result["A"].dropna().tolist()), ["blank1", "blank2"])
            self.assertTrue(any(
                "Unvollständiger Konsolidierungsschlüssel in 2 Zeile(n) | Datenquelle 1 (A): 2 Zeile(n), Schlüsselspalte(n): K (2), Zeile(n) der Eingabetabelle: 1, 2 | betroffene Datensätze wurden einzeln übernommen" in warning
                for warning in runner.warnings
            ))
        finally:
            runner.close(); temp.cleanup()

        temp, _root, runner = self._runner()
        try:
            self._put(runner, "A", pd.DataFrame({"K": [1], "A": ["a"]})); self._put(runner, "B", pd.DataFrame({"K": [1], "B": ["b"]}))
            result = self._consolidate(runner, {"add_source_proof_column": True}).value.head(10)
            self.assertIn(service_column_name("Datenquellen"), result.columns)
            self.assertEqual(result.iloc[0][service_column_name("Datenquellen")], "A; B")
        finally:
            runner.close(); temp.cleanup()

    def test_consolidation_incomplete_keys_warning_by_scope(self):
        for scope in ("all", "common"):
            for incomplete_count in (1, 2):
                with self.subTest(scope=scope, incomplete_count=incomplete_count):
                    temp, _root, runner = self._runner()
                    try:
                        keys = ["" if index == 0 else "  " for index in range(incomplete_count)] + ["A"]
                        self._put(runner, "A", pd.DataFrame({"K": keys, "ValueA": range(len(keys))}))
                        self._put(runner, "B", pd.DataFrame({"K": ["A"], "ValueB": ["match"]}))
                        outcome = self._consolidate(runner, {"key_scope": scope})
                        expected_result = (
                            "betroffene Datensätze wurden einzeln übernommen"
                            if scope == "all"
                            else "betroffene Datensätze wurden nach Regeln ausgeschlossen"
                        )
                        expected_warning = (
                            f"Unvollständiger Konsolidierungsschlüssel in {incomplete_count} Zeile(n) | "
                            f"Datenquelle 1 (A): {incomplete_count} Zeile(n), "
                            f"Schlüsselspalte(n): K ({incomplete_count}), "
                            f"Zeile(n) der Eingabetabelle: {', '.join(str(i) for i in range(1, incomplete_count + 1))} | "
                            f"{expected_result}"
                        )
                        warnings = [
                            warning for warning in runner.warnings
                            if "Unvollständiger Konsolidierungsschlüssel" in warning
                        ]
                        self.assertEqual(warnings, [expected_warning])
                        self.assertNotIn("\n", warnings[0])
                        self.assertEqual(
                            outcome.value.row_count,
                            incomplete_count + 1 if scope == "all" else 1,
                        )
                    finally:
                        runner.close(); temp.cleanup()

    def test_consolidation_multiple_keys(self):
        temp, _root, runner = self._runner()
        try:
            self._put(runner, "A", pd.DataFrame({"ID": [1, 1], "Region": ["DE", "FR"], "A": ["de", "fr"]}))
            self._put(runner, "B", pd.DataFrame({"Code": [1, 1], "Land": ["DE", "US"], "B": ["match", "no"]}))
            outcome = self._consolidate(runner, {
                "keys": [
                    {"source_1": "ID", "source_2": "Code"},
                    {"source_1": "Region", "source_2": "Land"},
                ],
                "key_transformation": "trim",
            })
            result = outcome.value.head(10)
            matched = result[(result["ID"] == 1) & (result["Region"] == "DE")].iloc[0]
            self.assertEqual(matched["B"], "match")
            self.assertEqual(outcome.value.row_count, 3)
        finally:
            runner.close(); temp.cleanup()


if __name__ == "__main__":
    unittest.main()
