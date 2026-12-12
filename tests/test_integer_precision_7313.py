"""Integer values remain exact across storage, conversion and exported CSV rows."""
from __future__ import annotations

import copy
import csv
from numbers import Integral
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.conversion_errors import conversion_error_diagnostic_columns
from app.core.types import coerce_series_to_logical_type, restore_series_type, scalar_to_text
from app.disk_table import RunTableStore, quote_identifier
from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


LARGE = 9007199254740993
MINIMUM = -(2**63)
MAXIMUM = 2**63 - 1
VALUES = [LARGE, None, LARGE + 2, MINIMUM, MAXIMUM]


def plain(values):
    return [None if pd.isna(value) else value for value in values]


@pytest.fixture
def store(tmp_path):
    value = RunTableStore(tmp_path / "precision.sqlite", chunk_size=100)
    try:
        yield value
    finally:
        value.close()


@pytest.mark.parametrize("reader", [
    "ref_head", "store_head", "chunks", "column", "columns", "iloc_slice", "iloc_rows", "equals",
])
def test_nullable_signed_integer_reads_are_exact(store, reader):
    original = pd.DataFrame({
        "Amount": pd.Series(VALUES, dtype="Int64"),
        "Label": pd.Series(["a", "b", "c", "d", "e"], dtype="string"),
    })
    reference = store.from_frame(original, "exact")
    with store.connect() as connection:
        raw = connection.execute(
            f"SELECT {quote_identifier(reference.physical_column('Amount'))} "
            f"FROM {quote_identifier(reference.table_name)} ORDER BY rowid"
        ).fetchall()
    assert [row[0] for row in raw] == VALUES
    if reader == "equals":
        assert reference.equals(original)
        return
    if reader == "ref_head":
        observed = reference.head(20)["Amount"]
    elif reader == "store_head":
        observed = store.head(reference, 20)["Amount"]
    elif reader == "chunks":
        observed = pd.concat([chunk["Amount"] for chunk in store.iter_chunks(reference, chunk_size=2)])
    elif reader == "column":
        observed = reference["Amount"]
    elif reader == "columns":
        observed = reference[["Amount", "Label"]]["Amount"]
    elif reader == "iloc_slice":
        observed = reference.iloc[0:5]["Amount"]
    else:
        observed = [reference.iloc[index]["Amount"] for index in range(len(VALUES))]
        assert reference.iloc[-1]["Amount"] == MAXIMUM
    assert plain(observed) == VALUES
    assert all(isinstance(value, Integral) for value in observed if not pd.isna(value))


def test_untyped_sqlite_values_keep_integer_real_and_text_storage_classes(store):
    table = store.new_name("mixed_sqlite")
    expected = [LARGE, None, 3.25, "00123", LARGE + 2, MAXIMUM, MINIMUM]
    with store.connect() as connection:
        connection.execute(f"CREATE TABLE {quote_identifier(table)} (Value BLOB)")
        connection.executemany(
            f"INSERT INTO {quote_identifier(table)} (Value) VALUES (?)",
            [(value,) for value in expected],
        )
    reference = store.ref(table)
    assert reference.logical_types == {}
    observed = plain(reference.head(20)["Value"])
    assert observed == expected
    assert isinstance(observed[0], Integral)
    assert isinstance(observed[2], float)
    assert isinstance(observed[3], str)
    chunks = [value for chunk in store.iter_chunks(reference, chunk_size=2) for value in chunk["Value"]]
    assert plain(chunks) == expected
    assert plain(reference["Value"]) == expected


def test_integer_row_selection_does_not_promote_integer_id_to_float(store):
    reference = store.from_frame(pd.DataFrame({
        "ID": pd.Series([LARGE, MAXIMUM], dtype="Int64"),
        "Amount": pd.Series([1.5, 2.5], dtype="Float64"),
    }), "numeric_row")
    assert reference.iloc[0]["ID"] == LARGE
    assert isinstance(reference.iloc[0]["ID"], Integral)
    assert reference.iloc[-1]["ID"] == MAXIMUM
    assert reference.iloc[0]["Amount"] == 1.5


