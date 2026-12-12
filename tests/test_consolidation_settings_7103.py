"""Consolidation 7.2.0.2: combinable key rules without silent duplicate loss."""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.core.consolidation_settings import (
    LEGACY_DUPLICATE_RECONFIGURE,
    key_transformations,
    validate_legacy_duplicate_rule,
)
from app.core.scenario_validation import validate_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.system_columns import service_column_name


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    obj = ScenarioRunner(ScenarioRepository(paths), paths, {"id": "cons_7103", "name": "Test", "steps": [], "options": {}}, run_id="cons_7103")
    try:
        yield obj
    finally:
        obj.close()


def _put(runner: ScenarioRunner, ref_name: str, values: dict[str, list]) -> None:
    runner.values[ref_name] = runner._persist_tabular_value(pd.DataFrame(values), ref_name)


def _step(settings: dict | None = None, *, inputs=None) -> dict:
    original = copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"])
    original["prefix_source_columns"] = False
    original["keys"] = [
        {"source_1": "Dateiname", "source_2": "Datei", "source_3": "Filename"}
    ]
    original.update(settings or {})
    return {
        "id": "combine", "name": "Konsolidierung", "type": "multi_source_consolidate",
        "output": "combined", "inputs": inputs or {"source_1": "one", "source_2": "two", "source_3": "three"},
        "settings": original,
    }


def test_old_single_mode_is_read_as_before_and_new_settings_override_it():
    assert key_transformations({}) == ["trim"]
    assert key_transformations({"key_transformation": "lowercase"}) == ["lowercase"]
    assert key_transformations({"key_transformation": "none"}) == []
    assert key_transformations({"key_transformations": []}) == []
    assert key_transformations({"key_transformations": ["trim", "digits_only", "trim", "remove_leading_zeros"]}) == [
        "trim", "digits_only", "remove_leading_zeros",
    ]
    assert key_transformations({"key_transformation": "lowercase", "key_transformations": ["uppercase"]}) == ["uppercase"]


@pytest.mark.parametrize("setting", [
    {"key_transformations": ["lowercase", "uppercase"]},
    {"key_transformations": ["to_string", "unknown"]},
    {"key_transformations": "trim"},
    {"key_transformation": "invalid"},
])
def test_invalid_combinations_are_rejected(setting):
    with pytest.raises(ValueError):
        key_transformations(setting)


def test_preflight_refuses_obsolete_first_last_and_keeps_check_only():
    for action in ("first", "last"):
        with pytest.raises(ValueError, match="nicht mehr verfügbar"):
            validate_legacy_duplicate_rule({"duplicate_key_action": action})
        s = _step({"duplicate_key_action": action})
        errors = validate_scenario({"steps": [
            {"name": "One", "type": "csv_load", "inputs": {}, "output": "one", "settings": {"file": "one.csv"}},
            {"name": "Two", "type": "csv_load", "inputs": {}, "output": "two", "settings": {"file": "two.csv"}},
            {"name": "Three", "type": "csv_load", "inputs": {}, "output": "three", "settings": {"file": "three.csv"}},
            s,
        ]}, require_export=False)
        assert any(LEGACY_DUPLICATE_RECONFIGURE in msg for msg in errors)
    validate_legacy_duplicate_rule({"duplicate_key_action": "error"})
    validate_legacy_duplicate_rule({})


def test_three_sources_match_after_combined_transformations(runner):
    _put(runner, "one", {"Dateiname": ["  F-0001  ", "  C-0002  "], "Status": ["NEU", "Offen"]})
    _put(runner, "two", {"Datei": ["file:1", "b-0003"], "Status": ["NEU", "Geprüft"]})
    _put(runner, "three", {"Filename": ["0001", "3"], "Status": ["Fertig", "Geprüft"]})
    result = runner._multi_source_consolidate(_step({
        "key_transformations": ["remove_leading_zeros", "trim", "digits_only"],
        "value_conflict": "join_unique", "separator_mode": "semicolon",
        "key_scope": "all", "add_source_proof_column": True,
    })).value
    assert result.row_count == 3
    output = result.head(20)
    assert any(set(str(v).split("; ")) == {"NEU", "Fertig"} for v in output["Status"].dropna())
    assert service_column_name("Datenquellen") in output.columns
    assert any(set(str(v).split("; ")) == {"one", "two", "three"} for v in output[service_column_name("Datenquellen")].dropna())


def test_combined_transformations_detect_duplicates_within_one_source(runner):
    _put(runner, "one", {"Dateiname": ["  A-001  ", "B-1"], "Status": ["Neu", "Alt"]})
    _put(runner, "two", {"Datei": ["1"], "Status": ["Neu"]})
    _put(runner, "three", {"Filename": ["1"], "Status": ["Neu"]})
    with pytest.raises(ValueError, match="Doppelte Schlüssel in Datenquelle 1"):
        runner._multi_source_consolidate(_step({"key_transformations": ["digits_only", "remove_leading_zeros"]}))


def test_three_sources_common_scope_requires_presence_in_every_input(runner):
    _put(runner, "one", {"Dateiname": ["A", "B"], "Status": ["Neu", "Offen"]})
    _put(runner, "two", {"Datei": ["A", "C"], "Status": ["Neu", "Geprüft"]})
    _put(runner, "three", {"Filename": ["A", "C"], "Status": ["Neu", "Fertig"]})
    row = runner._multi_source_consolidate(_step({"key_scope": "common", "key_transformations": ["trim"]})).value
    assert row.row_count == 1
    assert row.head(5).iloc[0]["Dateiname"] == "A"
    all_step = _step({"key_scope": "all"})
    all_step["output"] = "all"
    assert runner._multi_source_consolidate(all_step).value.row_count == 3


def test_static_ui_unification_and_separator_dependency():
    source = (Path(__file__).parents[1] / "app/ui/dialogs.py").read_text(encoding="utf-8")
    section = source.split("    def _build_multi_source_consolidate(self) -> None:", 1)[1].split(
        "    def _build_append_tables(self) -> None:", 1
    )[0]
    assert 'self._form_group("Schlüsselvergleich")' in section
    assert 'self._form_group("Umgang mit Werten in gleichnamigen Spalten")' in section
    assert 'self._form_group("Trennzeichen für zusammengeführte Werte")' in section
    assert "separator_section.setEnabled(is_merging)" in section
    assert 'self._form_group("Ergebnisumfang")' in section
    assert 'self._form_group("Doppelte Schlüssel")' not in section
    assert 'self._form_group("Quellennachweis")' in section
    assert source.count('"Quellennachweis als Zusatzspalte ') == 2
