"""Dates survive storage, row operations and replacements without changing meaning."""
from datetime import date, datetime

import pandas as pd
import pytest

from app.disk_table import RunTableStore
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.mark.parametrize("reverse", [False, True])
def test_datetime_storage_preserves_optional_fractional_seconds(tmp_path, reverse):
    expected = [datetime(2026, 11, 1, 12), datetime(2026, 11, 1, 12, 0, 0, 123456)]
    if reverse:
        expected.reverse()
    with_store = RunTableStore(tmp_path / "values.sqlite")
    try:
        reference = with_store.from_frame(pd.DataFrame({"Stamp": expected}), "stamps")
        assert reference.logical_types["Stamp"] == "datetime"
        assert reference.head(10)["Stamp"].tolist() == expected
        for chunk_size in (1, 2):
            actual = [value for chunk in with_store.iter_chunks(reference, chunk_size=chunk_size)
                      for value in chunk["Stamp"]]
            assert actual == expected
    finally:
        with_store.close()


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths,
                              {"id": "date_types", "name": "Date types", "steps": [], "options": {}})
    instance.chunk_size = 2
    try:
        yield instance
    finally:
        instance.close()


@pytest.mark.parametrize("target", ["", "Copy"])
def test_date_replacement_matches_typed_old_value_before_promotion_to_text(runner, target):
    dates = [date(2026, 12, 31), date(2026, 11, 1), None, date(2026, 12, 31)]
    source = runner._store().from_frame(pd.DataFrame({"Date": dates}), "source")
    runner.values["source"] = source
    result = runner._replace_column_values({
        "type": "replace_column_values", "inputs": {"source": "source"}, "output": "replaced",
        "settings": {"rules": [{"column": "Date", "target_column": target,
                                 "old_value": "31.12.2026", "new_value": "missing"}]},
    })
    column = target or "Date"
    assert result.logical_types[column] == "text"
    values = result.head(10)[column].tolist()
    assert values[:2] == ["missing", "2026-11-01"]
    assert pd.isna(values[2])
    assert values[3] == "missing"
    if target:
        assert result.head(10)["Date"].tolist() == dates


def test_date_replacements_keep_sequential_text_semantics_after_promotion(runner):
    runner.values["source"] = runner._store().from_frame(
        pd.DataFrame({"Date": [date(2026, 12, 31), date(2026, 11, 1)]}), "source")
    result = runner._replace_column_values({
        "type": "replace_column_values", "inputs": {"source": "source"}, "output": "replaced",
        "settings": {"rules": [
            {"column": "Date", "old_value": "31.12.2026", "new_value": "missing"},
            {"column": "Date", "old_value": "missing", "new_value": "unknown"},
        ]},
    })
    assert result.head(10)["Date"].tolist() == ["unknown", "2026-11-01"]


