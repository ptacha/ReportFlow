from datetime import datetime

import pandas as pd

from app.date_formatting import (
    format_datetime_value,
    normalize_datetime_parse_format,
    validate_datetime_format,
)
from app.runner import ScenarioRunner
from app.core.types import coerce_series_to_logical_type


def test_no_padding_tokens_are_valid_and_portable_for_parsing():
    mask = "%d.%m.%Y %#H:%#M:%#S"
    validate_datetime_format(mask, "Testformat")
    assert normalize_datetime_parse_format(mask) == "%d.%m.%Y %H:%M:%S"


def test_no_padding_tokens_render_without_leading_zero():
    value = datetime(2026, 6, 2, 4, 7, 5)
    assert format_datetime_value(value, "%#H:%#M:%#S") == "4:7:5"
    assert format_datetime_value(value, "%#I:%M %p") == "4:07 AM"


def test_standard_parse_tokens_accept_unpadded_time_values():
    series = pd.Series(["02.06.2026 4:7:5"])
    result = coerce_series_to_logical_type(
        series,
        "datetime",
        date_format="%d.%m.%Y %H:%M:%S",
        errors="raise",
    )
    assert result.iloc[0].hour == 4
    assert result.iloc[0].minute == 7
    assert result.iloc[0].second == 5


def test_excel_number_format_supports_ampm_and_no_padding():
    assert ScenarioRunner._excel_number_format("%#H:%#M:%#S") == "h:m:s"
    assert ScenarioRunner._excel_number_format("%#I:%M %p") == "h:mm AM/PM"
