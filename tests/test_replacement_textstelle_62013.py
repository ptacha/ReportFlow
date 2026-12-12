from __future__ import annotations

import tempfile
from pathlib import Path

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


def _runner():
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "replace_62013", "name": "Replace", "steps": [], "options": {}}
    return temp, ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="replace_62013")


def _source(runner, frame):
    ref = runner._persist_tabular_value(frame, "src")
    runner.values["src"] = ref
    return ref


def test_textstelle_creates_target_and_applies_rules_sequentially():
    temp, runner = _runner()
    try:
        _source(runner, pd.DataFrame({"Original": ["ABC-123-OLD", "ABC-456-OLD", None]}))
        result = runner._replace_column_values({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {"case_sensitive": True, "rules": [
                {"column": "Original", "match_mode": "substring", "old_value": "ABC-", "new_value": "", "target_column": "Bereinigt"},
                {"column": "Original", "match_mode": "substring", "old_value": "OLD", "new_value": "NEW", "target_column": "Bereinigt"},
            ]},
        })
        frame = result.head(20)
        assert frame["Original"].tolist()[:2] == ["ABC-123-OLD", "ABC-456-OLD"]
        assert frame["Bereinigt"].tolist()[:2] == ["123-NEW", "456-NEW"]
        assert pd.isna(frame["Bereinigt"].iloc[2])
        assert result.logical_types["Bereinigt"] == "text"
    finally:
        runner.close(); temp.cleanup()


def test_textstelle_is_literal_not_regular_expression():
    temp, runner = _runner()
    try:
        _source(runner, pd.DataFrame({"Text": ["A.B*C", "AXBBBBC"]}))
        result = runner._replace_column_values({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {"case_sensitive": True, "rules": [
                {"column": "Text", "match_mode": "substring", "old_value": ".B*", "new_value": "_"},
            ]},
        }).head(20)
        assert result["Text"].tolist() == ["A_C", "AXBBBBC"]
    finally:
        runner.close(); temp.cleanup()


def test_textstelle_case_insensitive_uses_unicode_casefold():
    temp, runner = _runner()
    try:
        _source(runner, pd.DataFrame({"Text": ["Straße-ALT", "STRASSE-alt", "Strauß"]}))
        result = runner._replace_column_values({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {"case_sensitive": False, "rules": [
                {"column": "Text", "match_mode": "substring", "old_value": "STRASSE", "new_value": "Weg"},
                {"column": "Text", "match_mode": "substring", "old_value": "ALT", "new_value": "neu"},
            ]},
        }).head(20)
        assert result["Text"].tolist() == ["Weg-neu", "Weg-neu", "Strauß"]
    finally:
        runner.close(); temp.cleanup()


def test_textstelle_rejects_empty_search_text():
    temp, runner = _runner()
    try:
        _source(runner, pd.DataFrame({"Text": ["A"]}))
        with pytest.raises(ValueError, match="Textstelle"):
            runner._replace_column_values({
                "inputs": {"source": "src"}, "output": "out",
                "settings": {"rules": [
                    {"column": "Text", "match_mode": "substring", "old_value": "", "new_value": "X"},
                ]},
            })
    finally:
        runner.close(); temp.cleanup()


def test_legacy_rules_without_match_mode_remain_whole_value_replacements():
    temp, runner = _runner()
    try:
        _source(runner, pd.DataFrame({"Text": ["A", "XA"]}))
        result = runner._replace_column_values({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {"rules": [
                {"column": "Text", "old_value": "A", "new_value": "B"},
            ]},
        }).head(20)
        assert result["Text"].tolist() == ["B", "XA"]
    finally:
        runner.close(); temp.cleanup()


def test_whole_value_rules_on_derived_column_are_now_sequential():
    temp, runner = _runner()
    try:
        _source(runner, pd.DataFrame({"Code": ["A", "B"]}))
        result = runner._replace_column_values({
            "inputs": {"source": "src"}, "output": "out",
            "settings": {"rules": [
                {"column": "Code", "old_value": "A", "new_value": "B", "target_column": "Neu"},
                {"column": "Code", "old_value": "B", "new_value": "C", "target_column": "Neu"},
            ]},
        }).head(20)
        assert result["Neu"].tolist() == ["C", "C"]
    finally:
        runner.close(); temp.cleanup()


def test_legacy_replacement_schema_migrates_to_whole_without_fingerprint_change():
    from app.scenario_versioning import ensure_task_schema_versions, scenario_content_fingerprint, task_schema_version

    legacy = {
        "id": "legacy",
        "name": "Legacy",
        "steps": [{
            "id": "replace",
            "type": "replace_column_values",
            "schema_version": 1,
            "inputs": {"source": "src"},
            "output": "out",
            "settings": {"rules": [{"column": "Text", "old_value": "A", "new_value": "B"}]},
        }],
        "options": {},
    }
    before = scenario_content_fingerprint(legacy)
    ensure_task_schema_versions(legacy)
    assert task_schema_version("replace_column_values") == 2
    assert legacy["steps"][0]["schema_version"] == 2
    assert legacy["steps"][0]["settings"]["rules"][0]["match_mode"] == "whole"
    assert scenario_content_fingerprint(legacy) == before
