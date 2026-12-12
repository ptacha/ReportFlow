"""Calculations preserve exact integers and report invalid arithmetic explicitly."""
from __future__ import annotations

import math
import re

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


LARGE = 9007199254740993
INT_MIN = -(2**63)
INT_MAX = 2**63 - 1


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Calculation integrity"), run_id="calculation_integrity")
    try:
        yield instance
    finally:
        instance.close()


def put(runner, frame, name="source"):
    reference = runner._store().from_frame(frame, name)
    runner.values[name] = reference
    return reference


def column(name="A", operation=""):
    return {"kind": "column", "column": name, "operation": operation}


def constant(value, operation=""):
    return {"kind": "constant", "value": value, "operation": operation}


def calculate(runner, rows, *, source="source", name="Result"):
    return runner._calculated_or_conditional_columns({
        "type": "calculated_or_conditional_column", "inputs": {"source": source},
        "output": "calculated", "settings": {"calculations": [{"name": name, "rows": rows}]},
    })


def assert_context(error, row):
    message = str(error.value)
    assert "Result" in message
    assert re.search(rf"\b(?:Eingabezeile|Quellzeile|Zeile)[^\d]{{0,20}}{row}\b", message, re.IGNORECASE), message
    return message


@pytest.mark.parametrize("value", [str(LARGE), "9.007199254740993E+15"])
def test_integral_constants_do_not_round_before_integer_addition(runner, value):
    source = put(runner, pd.DataFrame({"A": pd.Series([2], dtype="Int64")}))
    original = source.head(5)

    result = calculate(runner, [column(operation="add"), constant(value)])

    assert result.logical_types["Result"] == "integer"
    assert result.head(5)["Result"].tolist() == [LARGE + 2]
    pd.testing.assert_frame_equal(source.head(5), original)


def test_numeric_zero_constant_is_a_value_not_a_missing_setting(runner):
    put(runner, pd.DataFrame({"A": [1, 2]}))

    result = calculate(runner, [constant(0)])

    assert result.logical_types["Result"] == "integer"
    assert result.head(5)["Result"].tolist() == [0, 0]


def test_nullable_integer_arithmetic_preserves_all_large_digits(runner):
    source = put(runner, pd.DataFrame({"A": pd.Series([LARGE, pd.NA, -LARGE], dtype="Int64")}))
    original = source.head(5)

    result = calculate(runner, [column(operation="add"), constant("0")])

    actual = result.head(5)["Result"]
    assert result.logical_types["Result"] == "integer"
    assert str(actual.dtype) == "Int64"
    assert actual.iloc[0] == LARGE
    assert pd.isna(actual.iloc[1])
    assert actual.iloc[2] == -LARGE
    pd.testing.assert_frame_equal(source.head(5), original)


@pytest.mark.parametrize("value,operation,operand", [
    (INT_MAX, "add", "1"), (INT_MIN, "sub", "1"), (INT_MIN, "mul", "-1"),
])
def test_signed_integer_overflow_is_an_error_instead_of_wrapping(runner, value, operation, operand):
    source = put(runner, pd.DataFrame({"A": pd.Series([value], dtype="Int64")}))
    original = source.head(5)

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation=operation), constant(operand)])

    message = assert_context(error, 1)
    assert "Ganzzahl" in message or "Überlauf" in message
    pd.testing.assert_frame_equal(source.head(5), original)


def test_intermediate_integer_overflow_is_not_hidden_by_a_later_subtraction(runner):
    put(runner, pd.DataFrame({"A": pd.Series([INT_MAX], dtype="Int64")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation="add"), constant("1", "sub"), constant("1")])

    assert_context(error, 1)


def test_division_by_zero_reports_the_result_column_and_input_row(runner):
    put(runner, pd.DataFrame({"A": pd.Series([10, 20], dtype="Int64"),
                              "B": pd.Series([2, 0], dtype="Int64")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column("A", "div"), column("B")])

    message = assert_context(error, 2)
    assert "Null" in message or "null" in message or "0" in message


@pytest.mark.parametrize("invalid", ["bad", "1,5", "NaN"])
def test_nonempty_invalid_numeric_values_do_not_silently_become_empty(runner, invalid):
    source = put(runner, pd.DataFrame({"A": pd.Series(["10", invalid], dtype="string")}))
    original = source.head(5)

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation="add"), constant("1")])

    assert_context(error, 2)
    pd.testing.assert_frame_equal(source.head(5), original)


