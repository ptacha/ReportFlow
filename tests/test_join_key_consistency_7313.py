"""JOIN matching, duplicate control and unmatched reports use the same keys."""
from __future__ import annotations

import copy
from datetime import date, datetime

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("JOIN key consistency"), run_id="join_keys")
    try:
        yield instance
    finally:
        instance.close()


def put(runner, name, keys, label):
    frame = pd.DataFrame({"K": keys, label: [f"{label}_{index}" for index in range(len(keys))]})
    ref = runner._store().from_frame(frame, name)
    runner.values[name] = ref
    return ref


def join(runner, *, mode="expand", kind="left", transformations=(), extra_settings=None):
    settings = {
        "keys": [{"left_column": "K", "right_column": "K",
                  "left_transformations": list(transformations), "right_transformations": list(transformations)}],
        "join_type": kind,
        "multiple_matches": mode,
        "unmatched_output": "left_unmatched",
        "right_unmatched_output": "right_unmatched",
    }
    settings.update(extra_settings or {})
    return runner._data_join({"type": "data_join", "inputs": {"left": "L", "right": "R"},
                              "output": "joined", "settings": settings})


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode", ["expand", "first", "last", "error"])
def test_native_numeric_text_keys_do_not_gain_matches_from_sql_affinity(runner, reverse, mode):
    integer_keys = pd.Series([123], dtype="Int64")
    text_keys = pd.Series(["00123", "123"], dtype="string")
    left = put(runner, "L", text_keys if reverse else integer_keys, "LeftRecord")
    right = put(runner, "R", integer_keys if reverse else text_keys, "RightRecord")
    left_before, right_before = left.head(10), right.head(10)

    outcome = join(runner, mode=mode, kind="outer")

    assert outcome.value.row_count == 3
    result = outcome.value.head(10)
    assert not (result["LeftRecord"].notna() & result["RightRecord"].notna()).any()
    assert outcome.extras["left_unmatched"].row_count == left.row_count
    assert outcome.extras["right_unmatched"].row_count == right.row_count
    assert outcome.message == "Übereinstimmung: 0.00%"
    pd.testing.assert_frame_equal(left.head(10), left_before)
    pd.testing.assert_frame_equal(right.head(10), right_before)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind", ["inner", "left", "right", "outer"])
def test_join_modes_keep_the_expected_unmatched_rows_without_type_coercion(runner, reverse, kind):
    integer_keys = pd.Series([123], dtype="Int64")
    text_keys = pd.Series(["00123", "123"], dtype="string")
    left = put(runner, "L", text_keys if reverse else integer_keys, "LeftRecord")
    right = put(runner, "R", integer_keys if reverse else text_keys, "RightRecord")

    outcome = join(runner, kind=kind)

    assert outcome.value.row_count == {"inner": 0, "left": left.row_count,
                                       "right": right.row_count, "outer": 3}[kind]
    assert outcome.extras["left_unmatched"].row_count == left.row_count
    assert outcome.extras["right_unmatched"].row_count == right.row_count


@pytest.mark.parametrize("mode", ["expand", "first", "last", "error"])
def test_explicit_to_string_matches_plain_text_without_removing_leading_zeros(runner, mode):
    left = put(runner, "L", pd.Series([123], dtype="Int64"), "LeftRecord")
    right = put(runner, "R", pd.Series(["00123", "123"], dtype="string"), "RightRecord")

    outcome = join(runner, mode=mode, kind="outer", transformations=["to_string"])

    assert outcome.value.row_count == 2
    matched = outcome.value.head(10).dropna(subset=["LeftRecord", "RightRecord"])
    assert matched["RightRecord"].tolist() == ["RightRecord_1"]
    assert outcome.extras["left_unmatched"].row_count == 0
    assert outcome.extras["right_unmatched"].head(10)["K"].tolist() == ["00123"]
    assert outcome.message == "Übereinstimmung: 100.00%"
    assert left.head(10)["K"].tolist() == [123]
    assert right.head(10)["K"].tolist() == ["00123", "123"]


@pytest.mark.parametrize("mode,expected", [("expand", ["RightRecord_0", "RightRecord_1"]),
                                           ("first", ["RightRecord_0"]),
                                           ("last", ["RightRecord_1"]),
                                           ("error", None)])
