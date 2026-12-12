"""Consolidation preserves source scalar types and compares typed key copies."""
from __future__ import annotations

import copy
from datetime import date, datetime
from numbers import Integral, Real

import numpy as np
import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


LARGE = 9007199254740993


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Typed consolidation"),
                              run_id="typed_consolidation")
    try:
        yield instance
    finally:
        instance.close()


def put(runner, name, data):
    frame = pd.DataFrame(data)
    reference = runner._store().from_frame(frame, name)
    runner.values[name] = reference
    return reference


def consolidate(runner, names, **overrides):
    roles = [f"source_{index}" for index in range(1, len(names) + 1)]
    settings = copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"])
    settings.update(prefix_source_columns=False, keys=[{role: "K" for role in roles}], key_transformations=[],
                    key_scope="all", merge_key_columns=True, value_conflict="first")
    settings.update(overrides)
    return runner._multi_source_consolidate({
        "id": "consolidated", "name": "Consolidated", "type": "multi_source_consolidate",
        "output": "consolidated", "inputs": dict(zip(roles, names)), "settings": settings,
    })


def scalar_kind(value):
    if isinstance(value, (bool, np.bool_)):
        return "boolean"
    if isinstance(value, datetime):
        return "datetime"
    if isinstance(value, date):
        return "date"
    if isinstance(value, Integral):
        return "integer"
    if isinstance(value, Real):
        return "real"
    if isinstance(value, str):
        return "text"
    return type(value).__name__


def assert_no_staging_tables(runner):
    with runner._store().connect() as connection:
        staging = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'consolidate_stage_%'"
        ).fetchall()
    assert staging == []


@pytest.mark.parametrize("scope,rows", [("all", 4), ("common", 0)])
def test_native_integer_real_and_text_keys_are_separate_groups(runner, scope, rows):
    put(runner, "integers", {"K": pd.Series([1], dtype="Int64"), "Value": ["integer"]})
    put(runner, "reals", {"K": pd.Series([1.0], dtype="Float64"), "Value": ["real"]})
    put(runner, "text", {"K": pd.Series(["1", "001"], dtype="string"), "Value": ["plain", "padded"]})

    outcome = consolidate(runner, ["integers", "reals", "text"], key_scope=scope,
                          prefix_source_columns=True, merge_key_columns=False,
                          source_column_prefixes={"source_1": "Integer", "source_2": "Real", "source_3": "Text"})

    assert outcome.value.row_count == rows
    if scope == "all":
        frame = outcome.value.head(10)
        assert frame["Integer.K"].dropna().tolist() == [1]
        assert frame["Real.K"].dropna().tolist() == [1.0]
        assert frame["Text.K"].dropna().tolist() == ["1", "001"]
        assert scalar_kind(frame["Integer.K"].dropna().iloc[0]) == "integer"
        assert scalar_kind(frame["Real.K"].dropna().iloc[0]) == "real"
        assert frame["Text.Value"].dropna().tolist() == ["plain", "padded"]
    else:
        assert "Nach Regeln ausgeschlossene Datensätze: 4" in outcome.message
    assert_no_staging_tables(runner)


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_output_values_stop_instead_of_coercing_and_source_named_mode_preserves_types(runner, reverse):
    references = []
    for name, key, values in [
        ("integers", "integer", pd.Series([LARGE], dtype="Int64")),
        ("text", "text", pd.Series(["00123"], dtype="string")),
        ("reals", "real", pd.Series([1.25], dtype="Float64")),
    ]:
        references.append(put(runner, name, {"K": [key], "Value": values}))
    before = [reference.head(5) for reference in references]
    names = ["integers", "text", "reals"]
    if reverse:
        names.reverse()

    with pytest.raises(ValueError, match="Datentyp|Spaltentyp|Typ") as failure:
        consolidate(runner, names)
    assert "Value" in str(failure.value)
    assert_no_staging_tables(runner)
    outcome = consolidate(runner, names, prefix_source_columns=True,
                          source_column_prefixes={f"source_{index}": name
                                                  for index, name in enumerate(names, 1)})
    frame = outcome.value.head(10).set_index("K")
    observed = {name: frame.loc[key, name + ".Value"] for name, key in
                [("integers", "integer"), ("text", "text"), ("reals", "real")]}
    assert observed == {"integers": LARGE, "text": "00123", "reals": 1.25}
    assert {name: scalar_kind(value) for name, value in observed.items()} == {
        "integers": "integer", "text": "text", "reals": "real",
    }
    for reference, snapshot in zip(references, before):
        pd.testing.assert_frame_equal(reference.head(5), snapshot)
    assert_no_staging_tables(runner)


