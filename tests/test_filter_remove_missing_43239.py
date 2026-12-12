from __future__ import annotations

import tempfile
from pathlib import Path

import pandas as pd

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


def _runner():
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "f43239", "name": "Filter", "steps": [], "options": {}}
    return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="f43239")


def test_remove_numeric_matches_keeps_empty_cells() -> None:
    temp, runner = _runner()
    try:
        ref = runner._persist_tabular_value(pd.DataFrame({"N": [1, 10, None, 3], "ID": [1, 2, 3, 4]}), "src")
        runner.values["src"] = ref
        result = runner._filter_rows({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {
                "conditions": [{"column": "N", "operator": "greater", "value": "5"}],
                "logic": "and", "keep_matches": False, "case_sensitive": False,
            },
        }).head(20)
        assert result["ID"].tolist() == [1, 3, 4]
    finally:
        runner.close(); temp.cleanup()


def test_remove_date_matches_keeps_empty_cells() -> None:
    temp, runner = _runner()
    try:
        ref = runner._persist_tabular_value(pd.DataFrame({
            "D": ["2026-01-01", "2026-02-01", None, "2025-12-01"], "ID": [1, 2, 3, 4]
        }), "src")
        runner.values["src"] = ref
        result = runner._filter_rows({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {
                "conditions": [{"column": "D", "operator": "date_after", "value": "2026-01-15"}],
                "logic": "and", "keep_matches": False, "case_sensitive": False,
            },
        }).head(20)
        assert result["ID"].tolist() == [1, 3, 4]
    finally:
        runner.close(); temp.cleanup()