def test_explicit_normalization_duplicate_policy_agrees_with_matching(runner, mode, expected):
    put(runner, "L", pd.Series([123], dtype="Int64"), "LeftRecord")
    right = put(runner, "R", pd.Series(["00123", "123"], dtype="string"), "RightRecord")
    right_before = right.head(10)
    if mode == "error":
        with pytest.raises(ValueError, match="Doppelte Schlüssel"):
            join(runner, mode=mode, transformations=["remove_leading_zeros"])
    else:
        outcome = join(runner, mode=mode, transformations=["remove_leading_zeros"])
        assert outcome.value.head(10)["RightRecord"].tolist() == expected
        assert outcome.extras["left_unmatched"].row_count == 0
        assert outcome.message == "Übereinstimmung: 100.00%"
    pd.testing.assert_frame_equal(right.head(10), right_before)


@pytest.mark.parametrize("left_value,right_value,transformations,expected_matches", [
    (123, 123.0, (), 0),
    (9007199254740993, float(9007199254740992), (), 0),
    (9007199254740993, 9007199254740993, (), 1),
    (9007199254740993, "9007199254740993", (), 0),
    (9007199254740993, "9007199254740993", ("to_string",), 1),
    (9007199254740993, "9007199254740992", ("to_string",), 0),
])
def test_numeric_comparison_and_explicit_conversion_do_not_round_large_integer_keys(
    runner, left_value, right_value, transformations, expected_matches,
):
    left = put(runner, "L", pd.Series([left_value], dtype=object), "LeftRecord")
    right = put(runner, "R", pd.Series([right_value], dtype=object), "RightRecord")
    left_before, right_before = copy.deepcopy(left.head(10)), copy.deepcopy(right.head(10))

    outcome = join(runner, kind="inner", transformations=transformations)

    assert outcome.value.row_count == expected_matches
    assert outcome.extras["left_unmatched"].row_count == 1 - expected_matches
    assert outcome.extras["right_unmatched"].row_count == 1 - expected_matches
    pd.testing.assert_frame_equal(left.head(10), left_before)
    pd.testing.assert_frame_equal(right.head(10), right_before)


@pytest.mark.parametrize("native_value,text_value", [
    (date(2026, 10, 20), "2026-10-20"),
    (datetime(2026, 10, 20, 12, 34, 56), "2026-10-20 12:34:56"),
])
@pytest.mark.parametrize("transformations,expected_matches", [((), 0), (("to_string",), 1)])
def test_date_keys_need_explicit_text_conversion_before_matching_literal_text(
    runner, native_value, text_value, transformations, expected_matches,
):
    left = put(runner, "L", pd.Series([native_value], dtype=object), "LeftRecord")
    right = put(runner, "R", pd.Series([text_value], dtype="string"), "RightRecord")
    left_before, right_before = left.head(10), right.head(10)

    outcome = join(runner, kind="inner", transformations=transformations)

    assert outcome.value.row_count == expected_matches
    assert outcome.extras["left_unmatched"].row_count == 1 - expected_matches
    assert outcome.extras["right_unmatched"].row_count == 1 - expected_matches
    pd.testing.assert_frame_equal(left.head(10), left_before)
    pd.testing.assert_frame_equal(right.head(10), right_before)


@pytest.mark.parametrize("transformations,expected_matches", [((), 0), (("to_string",), 1)])
def test_boolean_and_integer_keys_are_distinct_until_explicit_conversion(runner, transformations, expected_matches):
    put(runner, "L", pd.Series([True], dtype="boolean"), "LeftRecord")
    put(runner, "R", pd.Series([1], dtype="Int64"), "RightRecord")

    outcome = join(runner, kind="inner", transformations=transformations)

    assert outcome.value.row_count == expected_matches