def test_semantic_date_datetime_boolean_and_literal_text_require_separate_source_columns(runner):
    native_date = date(2026, 10, 20)
    native_datetime = datetime(2026, 10, 20, 12, 34, 56)
    put(runner, "date", {"K": ["date"], "Value": pd.Series([native_date], dtype=object)})
    put(runner, "datetime", {"K": ["datetime"], "Value": pd.Series([native_datetime], dtype=object)})
    put(runner, "boolean", {"K": ["boolean"], "Value": pd.Series([True], dtype="boolean")})
    put(runner, "text", {"K": ["text"], "Value": pd.Series(["2026-10-20"], dtype="string")})

    with pytest.raises(ValueError, match="Datentyp|Spaltentyp|Typ") as failure:
        consolidate(runner, ["date", "datetime", "boolean", "text"])
    assert "Value" in str(failure.value)
    outcome = consolidate(runner, ["date", "datetime", "boolean", "text"],
                          prefix_source_columns=True,
                          source_column_prefixes={"source_1": "date", "source_2": "datetime",
                                                  "source_3": "boolean", "source_4": "text"})
    frame = outcome.value.head(10).set_index("K")
    observed = {name: frame.loc[name, name + ".Value"]
                for name in ("date", "datetime", "boolean", "text")}
    assert observed == {"date": native_date, "datetime": native_datetime, "boolean": True,
                        "text": "2026-10-20"}
    assert {name: scalar_kind(value) for name, value in observed.items()} == {
        "date": "date", "datetime": "datetime", "boolean": "boolean", "text": "text",
    }


def test_normalized_key_copy_matches_but_unified_key_keeps_original_value_and_type(runner):
    put(runner, "number", {"K": pd.Series([123], dtype="Int64"), "Number": ["native"]})
    put(runner, "text", {"K": pd.Series(["00123"], dtype="string"), "Text": ["padded"]})

    outcome = consolidate(runner, ["number", "text"],
                          key_transformations=["to_string", "remove_leading_zeros"])

    frame = outcome.value.head(5)
    assert outcome.value.row_count == 1
    assert frame["K"].iloc[0] == 123
    assert scalar_kind(frame["K"].iloc[0]) == "integer"
    assert frame[["Number", "Text"]].iloc[0].tolist() == ["native", "padded"]
    assert runner.values["text"].head(5)["K"].tolist() == ["00123"]


@pytest.mark.parametrize("mode,expected,kind", [("first", 1, "integer"), ("last", "1", "text")])
def test_first_last_value_choice_preserves_selected_scalar_type(runner, mode, expected, kind):
    put(runner, "number", {"K": ["same"], "Value": pd.Series([1], dtype="Int64")})
    put(runner, "text", {"K": ["same"], "Value": pd.Series(["1"], dtype="string")})

    outcome = consolidate(runner, ["number", "text"], value_conflict=mode)

    value = outcome.value.head(5)["Value"].iloc[0]
    assert value == expected
    assert scalar_kind(value) == kind