def test_restoring_integer_strings_keeps_digits_and_coerces_non_numeric_values():
    source = pd.Series([str(LARGE), None, str(MAXIMUM), "not a number"], dtype=object,
                       index=[4, 8, 12, 16], name="ID")
    observed = restore_series_type(source, "integer")
    assert plain(observed) == [LARGE, None, MAXIMUM, None]
    assert observed.index.tolist() == source.index.tolist()
    assert observed.name == source.name


@pytest.mark.parametrize("value", [str(MINIMUM - 1), str(MAXIMUM + 1), f"{LARGE}.5"])
def test_restoring_integer_rejects_overflow_and_fractions(value):
    with pytest.raises(ValueError):
        restore_series_type(pd.Series([value, None], dtype=object), "integer")


@pytest.mark.parametrize("value", [float(2**60), np.float64(2**60), float(MINIMUM)])
def test_exact_integral_float_values_keep_their_binary_integer_value(value):
    source = pd.Series([value, None], dtype=object)
    expected = [int(value), None]
    assert plain(coerce_series_to_logical_type(source, "integer", errors="raise")) == expected
    assert plain(restore_series_type(source, "integer")) == expected


@pytest.mark.parametrize("decimal,thousands,raw", [
    (".", "", [str(LARGE), None, str(MINIMUM), str(MAXIMUM), "9.007199254740995e15"]),
    (",", ".", ["9.007.199.254.740.993,0", "", str(MINIMUM), str(MAXIMUM), "9.007.199.254.740.995"]),
])
def test_integer_conversion_parses_exact_values_and_separators(decimal, thousands, raw):
    source = pd.Series(raw, dtype="string", index=[10, 20, 30, 40, 50], name="Amount")
    observed = coerce_series_to_logical_type(
        source, "integer", decimal_separator=decimal, thousands_separator=thousands, errors="raise",
    )
    assert plain(observed) == [LARGE, None, MINIMUM, MAXIMUM, LARGE + 2]
    assert observed.index.tolist() == source.index.tolist()
    assert str(observed.dtype) == "Int64"


@pytest.mark.parametrize("value", [str(MINIMUM - 1), str(MAXIMUM + 1), "not a number", "Infinity", "NaN"])
def test_invalid_integer_values_are_coerced_or_rejected_without_overflow(value):
    source = pd.Series([str(LARGE), value, None], dtype="string")
    observed = coerce_series_to_logical_type(source, "integer", errors="coerce")
    assert plain(observed) == [LARGE, None, None]
    with pytest.raises(ValueError):
        coerce_series_to_logical_type(source, "integer", errors="raise")


@pytest.mark.parametrize("action,expected", [
    ("round", [LARGE + 1, -LARGE - 1]),
    ("floor", [LARGE, -LARGE - 1]),
    ("ceil", [LARGE + 1, -LARGE]),
    ("truncate", [LARGE, -LARGE]),
])
def test_integer_decimal_actions_do_not_round_large_values_through_float(action, expected):
    source = pd.Series([f"{LARGE}.5", f"-{LARGE}.5"], dtype="string")
    observed = coerce_series_to_logical_type(
        source, "integer", integer_decimal_action=action, errors="raise",
    )
    assert observed.tolist() == expected


@pytest.mark.parametrize("value", [LARGE, MAXIMUM, MINIMUM, np.int64(LARGE), np.uint64(MAXIMUM)])
def test_integer_to_text_preserves_every_digit(value):
    assert scalar_to_text(value) == str(value)
    converted = coerce_series_to_logical_type(pd.Series([value, None], dtype=object), "text")
    assert plain(converted) == [str(value), None]


