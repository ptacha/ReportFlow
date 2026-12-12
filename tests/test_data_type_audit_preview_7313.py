"""Preview blanks must agree with missing pipeline/export values."""
from __future__ import annotations

from decimal import Decimal
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from app.preview_data import prepare_preview_frame, preview_cell_text, preview_safe_value


@pytest.mark.parametrize("value", [None, pd.NA, np.nan, np.float64("nan"), pd.NaT,
                                   np.datetime64("NaT"), Decimal("NaN")])
def test_missing_scalar_is_rendered_as_blank(value):
    assert preview_safe_value(value) is None
    assert preview_cell_text(value) == ""


@pytest.mark.parametrize("value", ["nan", "NaN", "NaT", "<NA>", "00123"])
def test_literal_source_text_resembling_missing_value_is_preserved(value):
    assert preview_safe_value(value) == value
    assert preview_cell_text(value) == value


def test_missing_float_and_datetime_are_blank_without_changing_pipeline_frame():
    source = pd.DataFrame({
        "Amount": [1.5, np.nan],
        "When": [pd.Timestamp("2026-11-01 12:34:56"), pd.NaT],
        "Count": pd.Series([7, pd.NA], dtype="Int64"),
        "Code": ["00123", "NaT"],
    })
    original = source.copy(deep=True)

    preview = prepare_preview_frame(source)

    assert [preview_cell_text(value) for value in preview.iloc[1]] == ["", "", "", "NaT"]
    assert preview.loc[0, "Amount"] == 1.5
    assert preview.loc[0, "When"] == pd.Timestamp("2026-11-01 12:34:56")
    assert preview.loc[0, "Count"] == 7
    assert type(preview.loc[0, "Count"]) is int
    assert preview.loc[0, "Code"] == "00123"
    pd.testing.assert_frame_equal(source, original)

    formatted = prepare_preview_frame(source, display_formats={"When": "%d.%m.%Y %H:%M:%S"})
    assert formatted.loc[0, "When"] == "01.11.2026 12:34:56"
    assert preview_cell_text(formatted.loc[1, "When"]) == ""
    pd.testing.assert_frame_equal(source, original)


@pytest.mark.parametrize("logical_type,values,new_value,display_format,expected", [
    ("date", [date(2026, 11, 1), date(2026, 11, 2)], "2026-11-03", "%d.%m.%Y",
     ["03.11.2026", "02.11.2026"]),
    ("datetime", [datetime(2026, 11, 1, 12, 34, 56), datetime(2026, 11, 2, 23, 45, 1)],
     "2026-11-03 01:02:03", "%d.%m.%Y %H:%M:%S", ["03.11.2026 01:02:03", "02.11.2026 23:45:01"]),
])
def test_replacement_new_date_column_preserves_display_format(
    tmp_path, logical_type, values, new_value, display_format, expected,
):
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository

    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths,
                            {"id": "preview_replacement", "name": "Preview", "steps": [], "options": {}})
    try:
        store = runner._store()
        table = store.new_name("date_source")
        store.append_frame(table, pd.DataFrame({"Date": values}), create=True,
                           logical_types={"Date": logical_type}, display_formats={"Date": display_format})
        source = store.ref(table)
        runner.values["source"] = source

        result = runner._replace_column_values({
            "id": "replace", "type": "replace_column_values", "output": "replaced",
            "inputs": {"source": "source"},
            "settings": {"rules": [{"column": "Date", "target_column": "DateCopy",
                                     "old_value": str(values[0]), "new_value": new_value}]},
        })

        assert result.logical_types["DateCopy"] == logical_type
        assert result.display_formats["DateCopy"] == display_format
        assert runner._table_head(result, 10)["DateCopy"].tolist() == expected
        reopened = store.ref(result.table_name)
        assert reopened.display_formats["DateCopy"] == display_format
        assert runner._table_head(reopened, 10)["DateCopy"].tolist() == expected
        assert source.display_formats == {"Date": display_format}
    finally:
        runner.close()
