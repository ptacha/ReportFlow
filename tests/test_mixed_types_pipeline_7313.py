"""Excel business fields remain text across chunks and the following task chain."""
from __future__ import annotations

import copy
import csv
from datetime import datetime
from pathlib import Path

from app.disk_table import quote_identifier
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def test_excel_text_import_keeps_late_leading_zero_aliases_and_values_through_csv_export(tmp_path: Path):
    source = tmp_path / "late_text.xlsx"
    headers = ["ID", "Code", "abc", "ABC", "Flag", "When"]
    timestamp = datetime(2026, 10, 20, 12, 34, 56)
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(headers)
    for index in range(500):
        sheet.append([f"numeric_{index:03d}", index, f"lower:{index:03d}",
                      f"UPPER:{index:03d}", bool(index % 2), timestamp])
    sheet.append(["leading_zero", "00123", "lower:late", "UPPER:late", True, timestamp])
    sheet.append(["business_text", "BUSINESS_TEXT", "lower:text", "UPPER:text", False, timestamp])
    workbook.save(source)
    workbook.close()
    original_bytes = source.read_bytes()

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Late Excel text")
    scenario["options"] = {"chunk_rows": 500}

    def task(kind: str, output: str, previous: str = "", **overrides):
        settings = copy.deepcopy(STEP_TEMPLATES[kind])
        settings.update(overrides)
        return {"id": output, "name": output, "type": kind, "output": output,
                "inputs": {"source": previous} if previous else {}, "settings": settings}

    scenario["steps"] = [
        task("excel_load", "raw", file=str(source), sheet="Data", header_mode="first_row",
             discovered_columns=headers, add_source_sheet_column=False),
        task("filter_rows", "selected", "raw", conditions=[{
            "column": "Code", "operator": "in", "value": ["0", "00123", "BUSINESS_TEXT"],
        }], keep_matches=True, case_sensitive=True),
        task("sort_rows", "sorted", "selected", columns=[{"column": "Code", "ascending": True}],
             case_sensitive=True),
        task("csv_row_export", "exported", "sorted", filename_column="ID",
             selected_columns=headers[:4], selected_columns_order=headers[:4]),
    ]
    runner = ScenarioRunner(repository, paths, scenario, run_id="mixed_excel", output_stamp="mixed_excel")
    try:
        result = runner.run()
        assert result["status"] == "success", result
        assert runner.chunk_size == 500

        # Refetch metadata after both import blocks rather than using a cached schema.
        imported = runner.values["raw"]
        fresh = runner._store().ref(imported.table_name)
        assert fresh.row_count == 502
        assert fresh.logical_types["Code"] == "text"
        assert fresh.logical_types["Flag"] == "text"
        assert fresh.logical_types["When"] == "text"
        assert fresh.physical_column("abc").casefold() != fresh.physical_column("ABC").casefold()
        observed = drop_internal_provenance(fresh.head(600))
        assert observed.columns.tolist() == headers
        assert str(observed["Code"].dtype) == "string"
        assert observed["Code"].tolist() == [*[str(index) for index in range(500)], "00123", "BUSINESS_TEXT"]
        assert observed["abc"].tolist() == [*[f"lower:{index:03d}" for index in range(500)], "lower:late", "lower:text"]
        assert observed["ABC"].tolist() == [*[f"UPPER:{index:03d}" for index in range(500)], "UPPER:late", "UPPER:text"]
        assert observed["Flag"].tolist() == [*[str(bool(index % 2)) for index in range(500)], "True", "False"]
        assert observed["When"].tolist() == [timestamp.isoformat(sep=" ")] * 502
        with runner._store().connect() as connection:
            code = quote_identifier(fresh.physical_column("Code"))
            values = connection.execute(
                f"SELECT {code}, typeof({code}) FROM {quote_identifier(fresh.table_name)} "
                "WHERE rowid IN (1, 501, 502) ORDER BY rowid"
            ).fetchall()
        assert values == [("0", "text"), ("00123", "text"), ("BUSINESS_TEXT", "text")]

        sorted_frame = drop_internal_provenance(runner.values["sorted"].head(10))
        assert sorted_frame["ID"].tolist() == ["numeric_000", "leading_zero", "business_text"]
        assert sorted_frame["Code"].tolist() == ["0", "00123", "BUSINESS_TEXT"]
        exported = {}
        for path in repository.results_dir(scenario["id"]).rglob("*.csv"):
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle, delimiter=";"))
            assert rows[0] == headers[:4]
            assert len(rows) == 2
            exported[path.stem] = rows[1]
        assert exported == {
            "numeric_000": ["numeric_000", "0", "lower:000", "UPPER:000"],
            "leading_zero": ["leading_zero", "00123", "lower:late", "UPPER:late"],
            "business_text": ["business_text", "BUSINESS_TEXT", "lower:text", "UPPER:text"],
        }
        assert source.read_bytes() == original_bytes
    finally:
        runner.close()