def test_error_policy_treats_same_spelling_in_different_types_as_a_value_conflict(runner):
    number = put(runner, "number", {"K": ["same"], "Value": pd.Series([1], dtype="Int64")})
    text = put(runner, "text", {"K": ["same"], "Value": pd.Series(["1"], dtype="string")})
    snapshots = [number.head(5), text.head(5)]

    with pytest.raises(ValueError, match="Unterschiedliche nicht leere Werte"):
        consolidate(runner, ["number", "text"], value_conflict="error")

    pd.testing.assert_frame_equal(number.head(5), snapshots[0])
    pd.testing.assert_frame_equal(text.head(5), snapshots[1])
    assert_no_staging_tables(runner)


def test_join_unique_is_explicit_text_output_without_changing_original_inputs(runner):
    number = put(runner, "number", {"K": ["same"], "Value": pd.Series([LARGE], dtype="Int64")})
    text = put(runner, "text", {"K": ["same"], "Value": pd.Series(["00123"], dtype="string")})

    outcome = consolidate(runner, ["number", "text"], value_conflict="join_unique",
                          separator_mode="semicolon")

    assert outcome.value.head(5)["Value"].tolist() == [f"{LARGE}; 00123"]
    assert outcome.value.logical_types["Value"] == "text"
    assert number.head(5)["Value"].iloc[0] == LARGE
    assert text.head(5)["Value"].iloc[0] == "00123"
    put(runner, "one_integer", {"K": ["same"], "Value": pd.Series([1], dtype="Int64")})
    put(runner, "one_text", {"K": ["same"], "Value": pd.Series(["1"], dtype="string")})
    typed_unique = consolidate(runner, ["one_integer", "one_text"], value_conflict="join_unique",
                               separator_mode="semicolon")
    assert typed_unique.value.head(5)["Value"].tolist() == ["1; 1"]


def test_source_named_columns_preserve_each_value_and_unified_raw_key(runner):
    put(runner, "number", {"K": pd.Series([123], dtype="Int64"), "Value": pd.Series([LARGE], dtype="Int64")})
    put(runner, "text", {"K": pd.Series(["00123"], dtype="string"), "Value": pd.Series(["00123"], dtype="string")})

    outcome = consolidate(runner, ["number", "text"], prefix_source_columns=True,
                          source_column_prefixes={"source_1": "Number", "source_2": "Text"},
                          key_transformations=["to_string", "remove_leading_zeros"],
                          value_conflict="error")

    frame = outcome.value.head(5)
    assert list(frame.columns) == ["K", "Number.Value", "Text.Value"]
    assert frame.iloc[0].tolist() == [123, LARGE, "00123"]
    assert scalar_kind(frame["K"].iloc[0]) == "integer"
    assert scalar_kind(frame["Number.Value"].iloc[0]) == "integer"
    assert scalar_kind(frame["Text.Value"].iloc[0]) == "text"


def test_casefold_private_column_names_never_override_source_data_or_comparison_keys(runner):
    private_names = ["__REPORTFLOW_CONSOLIDATE_SOURCE_ORDER", "__REPORTFLOW_CONSOLIDATE_ROW_ORDER",
                     "__REPORTFLOW_CONSOLIDATE_SOURCE_LABEL", "__REPORTFLOW_CONSOLIDATE_MISSING_KEY",
                     "__REPORTFLOW_CONSOLIDATE_KEY_0", "__REPORTFLOW_CONSOLIDATE_RAW_KEY_0",
                     "__REPORTFLOW_CONSOLIDATE_KEY_TYPE_0"]
    values = {name: [f"source-{index}"] for index, name in enumerate(private_names)}
    put(runner, "first", {"K": ["A"], **values})
    put(runner, "second", {"K": ["A"], "Other": ["match"]})

    outcome = consolidate(runner, ["first", "second"])

    frame = outcome.value.head(5)
    assert outcome.value.row_count == 1
    assert frame["Other"].tolist() == ["match"]
    for name, expected in values.items():
        assert frame[name].tolist() == expected
    assert_no_staging_tables(runner)


