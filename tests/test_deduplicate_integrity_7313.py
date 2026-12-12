"""Deduplication preserves rows, source fields, types and its audit outputs."""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from app.disk_table import quote_identifier
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Deduplication integrity"), run_id="dedup_integrity")
    instance._balance_init()
    try:
        yield instance
    finally:
        instance.close()


def put(runner, frame, *, display_formats=None):
    if display_formats:
        name = runner._store().new_name("source")
        runner._store().append_frame(name, frame, create=True, display_formats=display_formats)
        source = runner._store().ref(name)
    else:
        source = runner._store().from_frame(frame, "source")
    runner.values["source"] = source
    return source


def deduplicate(runner, *, columns=("K",), keep="first", empty_duplicates=True, trim=False,
                case_sensitive=True, highlight=True):
    return runner._deduplicate({
        "type": "deduplicate", "inputs": {"source": "source"}, "output": "cleaned",
        "settings": {"deduplication": {
            "columns_mode": "selected", "columns": list(columns), "keep": keep,
            "trim_strings": trim, "case_sensitive": case_sensitive,
            "empty_values_as_duplicates": empty_duplicates,
            "highlight_duplicates_in_cleaned": highlight, "removed_output": "removed",
        }},
    })


def row_ids(runner, table):
    with runner._store().connect() as connection:
        return [int(row[0]) for row in connection.execute(
            f"SELECT row_id FROM {quote_identifier(table)} ORDER BY row_id"
        )]


@pytest.mark.parametrize("uppercase_names", [False, True])
@pytest.mark.parametrize("keep,kept_indexes,highlighted", [
    ("first", [0, 1, 3], [1, 2]), ("last", [2, 3, 4], [1, 3]), ("none", [3], []),
])
def test_reserved_source_names_do_not_control_dedup_rows_or_overwrite_fields(
    runner, uppercase_names, keep, kept_indexes, highlighted,
):
    names = ["__rn", "__cnt", "__source_rowid", "__result_rowid",
             "__reportflow_dedup_source_rowid", "__reportflow_dedup_rank",
             "__reportflow_dedup_count", "__reportflow_dedup_result_rowid"]
    names += [f"{name}_2" for name in names]
    if uppercase_names:
        names = [name.upper() for name in names]
    frame = pd.DataFrame({"K": ["A", "B", "A", "C", "B"],
                          "Number": pd.Series([9007199254740993, None, 2, 3, 4], dtype="Int64"),
                          "Date": [date(2026, 10, 20), None, date(2026, 10, 21), date(2026, 10, 22), None],
                          "Datetime": [datetime(2026, 10, 20, 12, 34, 56), None, None,
                                       datetime(2026, 10, 21, 1, 2, 3), datetime(2026, 10, 22, 0, 0, 0)],
                          "Boolean": pd.Series([True, False, None, True, False], dtype="boolean"),
                          "Decimal": pd.Series([1.234567890123457, None, -2.5, 0.0, 3.0], dtype="Float64"),
                          **{name: [90 + i for i in range(5)] for name in names}})
    source = put(runner, frame, display_formats={"Date": "%d.%m.%Y", "Datetime": "%d.%m.%Y %H:%M:%S"})
    before = source.head(10)

    outcome = deduplicate(runner, keep=keep)

    removed_indexes = [i for i in range(len(before)) if i not in kept_indexes]
    pd.testing.assert_frame_equal(outcome.value.head(10), before.iloc[kept_indexes].reset_index(drop=True))
    pd.testing.assert_frame_equal(outcome.extras["removed"].head(10), before.iloc[removed_indexes].reset_index(drop=True))
    pd.testing.assert_frame_equal(source.head(10), before)
    assert outcome.value.logical_types == outcome.extras["removed"].logical_types == source.logical_types
    assert outcome.value.display_formats == outcome.extras["removed"].display_formats == source.display_formats
    assert row_ids(runner, runner._balance_expectations[outcome.value.table_name]) == [i + 1 for i in kept_indexes]
    if keep == "none":
        assert outcome.value.table_name not in runner._excel_row_highlights
    else:
        assert row_ids(runner, runner._excel_row_highlights[outcome.value.table_name]) == highlighted
    assert not runner._balance_error


