"""Exact integer values survive calculation, filtering, audit and CSV round trips."""
from __future__ import annotations

import csv
from copy import deepcopy

import pandas as pd

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def test_nullable_large_integers_and_leading_zero_codes_survive_audit_csv_chain(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Exact audit CSV chain")
    runner = ScenarioRunner(repository, paths, scenario, run_id="audit_csv_precision")
    big = 9007199254740993
    frame = pd.DataFrame({
        "Code": pd.Series(["00123", "00124", "00125"], dtype="string"),
        "Amount": pd.Series([big, big + 1, pd.NA], dtype="Int64"),
        "Ratio": pd.Series([0.5, 1.25, 2.0], dtype="Float64"),
    })
    try:
        source = runner._persist_tabular_value(frame, "source")
        runner.values["source"] = source
        runner.values["calculated"] = runner._calculated_or_conditional_columns({
            "inputs": {"source": "source"}, "output": "calculated",
            "settings": {"calculations": [{"name": "Sum", "rows": [
                {"kind": "column", "column": "Amount", "operation": "add"},
                {"kind": "constant", "value": "1", "operation": ""},
            ]}]},
        })
        filtered = runner._filter_rows({
            "inputs": {"source": "calculated"}, "output": "filtered", "settings": {
                "conditions": [{"column": "Sum", "operator": "greater_equal", "value": str(big + 1)}],
            },
        })
        runner.values["filtered"] = filtered
        audited = runner._data_audit({
            "inputs": {"source": "filtered"}, "output": "audited", "settings": {
                "result_column": "Prüfung", "rules": [
                    {"column": "Sum", "condition": "fixed_value", "value": str(big + 1)},
                ],
            },
        }).value
        runner.values["audited"] = audited
        actual = audited.head(10)
        assert actual["Amount"].tolist() == [big, big + 1]
        assert actual["Sum"].tolist() == [big + 1, big + 2]
        assert actual["Prüfung"].iloc[0] == ""
        assert str(big + 1) in actual["Prüfung"].iloc[1]
        columns = ["Code", "Amount", "Ratio", "Sum", "Prüfung"]
        exported = runner._csv_row_export({
            "id": "csv", "inputs": {"source": "audited"}, "output": "exported", "settings": {
                **deepcopy(STEP_TEMPLATES["csv_row_export"]),
                "selected_columns": columns, "selected_columns_order": columns,
                "filename_column": "Code",
            },
        })
        for index, code in enumerate(["00123", "00124"]):
            path = exported.result_file / f"{code}.csv"
            assert path.read_bytes().startswith(b"\xef\xbb\xbf")
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle, delimiter=";"))
            assert rows[0] == columns
            assert rows[1][0:2] == [code, str(big + index)]
            assert rows[1][3] == str(big + index + 1)
            reloaded = runner._csv_load({"output": f"reloaded_{index}", "settings": {
                **deepcopy(STEP_TEMPLATES["csv_load"]), "file": str(path),
                "csv_format_mode": "manual", "encoding": "utf-8-sig", "delimiter": ";",
                "header_mode": "first_row", "discovered_columns": columns, "selected_columns": columns,
            }})
            row = reloaded.head(1).iloc[0]
            assert row["Code"] == code
            assert row["Amount"] == str(big + index)
            assert row["Sum"] == str(big + index + 1)
        pd.testing.assert_frame_equal(source.head(10), frame)
    finally:
        runner.close()