@pytest.mark.parametrize("mode", ["expand", "first", "last", "error"])
def test_untyped_numeric_key_storage_classes_remain_distinct_for_duplicate_policy(runner, mode):
    put(runner, "L", pd.Series([123], dtype="Int64"), "LeftRecord")
    right = runner._store().create_as_select(
        "right_untyped", "SELECT 123 AS K, 'integer' AS RightRecord UNION ALL SELECT 123.0, 'real'",
    )
    runner.values["R"] = right

    outcome = join(runner, mode=mode, kind="outer")

    assert outcome.value.row_count == 2
    matched = outcome.value.head(10).dropna(subset=["LeftRecord", "RightRecord"])
    assert matched["RightRecord"].tolist() == ["integer"]
    assert outcome.extras["left_unmatched"].row_count == 0
    assert outcome.extras["right_unmatched"].head(10)["RightRecord"].tolist() == ["real"]


def test_logical_float_keys_match_same_native_real_type_without_metadata(runner):
    put(runner, "L", pd.Series([123.0], dtype="Float64"), "LeftRecord")
    runner.values["R"] = runner._store().create_as_select(
        "right_untyped_real", "SELECT 123.0 AS K, 'native-real' AS RightRecord",
    )

    outcome = join(runner, mode="error", kind="inner")

    assert outcome.value.row_count == 1
    assert outcome.value.head(5)["RightRecord"].tolist() == ["native-real"]


def test_missing_keys_never_match_or_trigger_duplicate_policy_but_zero_is_valid(runner):
    left = put(runner, "L", pd.Series(["0", None, "", "   ", "A"], dtype="string"), "LeftRecord")
    right = put(runner, "R", pd.Series(["000", None, "", " ", "A"], dtype="string"), "RightRecord")

    outcome = join(runner, mode="error", kind="outer", transformations=["remove_leading_zeros"])

    assert outcome.value.row_count == 8
    matched = outcome.value.head(20).dropna(subset=["LeftRecord", "RightRecord"])
    assert set(zip(matched["LeftRecord"], matched["RightRecord"])) == {
        ("LeftRecord_0", "RightRecord_0"), ("LeftRecord_4", "RightRecord_4"),
    }
    assert outcome.extras["left_unmatched"].head(10)["LeftRecord"].tolist() == [
        "LeftRecord_1", "LeftRecord_2", "LeftRecord_3",
    ]
    assert outcome.extras["right_unmatched"].head(10)["RightRecord"].tolist() == [
        "RightRecord_1", "RightRecord_2", "RightRecord_3",
    ]
    assert outcome.message == "Übereinstimmung: 40.00%"
    assert left.row_count == right.row_count == 5


@pytest.mark.parametrize("uppercase_names", [False, True])
@pytest.mark.parametrize("mode,chosen", [("first", 0), ("last", 1)])
def test_source_columns_matching_private_join_aliases_keep_their_values(runner, uppercase_names, mode, chosen):
    reserved = ["__reportflow_join_left_0", "__reportflow_join_right_0",
                "__reportflow_join_left_type_0", "__reportflow_join_right_type_0",
                "__reportflow_join_type_0", "__reportflow_join_order", "__reportflow_join_rank", "__rn"]
    # Also occupy the first collision fallback to exercise repeated disambiguation.
    reserved += [f"{name}_2" for name in reserved]
    if uppercase_names:
        reserved = [name.upper() for name in reserved]
    left_frame = pd.DataFrame({"K": ["A"], **{name: [f"left:{name}"] for name in reserved}})
    right_frame = pd.DataFrame({"K": ["A", "A"], **{
        name: [f"first:{name}", f"last:{name}"] for name in reserved
    }})
    left = runner._store().from_frame(left_frame, "L")
    right = runner._store().from_frame(right_frame, "R")
    runner.values.update(L=left, R=right)
    left_before, right_before = left.head(5), right.head(5)

    outcome = join(runner, mode=mode)

    assert outcome.value.row_count == 1
    row = outcome.value.head(5).iloc[0]
    for name in reserved:
        assert row[name] == f"left:{name}"
        assert row[f"{name}_right"] == right_frame[name].iloc[chosen]
    pd.testing.assert_frame_equal(left.head(5), left_before)
    pd.testing.assert_frame_equal(right.head(5), right_before)