def test_six_types_and_nulls_survive_filter_sort_deduplicate_and_concat(runner):
    original = pd.DataFrame({
        "Text": pd.Series(["002", "001", None, "002", "skip"], dtype="string"),
        "Integer": pd.Series([2, 1, None, 2, 3], dtype="Int64"),
        "Float": pd.Series([2.5, 1.5, None, 2.5, 3.5], dtype="Float64"),
        "Boolean": pd.Series([False, True, None, False, True], dtype="boolean"),
        "Date": [date(2026, 11, 2), date(2026, 11, 1), None,
                 date(2026, 11, 2), date(2026, 11, 3)],
        "Datetime": [datetime(2026, 11, 2, 12, 0, 0, 123456), datetime(2026, 11, 1, 12),
                     None, datetime(2026, 11, 2, 12, 0, 0, 123456), datetime(2026, 11, 3, 12)],
    })
    formats = {"Date": "%d.%m.%Y", "Datetime": "%d.%m.%Y %H:%M:%S.%f"}
    table_name = runner._store().new_name("six_types")
    runner._store().append_frame(table_name, original, create=True, display_formats=formats)
    source = runner._store().ref(table_name)
    runner.values["source"] = source
    expected_types = {"Text": "text", "Integer": "integer", "Float": "float",
                      "Boolean": "boolean", "Date": "date", "Datetime": "datetime"}

    def keep_result(reference, name):
        assert {column: reference.logical_types[column] for column in original} == expected_types
        assert reference.display_formats == formats
        runner.values[name] = reference
        return reference

    keep_result(runner._filter_rows({
        "inputs": {"source": "source"}, "output": "filtered",
        "settings": {"conditions": [{"column": "Text", "operator": "not_equals", "value": "skip"}]},
    }), "filtered")
    keep_result(runner._sort_rows({
        "inputs": {"source": "filtered"}, "output": "sorted",
        "settings": {"columns": [{"column": "Integer", "ascending": True}], "na_position": "last"},
    }), "sorted")
    unique = keep_result(runner._deduplicate({
        "inputs": {"source": "sorted"}, "output": "unique",
        "settings": {"deduplication": {"columns_mode": "all", "keep": "first"}},
    }).value, "unique")
    pd.testing.assert_frame_equal(unique.head(10), original.iloc[[1, 0, 2]].reset_index(drop=True))
    joined_text = keep_result(runner._concat_column_values({
        "inputs": {"source": "unique"}, "output": "concat",
        "settings": {"columns": ["Text", "Integer"], "target_column": "Label",
                     "separator_mode": "custom", "custom_separator": ":"},
    }), "concat")
    assert joined_text.logical_types["Label"] == "text"
    assert joined_text.head(10)["Label"].tolist() == ["001:1", "002:2", ""]


@pytest.mark.parametrize("kind,values,first_old,first_new,second_old", [
    ("date", [date(2026, 1, 1), date(2026, 1, 2)], "01.01.2026", "02.01.2026", "02.01.2026"),
    ("boolean", pd.Series([True, False], dtype="boolean"), "ja", "nein", "nein"),
])
def test_later_text_replacement_does_not_change_earlier_typed_rules(
    runner, kind, values, first_old, first_new, second_old,
):
    runner.values["source"] = runner._store().from_frame(pd.DataFrame({"Value": values}), "source")
    result = runner._replace_column_values({
        "inputs": {"source": "source"}, "output": "replaced",
        "settings": {"rules": [
            {"column": "Value", "old_value": first_old, "new_value": first_new},
            {"column": "Value", "old_value": second_old, "new_value": "X"},
        ]},
    })
    assert result.logical_types["Value"] == "text"
    assert result.head(10)["Value"].tolist() == ["X", "X"]


@pytest.mark.parametrize("kind,series,old,display_format", [
    ("text", pd.Series(["001", "002"], dtype="string"), "001", ""),
    ("integer", pd.Series([1, 2], dtype="Int64"), "1", ""),
    ("float", pd.Series([1.5, 2.5], dtype="Float64"), "1,5", ""),
    ("boolean", pd.Series([True, False], dtype="boolean"), "ja", ""),
    ("date", pd.Series([date(2026, 1, 1), date(2026, 1, 2)]), "01.01.2026", "%d.%m.%Y"),
    ("datetime", pd.Series([datetime(2026, 1, 1, 12), datetime(2026, 1, 2, 12)]),
     "01.01.2026 12:00:00", "%d.%m.%Y %H:%M:%S"),
])
def test_clearing_a_value_preserves_its_nullable_type_and_display_mask(
    runner, kind, series, old, display_format,
):
    store = runner._store()
    table = store.new_name("source")
    formats = {"Value": display_format} if display_format else {}
    store.append_frame(table, pd.DataFrame({"Value": series}), create=True,
                       logical_types={"Value": kind}, display_formats=formats)
    runner.values["source"] = store.ref(table)
    result = runner._replace_column_values({
        "inputs": {"source": "source"}, "output": "cleared",
        "settings": {"rules": [{"column": "Value", "old_value": old, "new_value": ""}]},
    })
    assert result.logical_types["Value"] == kind
    assert result.display_formats == formats
    values = result.head(10)["Value"]
    assert pd.isna(values.iloc[0])
    assert values.iloc[1] == series.iloc[1]
