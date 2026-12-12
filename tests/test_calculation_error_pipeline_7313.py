"""Late arithmetic failures stop real pipelines before publishing Excel output."""
from __future__ import annotations

import copy
import csv
import re

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def task(kind, output, previous="", **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    settings.update(overrides)
    return {"id": output, "name": output, "type": kind, "output": output,
            "inputs": {"source": previous} if previous else {}, "settings": settings}


@pytest.mark.parametrize("operation,last_a,last_b,reason", [
    ("add", 2**63 - 1, 1, "Ganzzahlüberlauf"),
    ("div", 10, 0, "Division durch null"),
])
def test_late_arithmetic_error_stops_csv_integer_calculation_excel_pipeline(
    tmp_path, operation, last_a, last_b, reason
):
    source = tmp_path / "source.csv"
    rows = [[f"row_{index + 1:03d}", 10, 2] for index in range(500)]
    rows.append(["bad_row", last_a, last_b])
    with source.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["ID", "A", "B"])
        writer.writerows(rows)
    source_before = source.read_bytes()
    output = tmp_path / "must_not_exist.xlsx"

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Late arithmetic error")
    scenario["options"] = {"chunk_rows": 500}
    scenario["steps"] = [
        task("csv_load", "raw", file=str(source), csv_format_mode="manual",
             encoding="utf-8-sig", delimiter=";", header_mode="first_row",
             discovered_columns=["ID", "A", "B"]),
        task("convert_data_type", "typed", "raw", rules=[
            {"column": "A", "operations": ["to_integer"]},
            {"column": "B", "operations": ["to_integer"]},
        ]),
        task("calculated_or_conditional_column", "calculated", "typed",
             calculations=[{"name": "Result", "rows": [
                 {"kind": "column", "column": "A", "operation": operation},
                 {"kind": "column", "column": "B", "operation": ""},
             ]}]),
        task("excel_export", "exported", "calculated", output_file_name=str(output),
             overwrite=True, include_run_info=False, sheets=[{
                 "input": "source", "sheet_name": "Results",
                 "selected_columns": ["ID", "A", "B", "Result"], "rename_columns": {},
             }]),
    ]
    runner = ScenarioRunner(repository, paths, scenario,
                            run_id="late_arithmetic_error", output_stamp="late_arithmetic_error")
    try:
        result = runner.run()

        assert runner.chunk_size == 500
        assert result["status"] == "error", result
        assert [step["status"] for step in result["steps"]] == [
            "success", "success", "error", "skipped",
        ]
        message = result["error"]["message"]
        assert reason in message
        assert "Result" in message
        assert re.search(r"\bZeile 501 der Eingabetabelle\b", message), message
        assert "source.csv" in message
        assert re.search(r"\bQuellzeile 502\b", message), message
        assert result["steps"][2]["message"] == message
        assert "checkpoint_table" not in result["steps"][2]
        assert "calculated" not in runner.values
        assert "exported" not in runner.values
        assert result["result_files"] == []
        assert not output.exists()
        assert not list(repository.results_dir(scenario["id"]).rglob("*.xlsx"))

        # The successfully completed input stages remain exact and unchanged.
        raw = runner.values["raw"]
        typed = runner.values["typed"]
        assert raw.row_count == typed.row_count == 501
        observed_raw = raw.head(502)[["ID", "A", "B"]]
        expected_raw = pd.DataFrame([[str(value) for value in row] for row in rows],
                                    columns=["ID", "A", "B"], dtype="string")
        pd.testing.assert_frame_equal(observed_raw.reset_index(drop=True), expected_raw)
        assert typed.logical_types["A"] == typed.logical_types["B"] == "integer"
        observed_typed = typed.head(502)
        assert observed_typed["A"].tolist() == [row[1] for row in rows]
        assert observed_typed["B"].tolist() == [row[2] for row in rows]
        assert source.read_bytes() == source_before
    finally:
        runner.close()
