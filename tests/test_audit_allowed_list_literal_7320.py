"""Explicit audit-list members retain spaces and punctuation through saved runs."""
from __future__ import annotations

import copy
import csv
import json
from datetime import date

import pandas as pd
import pytest

from app.core.data_audit import (
    audit_allowed_list_values, audit_frame, audit_problem, normalize_audit_rule,
    validate_audit_settings,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def rule(value):
    return {"column": "K", "condition": "allowed_list", "value": value}


@pytest.mark.parametrize("value,expected", [
    (" A ; B ; ;\t ", ["A", "B"]),
    ("A B; A  B", ["A B", "A  B"]),
    (" ; \t ; ", []),
    (None, []),
    (0, ["0"]),
])
def test_legacy_semicolon_parameters_keep_their_previous_interpretation(value, expected):
    assert audit_allowed_list_values(value) == expected
    normalized = normalize_audit_rule(rule(value))
    assert not isinstance(normalized["value"], list)
    assert audit_allowed_list_values(normalized["value"]) == expected


def test_normalization_and_json_keep_each_literal_member_without_aliasing():
    values = [" A ", " ", "", "A;B", "A  B", "\tA\n", "\u00a0", "😀 "]
    original = {**rule(values), "condition": " allowed_list ", "extra": "retained"}
    snapshot = copy.deepcopy(original)
    normalized = normalize_audit_rule(original)
    assert normalized["condition"] == "allowed_list"
    assert normalized["value"] == values
    assert normalized["value"] is not values
    normalized["value"].append("new")
    assert original == snapshot
    reloaded = json.loads(json.dumps(snapshot, ensure_ascii=False))
    twice_normalized = normalize_audit_rule(normalize_audit_rule(reloaded))
    assert twice_normalized == {**snapshot, "condition": "allowed_list"}


@pytest.mark.parametrize("value", [[""], [" "], [" A "], ["A;B"], ["\t", "\n"]])
def test_explicit_blank_or_whitespace_members_are_valid_list_values(value):
    assert validate_audit_settings({"result_column": "Prüfung", "rules": [rule(value)]}) == []
    assert audit_allowed_list_values(value) == value
    assert audit_allowed_list_values(value) is not value


@pytest.mark.parametrize("value,problem", [
    ([], "Mindestens einen Listenwert"),
    ("; ;", "Mindestens einen Listenwert"),
    ([None], "Listenwerte müssen Text sein"),
    (["A", 0], "Listenwerte müssen Text sein"),
    ([False], "Listenwerte müssen Text sein"),
    ([["A"]], "Listenwerte müssen Text sein"),
])
def test_missing_or_malformed_lists_have_a_preflight_error(value, problem):
    errors = validate_audit_settings({"result_column": "Prüfung", "rules": [rule(value)]})
    assert len(errors) == 1
    assert problem in errors[0]


def test_legacy_trimming_does_not_change_into_literal_matching():
    legacy = " A ; B "
    assert audit_problem("K", "allowed_list", legacy, "A") == ""
    assert audit_problem("K", "allowed_list", legacy, "B") == ""
    assert audit_problem("K", "allowed_list", legacy, " A ")
    assert audit_problem("K", "allowed_list", [legacy], legacy) == ""
    assert audit_problem("K", "allowed_list", [legacy], "A")


def test_literal_matching_distinguishes_edges_internal_spaces_and_semicolons():
    members = [" A ", " ", "", "A;B", "A  B", "\u00a0", "😀 "]
    values = [*members, "A", " A", "A ", "  ", "A B", "B", "😀", None]
    frame = pd.DataFrame({"K": pd.Series(values, dtype="string"), "Order": range(len(values))})
    before = frame.copy(deep=True)
    result = audit_frame(frame, [rule(members)], "Prüfung")
    assert result["Prüfung"].str.len().gt(0).tolist() == [False] * 7 + [True] * 7 + [False]
    pd.testing.assert_frame_equal(frame, before)
    pd.testing.assert_frame_equal(result[frame.columns], before)


def test_saving_chunked_audit_and_csv_export_preserve_list_and_source_values(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Literal audit list")
    members = [" A ", " ", "", "A;B"]
    settings = {**copy.deepcopy(STEP_TEMPLATES["data_audit"]), "result_column": "Prüfung", "rules": [rule(members)]}
    step = {"id": "audit", "name": "Datenaudit", "type": "data_audit", "inputs": {"source": "source"},
            "output": "audited", "settings": settings}
    scenario["steps"] = [step]
    repository.save_scenario(scenario)
    loaded = ScenarioRepository(paths).get_scenario(scenario["id"])
    assert loaded["steps"][0]["settings"]["rules"][0]["value"] == members
    assert infer_step_schema(loaded["steps"][0], {"source": ["ID", "K", "Number", "Day"]}) == [
        "ID", "K", "Number", "Day", "Prüfung",
    ]
    runner = ScenarioRunner(repository, paths, loaded, run_id="literal_audit_list")
    runner.chunk_size = 2
    frame = pd.DataFrame({
        "ID": pd.Series([f"row{i}" for i in range(6)], dtype="string"),
        "K": pd.Series([" A ", " ", "", "A;B", "A", "  "], dtype="string"),
        "Number": pd.Series([9007199254740993 + i for i in range(6)], dtype="Int64"),
        "Day": [date(2026, 11, 6)] * 6,
    })
    try:
        source = runner._persist_tabular_value(frame, "source")
        runner.values["source"] = source
        outcome = runner._data_audit(loaded["steps"][0])
        result = outcome.value.head(20)
        assert result["Prüfung"].str.len().gt(0).tolist() == [False, False, False, False, True, True]
        assert "Fehlerhafte Zeilen: 2" in outcome.message
        assert outcome.value.logical_types == {**source.logical_types, "Prüfung": "text"}
        pd.testing.assert_frame_equal(result[frame.columns], frame)
        pd.testing.assert_frame_equal(source.head(20), frame)
        runner.values["audited"] = outcome.value
        columns = [*frame.columns, "Prüfung"]
        exported = runner._csv_row_export({"id": "csv", "inputs": {"source": "audited"}, "output": "exported",
            "settings": {**copy.deepcopy(STEP_TEMPLATES["csv_row_export"]),
                         "selected_columns": columns, "selected_columns_order": columns, "filename_column": "ID"}})
        for index, identifier in enumerate(frame["ID"]):
            with (exported.result_file / f"{identifier}.csv").open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle, delimiter=";"))
            assert rows[0] == columns
            assert rows[1][0:3] == [identifier, frame["K"].iloc[index], str(frame["Number"].iloc[index])]
            assert bool(rows[1][-1]) == (index >= 4)
        assert loaded["steps"][0]["settings"]["rules"][0]["value"] == members
    finally:
        runner.close()