def test_invalid_operand_is_not_hidden_by_a_missing_other_operand(runner):
    put(runner, pd.DataFrame({"A": pd.Series([pd.NA], dtype="Int64"),
                              "B": pd.Series(["bad"], dtype="string")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column("A", "add"), column("B")])

    assert_context(error, 1)


def test_nonfinite_numeric_input_is_reported_explicitly(runner):
    put(runner, pd.DataFrame({"A": pd.Series([math.inf], dtype="Float64")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation="add"), constant("1")])

    assert_context(error, 1)


def test_nonfinite_arithmetic_result_is_not_replaced_with_an_empty_cell(runner):
    put(runner, pd.DataFrame({"A": pd.Series([1e308], dtype="Float64")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation="mul"), constant("2")])

    assert_context(error, 1)


@pytest.mark.parametrize("literal", [str(LARGE), str(LARGE) + ".0", "9.007199254740993e15"])
def test_large_integer_text_requires_explicit_integer_conversion_before_exact_calculation(runner, literal):
    source = put(runner, pd.DataFrame({"A": pd.Series([literal], dtype="string")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation="add"), constant("0")])

    assert "Ganzzahl" in assert_context(error, 1)
    typed = runner._convert_data_types({
        "inputs": {"source": "source"}, "output": "typed",
        "settings": {"rules": [{"column": "A", "operations": ["to_integer"]}]},
    })
    runner.values["typed"] = typed
    exact = calculate(runner, [column(operation="add"), constant("0")], source="typed")
    assert exact.logical_types["Result"] == "integer"
    assert exact.head(5)["Result"].tolist() == [LARGE]
    assert source.head(5)["A"].tolist() == [literal]


@pytest.mark.parametrize("literal,expected", [("4.0", 4.0), ("1e100", 1e100)])
def test_numeric_text_keeps_float_results_when_the_existing_float_contract_is_safe(runner, literal, expected):
    put(runner, pd.DataFrame({"A": pd.Series([literal], dtype="string")}))

    result = calculate(runner, [column(operation="add"), constant("0")])

    assert result.logical_types["Result"] == "float"
    assert str(result.head(5)["Result"].dtype) == "Float64"
    assert result.head(5)["Result"].tolist() == [expected]


def test_calculation_order_remains_left_to_right(runner):
    put(runner, pd.DataFrame({"A": [1]}))

    result = calculate(runner, [constant("2", "add"), constant("3", "mul"), constant("4")])

    assert result.logical_types["Result"] == "integer"
    assert result.head(5)["Result"].tolist() == [20]


def test_fractional_constants_and_division_keep_the_existing_float_result_contract(runner):
    put(runner, pd.DataFrame({"A": pd.Series([3, 4], dtype="Int64")}))

    result = calculate(runner, [column(operation="add"), constant("0,5", "div"), constant("2")])

    assert result.logical_types["Result"] == "float"
    assert str(result.head(5)["Result"].dtype) == "Float64"
    assert result.head(5)["Result"].tolist() == [1.75, 2.25]


def test_later_chunk_error_reports_the_global_input_row(runner):
    runner.chunk_size = 500
    source = put(runner, pd.DataFrame({"A": pd.Series(["1"] * 501 + ["bad"], dtype="string")}))

    with pytest.raises(ValueError) as error:
        calculate(runner, [column(operation="add"), constant("1")])

    assert_context(error, 502)
    assert source.row_count == 502
    assert source.head(503)["A"].tolist() == ["1"] * 501 + ["bad"]


def test_legitimate_missing_values_propagate_even_with_a_zero_divisor(runner):
    put(runner, pd.DataFrame({"A": pd.Series(["10", "", "   ", pd.NA], dtype="string"),
                              "B": pd.Series(["2", "0", "0", "0"], dtype="string")}))

    result = calculate(runner, [column("A", "div"), column("B")])

    actual = result.head(5)["Result"]
    assert result.logical_types["Result"] == "float"
    assert actual.iloc[0] == 5.0
    assert actual.iloc[1:].isna().all()