@pytest.mark.parametrize("mode,expected", [("first", "first"), ("last", "last")])
def test_business_rowid_column_does_not_change_first_last_input_order(runner, mode, expected):
    left_frame = pd.DataFrame({"K": ["A"], "rowid": [10], "LeftRecord": ["left"]})
    right_frame = pd.DataFrame({"K": ["A", "A"], "rowid": [99, -5], "RightRecord": ["first", "last"]})
    left = runner._store().from_frame(left_frame, "L")
    right = runner._store().from_frame(right_frame, "R")
    runner.values.update(L=left, R=right)
    left_before, right_before = left.head(5), right.head(5)

    outcome = join(runner, mode=mode)

    assert outcome.value.row_count == 1
    row = outcome.value.head(5).iloc[0]
    assert row["RightRecord"] == expected
    assert row["rowid"] == 10
    assert row["rowid_right"] == (99 if mode == "first" else -5)
    pd.testing.assert_frame_equal(left.head(5), left_before)
    pd.testing.assert_frame_equal(right.head(5), right_before)


def test_digits_only_normalization_keeps_numeric_zero_as_a_valid_key(runner):
    put(runner, "L", pd.Series([0], dtype="Int64"), "LeftRecord")
    put(runner, "R", pd.Series(["0"], dtype="string"), "RightRecord")

    outcome = join(runner, mode="error", transformations=["digits_only"])

    assert outcome.value.row_count == 1
    assert outcome.value.head(5)["RightRecord"].tolist() == ["RightRecord_0"]
    assert outcome.message == "Übereinstimmung: 100.00%"


@pytest.mark.parametrize("transformation", ["to_string", "trim", "uppercase"])
def test_explicit_text_normalization_matches_the_full_source_float_representation(runner, transformation):
    value = 1.234567890123457
    left = put(runner, "L", pd.Series([value], dtype="Float64"), "LeftRecord")
    right = put(runner, "R", pd.Series([str(value)], dtype="string"), "RightRecord")
    left_before, right_before = left.head(5), right.head(5)

    outcome = join(runner, mode="error", kind="inner", transformations=[transformation])

    assert outcome.value.row_count == 1
    assert outcome.extras["left_unmatched"].row_count == 0
    assert outcome.extras["right_unmatched"].row_count == 0
    assert outcome.value.head(5)["K"].iloc[0] == value
    pd.testing.assert_frame_equal(left.head(5), left_before)
    pd.testing.assert_frame_equal(right.head(5), right_before)


@pytest.mark.parametrize("transformation", ["to_string", "trim", "uppercase"])
def test_explicit_text_normalization_keeps_close_float_values_distinct(runner, transformation):
    first, second = 1.234567890123456, 1.234567890123457
    assert first != second
    put(runner, "L", pd.Series([first], dtype="Float64"), "LeftRecord")
    put(runner, "R", pd.Series([second], dtype="Float64"), "RightRecord")

    outcome = join(runner, mode="error", kind="inner", transformations=[transformation])

    assert outcome.value.row_count == 0
    assert outcome.extras["left_unmatched"].head(5)["K"].iloc[0] == first
    assert outcome.extras["right_unmatched"].head(5)["K"].iloc[0] == second


@pytest.mark.parametrize("second_transformations,expected_matches", [((), 0), (("to_string",), 1)])
def test_each_component_of_a_composite_key_requires_matching_types(runner, second_transformations, expected_matches):
    left = runner._store().from_frame(pd.DataFrame({
        "K": pd.Series(["A"], dtype="string"), "Second": pd.Series([123], dtype="Int64"), "LeftRecord": ["left"],
    }), "L")
    right = runner._store().from_frame(pd.DataFrame({
        "K": pd.Series(["A"], dtype="string"), "Second": pd.Series(["123"], dtype="string"), "RightRecord": ["right"],
    }), "R")
    runner.values.update(L=left, R=right)

    outcome = join(runner, mode="error", kind="inner", extra_settings={"keys": [
        {"left_column": "K", "right_column": "K", "left_transformations": [], "right_transformations": []},
        {"left_column": "Second", "right_column": "Second", "left_transformations": list(second_transformations),
         "right_transformations": list(second_transformations)},
    ]})

    assert outcome.value.row_count == expected_matches
    assert outcome.extras["left_unmatched"].row_count == 1 - expected_matches
    assert outcome.extras["right_unmatched"].row_count == 1 - expected_matches
