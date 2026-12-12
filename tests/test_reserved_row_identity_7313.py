"""Business rowid headers never shadow the cache's physical row identity."""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.disk_table import RunTableStore, quote_identifier
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


RESERVED = {"rowid", "_rowid_", "oid"}
BUSINESS_COLUMNS = ["K", "rowid", "_rowid_", "oid", "ROWID", "__rf_col_2", "Value"]


def typed_frame():
    return pd.DataFrame({
        "rowid": pd.Series([20, 10, 30, 40], dtype="Int64"),
        "_rowid_": pd.Series(["001", "002", "003", "004"], dtype="string"),
        "oid": pd.Series([True, False, True, False], dtype="boolean"),
        "ROWID": pd.Series([1.5, 2.5, 3.5, 4.5], dtype="Float64"),
        "__rf_col_2": pd.Series(["literal1", "literal2", "literal3", "literal4"], dtype="string"),
    })


def assert_safe_identity(store, ref, expected):
    assert list(ref.columns) == list(expected.columns)
    assert not RESERVED.intersection(str(name).casefold() for name in ref.physical_columns)
    pd.testing.assert_frame_equal(ref.head(10).reset_index(drop=True), expected.reset_index(drop=True))
    with store.connect() as connection:
        rows = connection.execute(f"SELECT rowid FROM {quote_identifier(ref.table_name)} ORDER BY rowid").fetchall()
    assert rows == [(number,) for number in range(1, len(expected) + 1)]


def test_frame_append_chunks_and_copy_preserve_reserved_business_names_values_and_types(tmp_path):
    store = RunTableStore(tmp_path / "cache.sqlite")
    expected = typed_frame()
    name = store.new_name("business_rows")
    store.append_frame(name, expected.iloc[:2], create=True)
    store.append_frame(name, expected.iloc[2:])
    source = store.ref(name)
    assert_safe_identity(store, source, expected)
    assert_safe_identity(store, store.copy(source, "copied"), expected)


def test_create_as_select_remaps_new_reserved_sql_aliases_without_changing_public_schema(tmp_path):
    store = RunTableStore(tmp_path / "cache.sqlite")
    expected = typed_frame()
    source = store.from_frame(expected, "source")
    selections = [f"{quote_identifier(source.physical_column(column))} AS {quote_identifier(column)}"
                  for column in expected.columns]
    result = store.create_as_select(
        "reserved_aliases", f"SELECT {', '.join(selections)} FROM {quote_identifier(source.table_name)}",
        logical_columns=list(expected.columns), logical_types=source.logical_types,
    )
    assert_safe_identity(store, result, expected)


def source_task(name, file, columns):
    settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    settings.update(file=str(file), csv_format_mode="manual", encoding="utf-8-sig", delimiter=";",
                    header_mode="first_row", discovered_columns=columns, selected_columns=columns,
                    column_name_comparison="exact")
    return {"id": name, "name": name, "type": "csv_load", "output": name,
            "inputs": {}, "schema": columns, "settings": settings}


@pytest.mark.parametrize("keep,expected_kept,expected_removed", [
    ("first", ["20", "30"], ["10"]),
    ("last", ["10", "30"], ["20"]),
    ("none", ["30"], ["20", "10"]),
])
def test_csv_dedup_consolidation_excel_and_balance_preserve_all_business_rowid_columns(
    tmp_path, keep, expected_kept, expected_removed,
):
    file = tmp_path / "business.csv"
    file.write_text(";".join(BUSINESS_COLUMNS) + "\n"
                    "A;20;r1;o1;upper1;literal1;first\n"
                    "A;10;r2;o2;upper2;literal2;last\n"
                    "B;30;r3;o3;upper3;literal3;unique\n", encoding="utf-8-sig")
    lookup = tmp_path / "lookup.csv"
    lookup.write_text("K;Extra\nA;extra-a\nB;extra-b\n", encoding="utf-8-sig")
    original = {path: path.read_bytes() for path in (file, lookup)}
    output = tmp_path / "result.xlsx"
    # Source-named output explicitly disambiguates the case-only header pair.
    consolidated_columns = ["K", "Rows.rowid", "Rows._rowid_", "Rows.oid", "Rows.ROWID_2",
                            "Rows.__rf_col_2", "Rows.Value", "Lookup.Extra"]
    options = copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"])
    options.update(keys=[{"source_1": "K", "source_2": "K"}], key_transformations=[],
                   prefix_source_columns=True, merge_key_columns=True,
                   source_column_prefixes={"source_1": "Rows", "source_2": "Lookup"}, key_scope="all")
    excel = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel.update(output_file_name=str(output), overwrite=True, include_run_info=False, sheets=[
        {"input": "source", "sheet_name": "Kept", "selected_columns": BUSINESS_COLUMNS, "rename_columns": {}},
        {"input": "sheet_2", "sheet_name": "Consolidated", "selected_columns": consolidated_columns,
         "rename_columns": {}},
    ])
    steps = [source_task("source", file, BUSINESS_COLUMNS), source_task("lookup", lookup, ["K", "Extra"]),
             {"id": "dedup", "name": "Deduplicate", "type": "deduplicate", "output": "kept",
              "inputs": {"source": "source"}, "settings": {"deduplication": {
                  "columns_mode": "selected", "columns": ["K"], "keep": keep,
                  "case_sensitive": True, "removed_output": "removed", "highlight_duplicates_in_cleaned": True}}},
             {"id": "merge", "name": "Consolidate", "type": "multi_source_consolidate", "output": "merged",
              "inputs": {"source_1": "kept", "source_2": "lookup"}, "settings": options},
             {"id": "export", "name": "Excel", "type": "excel_export", "output": "excel",
              "inputs": {"source": "kept", "sheet_2": "merged"}, "settings": excel}]
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Reserved row names")
    scenario["steps"] = steps
    runner = ScenarioRunner(repository, paths, scenario, run_id="reserved_rows")
    try:
        result = runner.run()
        assert result["status"] in {"success", "warning"}, result
        assert result["datensatzbilanz"]["status"] == "OK", result["datensatzbilanz"]
        assert all(report["unexplained"] == 0 for report in result["datensatzbilanz"]["exports"])
        assert runner.values["kept"].head(10)["rowid"].tolist() == expected_kept
        assert runner.values["removed"].head(10)["rowid"].tolist() == expected_removed
        workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
        try:
            kept_rows = list(workbook["Kept"].iter_rows(values_only=True))
            assert kept_rows[0] == tuple(BUSINESS_COLUMNS)
            assert [row[1] for row in kept_rows[1:]] == expected_kept
            merged_rows = list(workbook["Consolidated"].iter_rows(values_only=True))
            assert merged_rows[0] == tuple(consolidated_columns)
            merged = {row[0]: row[1:] for row in merged_rows[1:]}
            assert merged["B"] == ("30", "r3", "o3", "upper3", "literal3", "unique", "extra-b")
            if keep == "none":
                assert merged["A"] == (None, None, None, None, None, None, "extra-a")
            else:
                selected = ("20", "r1", "o1", "upper1", "literal1", "first") if keep == "first" else (
                    "10", "r2", "o2", "upper2", "literal2", "last")
                assert merged["A"] == (*selected, "extra-a")
        finally:
            workbook.close()
        assert all(path.read_bytes() == before for path, before in original.items())
    finally:
        runner.close()