def test_missing_keys_remain_individual_records_without_becoming_duplicate_groups(runner):
    put(runner, "first", {"K": pd.Series([None, None, "A"], dtype="string"), "Value": ["missing-1", "missing-2", "a"]})
    put(runner, "second", {"K": pd.Series([None, "A"], dtype="string"), "Other": ["missing-3", "a-match"]})

    outcome = consolidate(runner, ["first", "second"])

    frame = outcome.value.head(10)
    assert outcome.value.row_count == 4
    assert frame["K"].isna().sum() == 3
    assert frame.loc[frame["K"] == "A", "Other"].tolist() == ["a-match"]
    assert any("Unvollständiger Konsolidierungsschlüssel in 3 Zeile(n)" in warning
               for warning in runner.warnings)
    assert_no_staging_tables(runner)


def test_duplicate_normalized_keys_fail_with_clean_staging_and_unchanged_sources(runner):
    first = put(runner, "first", {"K": ["A"], "Value": ["first"]})
    second = put(runner, "second", {"K": ["A", " a "], "Other": ["match", "duplicate"]})
    snapshots = [first.head(5), second.head(5)]

    with pytest.raises(ValueError, match="Doppelte Schlüssel in Datenquelle 2"):
        consolidate(runner, ["first", "second"], key_transformations=["trim", "lowercase"])

    pd.testing.assert_frame_equal(first.head(5), snapshots[0])
    pd.testing.assert_frame_equal(second.head(5), snapshots[1])
    assert_no_staging_tables(runner)


def test_common_scope_ignores_value_conflicts_in_groups_excluded_from_output(runner):
    put(runner, "first", {"K": ["MATCH", "ONLY_AB"],
                          "Value": pd.Series([pd.NA, 1], dtype="Int64")})
    put(runner, "second", {"K": ["MATCH", "ONLY_AB"],
                           "Value": pd.Series([pd.NA, "1"], dtype="string")})
    put(runner, "third", {"K": ["MATCH"], "Other": ["third"]})

    outcome = consolidate(runner, ["first", "second", "third"], key_scope="common",
                          value_conflict="error")

    frame = outcome.value.head(5)
    assert outcome.value.row_count == 1
    assert frame["K"].tolist() == ["MATCH"]
    assert frame["Value"].isna().all()
    assert frame["Other"].tolist() == ["third"]
    assert "Nach Regeln ausgeschlossene Datensätze: 2" in outcome.message
    assert_no_staging_tables(runner)


@pytest.mark.parametrize("semantic,scope,keys,expected_rows", [
    ("boolean", "all", ("MATCH", "MATCH"), 1),
    ("date", "common", ("A", "B"), 0),
])
def test_null_or_empty_results_keep_homogeneous_declared_semantic_type(
    runner, semantic, scope, keys, expected_rows,
):
    for name, key in zip(("first", "second"), keys):
        if semantic == "boolean":
            reference = put(runner, name, {"K": [key], "Value": pd.Series([pd.NA], dtype="boolean")})
        else:
            table = runner._store().new_name(name)
            runner._store().append_frame(
                table, pd.DataFrame({"K": [key], "Value": pd.Series([None], dtype=object)}),
                create=True, logical_types={"K": "text", "Value": "date"},
            )
            reference = runner._store().ref(table)
            runner.values[name] = reference
        assert reference.logical_types["Value"] == semantic

    outcome = consolidate(runner, ["first", "second"], key_scope=scope)

    assert outcome.value.row_count == expected_rows
    assert outcome.value.logical_types["Value"] == semantic
    frame = outcome.value.head(5)
    assert list(frame.columns) == ["K", "Value"]
    assert frame["Value"].isna().all()
    if semantic == "boolean":
        assert str(frame["Value"].dtype) == "boolean"
    assert_no_staging_tables(runner)