def test_separated_conversion_errors_preserve_integer_ids_next_to_float_values(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Typed conversion precision")
    runner = ScenarioRunner(repository, paths, scenario, run_id="typed_precision")
    try:
        source = pd.DataFrame({
            "ID": pd.Series([LARGE, pd.NA, LARGE + 2], dtype="Int64"),
            "Amount": pd.Series([1.5, 2.5, 3.5], dtype="Float64"),
        })
        runner.values["raw"] = runner._store().from_frame(source, "typed_source")
        settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
        settings.update(rules=[{"column": "Amount", "operations": ["to_integer"]}],
                        conversion_error_mode="separate", conversion_error_output="invalid")
        outcome = runner._convert_data_types({
            "id": "convert", "name": "Convert", "type": "convert_data_type", "output": "clean",
            "inputs": {"source": "raw"}, "settings": settings,
        })
        assert outcome.value.row_count == 0
        errors = outcome.extras["invalid"].head(5)
        diagnostics = conversion_error_diagnostic_columns(source.columns)
        assert plain(errors["ID"]) == [LARGE, None, LARGE + 2]
        assert errors["Amount"].tolist() == [1.5, 2.5, 3.5]
        assert errors[diagnostics["value"]].tolist() == ["1.5", "2.5", "3.5"]
        assert errors[diagnostics["column"]].tolist() == ["Amount", "Amount", "Amount"]
    finally:
        runner.close()


def test_real_csv_pipeline_preserves_exact_integer_null_and_business_text(tmp_path):
    source = tmp_path / "source.csv"
    input_rows = [
        ["large", str(LARGE), "yes", "00123"],
        ["empty", "", "yes", "00000"],
        ["larger", str(LARGE + 2), "yes", "business text"],
        ["maximum", str(MAXIMUM), "yes", "max"],
        ["minimum", str(MINIMUM), "yes", "min"],
        ["bad", "not a number", "yes", "invalid business value"],
        ["fraction", "1,5", "yes", "fraction business value"],
        ["excluded", "123", "no", "not selected"],
    ]
    with source.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(["ID", "Amount", "Keep", "Note"])
        writer.writerows(input_rows)
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Integer precision")

    def task(kind, output, previous=None, **overrides):
        settings = copy.deepcopy(STEP_TEMPLATES[kind])
        settings.update(overrides)
        return {"id": output, "name": output, "type": kind, "output": output,
                "inputs": {"source": previous} if previous else {}, "settings": settings}

    scenario["steps"] = [
        task("csv_load", "raw", file=str(source), csv_format_mode="manual", encoding="utf-8-sig",
             delimiter=";", header_mode="first_row", discovered_columns=["ID", "Amount", "Keep", "Note"]),
        task("convert_data_type", "typed", "raw", rules=[{"column": "Amount", "operations": ["to_integer"]}],
             conversion_error_mode="separate", conversion_error_output="invalid"),
        task("filter_rows", "selected", "typed", conditions=[
            {"column": "Keep", "operator": "equals", "value": "yes"}], keep_matches=True),
        task("sort_rows", "sorted", "selected", columns=[{"column": "Amount", "ascending": True}], na_position="last"),
        task("csv_row_export", "exported", "sorted", filename_column="ID",
             selected_columns=["ID", "Amount", "Note"], selected_columns_order=["ID", "Amount", "Note"]),
    ]
    runner = ScenarioRunner(repository, paths, scenario, run_id="precision", output_stamp="precision")
    try:
        result = runner.run()
        assert result["status"] == "warning", result
        observed = drop_internal_provenance(runner.values["sorted"].head(20))
        assert observed["ID"].tolist() == ["minimum", "large", "larger", "maximum", "empty"]
        assert plain(observed["Amount"]) == [MINIMUM, LARGE, LARGE + 2, MAXIMUM, None]
        invalid = runner.values["invalid"].head(20)
        assert invalid["ID"].tolist() == ["bad", "fraction"]
        assert invalid["Amount"].tolist() == ["not a number", "1,5"]
        assert invalid["Note"].tolist() == ["invalid business value", "fraction business value"]
        exported = {}
        for path in repository.results_dir(scenario["id"]).rglob("*.csv"):
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle, delimiter=";"))
            assert rows[0] == ["ID", "Amount", "Note"]
            exported[path.stem] = rows[1]
        assert exported == {
            "minimum": ["minimum", str(MINIMUM), "min"],
            "large": ["large", str(LARGE), "00123"],
            "larger": ["larger", str(LARGE + 2), "business text"],
            "maximum": ["maximum", str(MAXIMUM), "max"],
            "empty": ["empty", "", "00000"],
        }
    finally:
        runner.close()
