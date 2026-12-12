"""Numeric filter and replacement comparisons preserve configured digits."""
from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


BIG = 9007199254740993


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Exact comparison matrix"), run_id="numeric_matrix")
    try:
        yield instance
    finally:
        instance.close()


def selected(runner, values, operator, threshold, threshold2=None):
    frame = pd.DataFrame({"N": values})
    before = frame.copy(deep=True)
    mask = runner._condition_mask(frame, {"column": "N", "operator": operator,
                                          "value": threshold, "value2": threshold2})
    pd.testing.assert_frame_equal(frame, before)
    return mask.fillna(False).tolist()


@pytest.mark.parametrize("operator,expected", [
    ("greater", [False, False, True, False]),
    ("greater_equal", [False, True, True, False]),
    ("less", [True, False, False, False]),
    ("less_equal", [True, True, False, False]),
])
def test_ordered_filter_threshold_does_not_round_a_nullable_large_integer(runner, operator, expected):
    assert selected(runner, pd.Series([BIG - 1, BIG, BIG + 1, pd.NA], dtype="Int64"),
                    operator, str(BIG)) == expected


def test_numeric_text_and_scientific_sources_use_exact_inclusive_boundaries(runner):
    values = pd.Series([str(BIG - 1), str(BIG), "9.007199254740994E+15", None, "bad", ""], dtype="string")
    assert selected(runner, values, "between", str(BIG), str(BIG + 1)) == [False, True, True, False, False, False]


def test_numeric_string_filter_can_compare_beyond_signed_64_bit_range(runner):
    values = pd.Series(["-9223372036854775809", "-9223372036854775808",
                        "9223372036854775807", "9223372036854775808"], dtype="string")
    assert selected(runner, values, "between", "-9223372036854775808", "9223372036854775807") == [
        False, True, True, False]


def test_long_fractional_numeric_strings_do_not_collapse_to_one_float(runner):
    values = pd.Series(["0.100000000000000000000", "0.100000000000000000001",
                        "0.100000000000000000002"], dtype="string")
    assert selected(runner, values, "greater", "0.100000000000000000001") == [False, False, True]


def test_literal_equals_keeps_native_nullable_integer_digits(runner):
    assert selected(runner, pd.Series([BIG - 1, BIG, pd.NA], dtype="Int64"),
                    "equals", str(BIG)) == [False, True, False]


@pytest.mark.parametrize("threshold", ["not-a-number", "NaN", "Infinity"])
def test_invalid_configured_numeric_threshold_has_a_clear_filter_error(runner, threshold):
    with pytest.raises(ValueError, match="Filter"):
        selected(runner, pd.Series([1, 2], dtype="Int64"), "greater", threshold)


def test_empty_source_still_validates_the_second_numeric_threshold(runner):
    runner.values["source"] = runner._store().from_frame(
        pd.DataFrame({"N": pd.Series([], dtype="Int64")}), "empty_source")
    with pytest.raises(ValueError, match="Filter"):
        runner._filter_rows({"inputs": {"source": "source"}, "output": "filtered", "settings": {
            "conditions": [{"column": "N", "operator": "between", "value": "1", "value2": "bad"}],
        }})


def replaced(runner, frame, rules):
    source = runner._store().from_frame(frame, "source")
    runner.values["source"] = source
    before = source.head(20)
    result = runner._replace_column_values({
        "inputs": {"source": "source"}, "output": "replaced",
        "settings": {"case_sensitive": True, "rules": rules},
    })
    pd.testing.assert_frame_equal(source.head(20), before)
    return result


def test_typed_integer_replacement_matches_exact_scientific_value_only(runner):
    result = replaced(runner, pd.DataFrame({"N": pd.Series([BIG - 1, BIG, pd.NA], dtype="Int64")}), [
        {"column": "N", "old_value": "9.007199254740993E+15", "new_value": "7"},
    ])
    assert result.logical_types["N"] == "integer"
    values = result.head(20)["N"]
    assert values.iloc[:2].tolist() == [BIG - 1, 7]
    assert pd.isna(values.iloc[2])


def test_real_replacement_does_not_round_the_configured_integer_into_a_different_value(runner):
    original = float(BIG - 1)
    result = replaced(runner, pd.DataFrame({"N": pd.Series([original, pd.NA], dtype="Float64")}), [
        {"column": "N", "old_value": str(BIG), "new_value": "7"},
    ])
    values = result.head(20)["N"]
    assert result.logical_types["N"] == "float"
    assert values.iloc[0] == original
    assert pd.isna(values.iloc[1])


def test_exact_numeric_match_survives_explicit_promotion_of_replacement_output_to_text(runner):
    result = replaced(runner, pd.DataFrame({"N": pd.Series([BIG - 1, BIG, pd.NA], dtype="Int64")}), [
        {"column": "N", "old_value": "9.007199254740993E+15", "new_value": "HIT"},
    ])
    values = result.head(20)["N"]
    assert result.logical_types["N"] == "text"
    assert values.iloc[:2].tolist() == [str(BIG - 1), "HIT"]
    assert pd.isna(values.iloc[2])


def test_text_whole_replacement_keeps_leading_zeros_and_scientific_literals_distinct(runner):
    result = replaced(runner, pd.DataFrame({"N": pd.Series(["00123", "123", "1.23E+2", None], dtype="string")}), [
        {"column": "N", "old_value": "123", "new_value": "plain"},
        {"column": "N", "old_value": "1.23E+2", "new_value": "scientific"},
    ])
    values = result.head(20)["N"]
    assert values.iloc[:3].tolist() == ["00123", "plain", "scientific"]
    assert pd.isna(values.iloc[3])


def test_boolean_and_date_replacement_rules_keep_existing_typed_behavior(runner):
    result = replaced(runner, pd.DataFrame({
        "Flag": pd.Series([True, False], dtype="boolean"),
        "Date": [date(2026, 10, 20), date(2026, 10, 21)],
    }), [{"column": "Flag", "old_value": "ja", "new_value": "nein"},
         {"column": "Date", "old_value": "2026-10-20", "new_value": "2026-10-22"}])
    assert result.logical_types["Flag"] == "boolean"
    assert result.logical_types["Date"] == "date"
    assert result.head(20)["Flag"].tolist() == [False, False]
    assert result.head(20)["Date"].tolist() == [date(2026, 10, 22), date(2026, 10, 21)]


def test_real_replacement_retains_decimal_comma_input_compatibility(runner):
    result = replaced(runner, pd.DataFrame({"N": pd.Series([0.1, 0.2, pd.NA], dtype="Float64")}), [
        {"column": "N", "old_value": "0,1", "new_value": "0,3"},
    ])
    values = result.head(20)["N"]
    assert values.iloc[:2].tolist() == [0.3, 0.2]
    assert pd.isna(values.iloc[2])