@pytest.mark.parametrize("keep", ["first", "last", "none"])
@pytest.mark.parametrize("empty_duplicates", [False, True])
def test_empty_key_identity_cannot_collide_with_literal_sentinel_text(runner, keep, empty_duplicates):
    keys = [None, "__EMPTY_1", "X", "X", "", "__EMPTY_5", "   "]
    source = put(runner, pd.DataFrame({"K": pd.Series(keys, dtype="string"), "Position": range(len(keys))}))
    before = source.head(20)
    groups = [[0, 4, 6], [1], [2, 3], [5]] if empty_duplicates else [[0], [1], [2, 3], [4], [5], [6]]
    kept = sorted(group[0] if keep == "first" else group[-1]
                  for group in groups if keep != "none" or len(group) == 1)

    outcome = deduplicate(runner, keep=keep, empty_duplicates=empty_duplicates)

    removed = [i for i in range(len(keys)) if i not in kept]
    pd.testing.assert_frame_equal(outcome.value.head(20), before.iloc[kept].reset_index(drop=True))
    pd.testing.assert_frame_equal(outcome.extras["removed"].head(20), before.iloc[removed].reset_index(drop=True))
    assert row_ids(runner, runner._balance_expectations[outcome.value.table_name]) == [i + 1 for i in kept]
    pd.testing.assert_frame_equal(source.head(20), before)


@pytest.mark.parametrize("empty_duplicates,expected_positions", [(False, [0, 1, 2, 3, 4]), (True, [0, 1, 3, 4])])
def test_composite_empty_key_tags_do_not_merge_unrelated_nonempty_components(runner, empty_duplicates, expected_positions):
    put(runner, pd.DataFrame({"K": [None, "", "   ", "__EMPTY_1", "valid", "valid"],
                              "Second": ["A", "B", "A", "A", "Z", "Z"], "Position": range(6)}))

    outcome = deduplicate(runner, columns=["K", "Second"], empty_duplicates=empty_duplicates)

    assert outcome.value.head(20)["Position"].tolist() == expected_positions
    assert outcome.extras["removed"].head(20)["Position"].tolist() == [
        i for i in range(6) if i not in expected_positions
    ]


@pytest.mark.parametrize("trim", [False, True])
@pytest.mark.parametrize("case_sensitive", [False, True])
def test_numeric_text_and_real_key_types_stay_distinct_during_text_normalization(runner, trim, case_sensitive):
    source = runner._store().create_as_select("untyped_source", """
        SELECT 1 AS K, 'int-first' AS Label
        UNION ALL SELECT 1.0, 'real'
        UNION ALL SELECT '1', 'text'
        UNION ALL SELECT 1, 'int-last'
        UNION ALL SELECT ' A ', 'padded'
        UNION ALL SELECT 'a', 'lower'
    """)
    runner.values["source"] = source
    before = source.head(20)

    outcome = deduplicate(runner, trim=trim, case_sensitive=case_sensitive)

    expected = ["int-first", "real", "text", "padded"]
    if not trim or case_sensitive:
        expected.append("lower")
    assert outcome.value.head(20)["Label"].tolist() == expected
    removed = ["int-last"] + (["lower"] if trim and not case_sensitive else [])
    assert outcome.extras["removed"].head(20)["Label"].tolist() == removed
    with runner._store().connect() as connection:
        stored_types = connection.execute(
            f"SELECT typeof({quote_identifier(outcome.value.physical_column('K'))}) "
            f"FROM {quote_identifier(outcome.value.table_name)} ORDER BY rowid"
        ).fetchall()
    assert [row[0] for row in stored_types[:3]] == ["integer", "real", "text"]
    pd.testing.assert_frame_equal(source.head(20), before)


@pytest.mark.parametrize("keep,expected", [("first", [0, 1]), ("last", [1, 2]), ("none", [1])])
def test_business_rowid_values_do_not_change_dedup_input_order(runner, keep, expected):
    source = put(runner, pd.DataFrame({"K": ["A", "B", "A"], "rowid": [900, -20, 1],
                                       "_rowid_": [20, 3, -100], "oid": [40, 9, 2], "Position": range(3)}))
    before = source.head(10)

    outcome = deduplicate(runner, keep=keep)

    pd.testing.assert_frame_equal(outcome.value.head(10), before.iloc[expected].reset_index(drop=True))
    pd.testing.assert_frame_equal(source.head(10), before)
    assert row_ids(runner, runner._balance_expectations[outcome.value.table_name]) == [i + 1 for i in expected]
    assert not runner._balance_error
