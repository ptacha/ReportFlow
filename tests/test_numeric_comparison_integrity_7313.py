"""Numeric comparisons preserve ordinary scalar and nullable-array behavior."""
from __future__ import annotations

import pandas as pd

from app.core.numeric_comparison import numeric_equality_mask, numeric_filter_mask


def test_nullable_booleans_keep_existing_numeric_filter_meaning_without_matching_missing_values():
    values = pd.Series([True, False, pd.NA], dtype="boolean")
    assert numeric_filter_mask(values, "greater", "0").tolist() == [True, False, False]
    assert numeric_filter_mask(values, "less_equal", "0").tolist() == [False, True, False]


def test_fractional_comparison_does_not_round_a_long_configured_decimal_to_stored_float():
    values = pd.Series([0.1, pd.NA], dtype="Float64")
    assert numeric_filter_mask(values, "less", "0.100000000000000000001").tolist() == [True, False]
    assert numeric_filter_mask(values, "between", "0.1", "0.1").tolist() == [True, False]


def test_float_replacement_uses_full_configured_decimal_and_keeps_normal_float_literal_matching():
    values = pd.Series([0.1, pd.NA], dtype="Float64")
    assert numeric_equality_mask(values, "0.100000000000000000001").tolist() == [False, False]
    assert numeric_equality_mask(values, "0.1").tolist() == [True, False]
    assert numeric_equality_mask(values, "0,1").tolist() == [True, False]
