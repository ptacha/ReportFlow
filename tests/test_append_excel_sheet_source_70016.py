"""Readable sheet/source labels when appending Excel imports (7.2.0.2)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_SHEET, drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.system_columns import QUELLBLATT, QUELLTABELLE, service_column_name


def _runner(root: Path, steps: list[dict]) -> ScenarioRunner:
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "append_excel_sheet_labels", "name": "Quellblatt-Test", "steps": steps, "options": {}}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="append_excel_test")


def _book(path: Path) -> None:
    workbook = Workbook()
    first = workbook.active
    first.title = "Kunden 2026"
    first.append(["Nr", "Wert"])
    first.append([1, "a"])
    second = workbook.create_sheet("Überblick & 'Archiv'")
    second.append(["Nr", "Wert"])
    second.append([2, "b"])
    workbook.save(path)
    workbook.close()


def _excel_step(path: Path, *, output: str, sheet: str, name: str) -> dict:
    return {
        "id": output,
        "name": name,
        "type": "excel_load",
        "output": output,
        "inputs": {},
        "settings": {**STEP_TEMPLATES["excel_load"], "file": str(path), "sheet": sheet,
                     "all_sheets": False, "add_source_sheet_column": False},
    }


def _append(runner: ScenarioRunner, first: str, second: str):
    outcome = runner._append_tables({
        "type": "append_tables", "output": "combined",
        "inputs": {"source_1": first, "source_2": second},
        "settings": {"column_structure_mode": "strict", "add_source_table_column": True,
                     "empty_table_action": "skip"},
    })
    return drop_internal_provenance(runner._store().head(outcome.value, 20))


def test_two_excel_sheets_show_worksheet_names_not_result_codes(tmp_path: Path) -> None:
    path = tmp_path / "gemeinsame_arbeitsmappe.xlsx"
    _book(path)
    # Copying an Excel import task changes only its internal output ID.
    step1 = _excel_step(path, output="result_a7b8c9d", sheet="Kunden 2026", name="Excel-Import")
    step2 = _excel_step(path, output="result_a7b8c9d_copy", sheet="Überblick & 'Archiv'", name="Excel-Import 1")
    runner = _runner(tmp_path, [step1, step2])
    try:
        for step in (step1, step2):
            ref = runner._excel_load(step)
            assert PROVENANCE_SOURCE_SHEET in ref.columns
            assert QUELLBLATT not in ref.columns  # hidden provenance must be enough
            runner.values[step["output"]] = ref
        frame = _append(runner, step1["output"], step2["output"])
        assert frame["Nr"].tolist() == ["1", "2"]
        assert frame[QUELLTABELLE].tolist() == ["Kunden 2026", "Überblick & 'Archiv'"]
        assert all(not label.startswith("result_") for label in frame[QUELLTABELLE])
    finally:
        runner.close()


def test_all_sheets_import_retains_correct_sheet_per_row(tmp_path: Path) -> None:
    path = tmp_path / "multi.xlsx"
    _book(path)
    step = _excel_step(path, output="opaque_import_id", sheet="", name="Mehrere Blätter")
    step["settings"]["all_sheets"] = True
    step["settings"]["all_sheets_structure_mode"] = "strict"
    other = {"id": "other", "name": "Eingang CSV", "type": "csv_load", "output": "opaque_csv_id"}
    runner = _runner(tmp_path, [step, other])
    try:
        runner.values[step["output"]] = runner._excel_load(step)
        runner.values[other["output"]] = runner._store().from_frame(pd.DataFrame({"Nr": [3], "Wert": ["c"]}), "csv")
        frame = _append(runner, step["output"], other["output"])
        assert frame[QUELLTABELLE].tolist() == ["Kunden 2026", "Überblick & 'Archiv'", "Eingang CSV"]
    finally:
        runner.close()


def test_append_fallback_uses_readable_step_name_with_sql_apostrophe(tmp_path: Path) -> None:
    steps = [
        {"id": "a", "name": "Müller's Tabelle", "type": "csv_load", "output": "opaque_a"},
        {"id": "b", "name": "Andere Quelle", "type": "csv_load", "output": "opaque_b"},
    ]
    runner = _runner(tmp_path, steps)
    try:
        runner.values["opaque_a"] = runner._store().from_frame(pd.DataFrame({"Nr": [1]}), "a")
        runner.values["opaque_b"] = runner._store().from_frame(pd.DataFrame({"Nr": [2]}), "b")
        frame = _append(runner, "opaque_a", "opaque_b")
        assert frame[QUELLTABELLE].tolist() == ["Müller's Tabelle", "Andere Quelle"]
    finally:
        runner.close()


@pytest.mark.parametrize("sheet_column", ["Quellblatt", QUELLBLATT])
def test_append_sheet_name_from_public_quellblatt_without_internal_provenance(tmp_path: Path, sheet_column: str) -> None:
    steps = [
        {"id": "a", "name": "Alte Excel-Tabelle", "type": "excel_load", "output": "old_a"},
        {"id": "b", "name": "Zweite Excel-Tabelle", "type": "excel_load", "output": "old_b"},
    ]
    runner = _runner(tmp_path, steps)
    try:
        runner.values["old_a"] = runner._store().from_frame(pd.DataFrame({"Nr": [1], sheet_column: ["Tabelle 1"]}), "a")
        runner.values["old_b"] = runner._store().from_frame(pd.DataFrame({"Nr": [2], sheet_column: ["Tabelle 2"]}), "b")
        frame = _append(runner, "old_a", "old_b")
        assert frame[QUELLTABELLE].tolist() == ["Tabelle 1", "Tabelle 2"]
    finally:
        runner.close()


def test_source_column_is_correct_in_exported_excel_workbook(tmp_path: Path) -> None:
    from openpyxl import load_workbook

    path = tmp_path / "source.xlsx"
    _book(path)
    first = _excel_step(path, output="result_123", sheet="Kunden 2026", name="Excel 1")
    second = _excel_step(path, output="result_123_copy", sheet="Überblick & 'Archiv'", name="Excel 2")
    runner = _runner(tmp_path, [first, second])
    try:
        for step in (first, second):
            runner.values[step["output"]] = runner._excel_load(step)
        combined = runner._append_tables({
            "type": "append_tables", "inputs": {"source_1": first["output"], "source_2": second["output"]},
            "settings": {"column_structure_mode": "strict", "add_source_table_column": True},
        }).value
        runner.values["combined"] = combined
        export_step = {
            "id": "export", "type": "excel_export", "output": "exported", "inputs": {"source": "combined"},
            "settings": {
                **STEP_TEMPLATES["excel_export"],
                "output_file_name": str(tmp_path / "merged.xlsx"),
                "sheet_name": "Zusammengeführt",
                "sheets": [{"input": "source", "sheet_name": "Zusammengeführt",
                            "selected_columns": ["Nr", "Wert", QUELLTABELLE], "rename_columns": {}}],
                "include_run_info": False,
                "overwrite": True,
            },
        }
        destination = runner._excel_export(export_step).result_file
        workbook = load_workbook(destination, read_only=True, data_only=True)
        try:
            worksheet = workbook["Zusammengeführt"]
            rows = list(worksheet.values)
            assert QUELLTABELLE in rows[0]
            column_index = rows[0].index(QUELLTABELLE)
            assert [row[column_index] for row in rows[1:]] == ["Kunden 2026", "Überblick & 'Archiv'"]
        finally:
            workbook.close()
    finally:
        runner.close()


def test_existing_quelltabelle_column_is_not_overwritten(tmp_path: Path) -> None:
    from app.provenance import attach_provenance

    runner = _runner(tmp_path, [])
    try:
        runner.values["a"] = runner._store().from_frame(
            attach_provenance(pd.DataFrame({"Nr": [1], "Quelltabelle": ["Quelle im Original"]}), source_sheet="Alpha"),
            "a",
        )
        runner.values["b"] = runner._store().from_frame(
            attach_provenance(pd.DataFrame({"Nr": [2], "Quelltabelle": ["Andere Quelle"]}), source_sheet="Beta"),
            "b",
        )
        result = _append(runner, "a", "b")
        assert result["Quelltabelle"].tolist() == ["Quelle im Original", "Andere Quelle"]
        assert result[QUELLTABELLE].tolist() == ["Alpha", "Beta"]
    finally:
        runner.close()


def test_consolidation_source_proof_uses_excel_sheet_names(tmp_path: Path) -> None:
    """The second multi-input task also used to expose result_* / *_copy IDs."""
    path = tmp_path / "workbook.xlsx"
    _book(path)
    first = _excel_step(path, output="result_007", sheet="Kunden 2026", name="Import Excel")
    second = _excel_step(path, output="result_007_copy", sheet="Überblick & 'Archiv'", name="Import Excel Kopie")
    runner = _runner(tmp_path, [first, second])
    try:
        for step in (first, second):
            runner.values[step["output"]] = runner._excel_load(step)
        outcome = runner._multi_source_consolidate({
            "type": "multi_source_consolidate", "output": "combined",
            "inputs": {"source_1": first["output"], "source_2": second["output"]},
            "settings": {
                "keys": [{"source_1": "Nr", "source_2": "Nr"}],
                "key_transformation": "none", "value_conflict": "first",
                "key_scope": "all", "duplicate_key_action": "error",
                "add_source_proof_column": True,
            },
        })
        frame = drop_internal_provenance(runner._store().head(outcome.value, 10))
        assert frame["Nr"].tolist() == ["1", "2"]
        assert frame[service_column_name("Datenquellen")].tolist() == ["Kunden 2026", "Überblick & 'Archiv'"]
    finally:
        runner.close()


def test_consolidation_common_key_lists_both_original_sheet_names(tmp_path: Path) -> None:
    from openpyxl import load_workbook

    path = tmp_path / "common.xlsx"
    _book(path)
    workbook = load_workbook(path)
    workbook.worksheets[1]["A2"] = 1
    workbook.save(path)
    workbook.close()
    first = _excel_step(path, output="result_a", sheet="Kunden 2026", name="Import 1")
    second = _excel_step(path, output="result_a_copy", sheet="Überblick & 'Archiv'", name="Import 2")
    runner = _runner(tmp_path, [first, second])
    try:
        for step in (first, second):
            runner.values[step["output"]] = runner._excel_load(step)
        outcome = runner._multi_source_consolidate({
            "type": "multi_source_consolidate", "output": "combined",
            "inputs": {"source_1": first["output"], "source_2": second["output"]},
            "settings": {
                "keys": [{"source_1": "Nr", "source_2": "Nr"}],
                "key_transformation": "none", "value_conflict": "first",
                "key_scope": "all", "duplicate_key_action": "error",
                "add_source_proof_column": True,
            },
        })
        frame = drop_internal_provenance(runner._store().head(outcome.value, 10))
        assert outcome.value.row_count == 1
        assert frame[service_column_name("Datenquellen")].iloc[0] == "Kunden 2026; Überblick & 'Archiv'"
    finally:
        runner.close()
