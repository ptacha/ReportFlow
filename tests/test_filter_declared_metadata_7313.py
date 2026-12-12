"""Fresh declared filter metadata must never inherit stale or guessed types."""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from app.core.filter_metadata import declared_filter_metadata


def task(kind, output, source="", **settings):
    return {"id": output, "type": kind, "name": output, "output": output,
            "inputs": {"source": source} if source else {}, "settings": settings}


def source():
    return task("csv_load", "raw", discovered_columns=["Date", "Other", "Text"])


def convert(operation="to_date", **settings):
    return task("convert_data_type", "typed", "raw",
                rules=[{"column": "Date", "operations": [operation]}], **settings)


@pytest.mark.parametrize("operation,expected", [
    ("to_string", "text"), ("to_integer", "integer"), ("to_float", "float"),
    ("to_boolean", "boolean"), ("to_date", "date"), ("to_datetime", "datetime"),
])
def test_conversion_declares_exact_type_without_reading_data(operation, expected):
    metadata = declared_filter_metadata([source(), convert(operation)])
    assert metadata["raw"] == {"logical_types": {"Date": "text", "Other": "text", "Text": "text"}, "display_formats": {}}
    assert metadata["typed"]["logical_types"]["Date"] == expected
    assert ("Date" in metadata["typed"]["display_formats"]) == (expected in {"date", "datetime"})


def test_current_conversion_edits_change_contract_without_changing_columns():
    steps = [source(), convert("to_datetime", target_date_format="%d.%m.%Y", target_time_format="%H:%M")]
    assert declared_filter_metadata(steps)["typed"]["display_formats"] == {"Date": "%d.%m.%Y %H:%M"}
    steps[1]["settings"].update(target_date_format="%Y/%m/%d %H:%M:%S", target_time_format="%H:%M")
    assert declared_filter_metadata(steps)["typed"]["display_formats"] == {"Date": "%Y/%m/%d %H:%M:%S"}
    steps[1]["settings"]["rules"][0]["operations"] = ["to_string"]
    assert declared_filter_metadata(steps)["typed"]["logical_types"]["Date"] == "text"
    assert declared_filter_metadata(steps)["typed"]["display_formats"] == {}


def test_reconversion_and_row_passthrough_preserve_only_current_contract():
    steps = [source(), convert(), task("filter_rows", "filtered", "typed"), task("sort_rows", "sorted", "filtered"),
             task("deduplicate", "clean", "sorted", deduplication={"removed_output": "removed"})]
    data = declared_filter_metadata(steps)
    for reference in ("filtered", "sorted", "clean", "removed"):
        assert data[reference] == data["typed"]
    steps.append(task("convert_data_type", "text", "clean", rules=[{"column": "Date", "operations": ["to_string"]}]))
    text = declared_filter_metadata(steps)["text"]
    assert text["logical_types"] == {"Date": "text", "Other": "text", "Text": "text"}
    assert text["display_formats"] == {}


def test_replacement_invalidates_affected_targets_but_keeps_unaffected_columns():
    steps = [source(), convert(), task("replace_column_values", "changed", "typed", rules=[
        {"column": "Date", "old_value": "01.10.2026", "new_value": "unknown"},
        {"column": "Text", "target_column": "Copy", "new_value": "x"}])]
    result = declared_filter_metadata(steps)["changed"]
    assert result == {"logical_types": {"Other": "text", "Text": "text"}, "display_formats": {}}


@pytest.mark.parametrize("kind", ["data_join", "append_tables", "unknown_mutation"])
def test_unknown_or_data_dependent_mutation_does_not_claim_a_date(kind):
    mutation = task(kind, "changed", "typed")
    if kind == "data_join":
        mutation["inputs"] = {"left": "typed", "right": "raw"}
    result = declared_filter_metadata([source(), convert(), mutation])["changed"]
    assert result == {"logical_types": {}, "display_formats": {}}


def test_calculation_drops_only_affected_columns_and_concat_drops_removed_sources():
    steps = [source(), convert(), task("calculated_or_conditional_column", "calc", "typed", calculations=[{"name": "Other"}]),
             task("concat_column_values", "joined", "calc", columns=["Date", "Text"], target_column="Joined", keep_source_columns=False)]
    data = declared_filter_metadata(steps)
    assert data["calc"]["logical_types"] == {"Date": "date", "Text": "text"}
    assert data["joined"] == {"logical_types": {"Joined": "text"}, "display_formats": {}}


def test_rejected_conversion_output_keeps_original_source_contract():
    steps = [source(), convert(), task("convert_data_type", "ints", "typed",
             rules=[{"column": "Date", "operations": ["to_integer"]}],
             conversion_error_mode="separate", conversion_error_output="bad")]
    result = declared_filter_metadata(steps)
    assert result["ints"]["logical_types"]["Date"] == "integer"
    assert result["bad"]["logical_types"]["Date"] == "date"
    assert result["bad"]["display_formats"] == {"Date": "%d.%m.%Y"}


def test_excel_selection_and_rename_keep_types_and_formats_without_mutating_steps():
    steps = [source(), convert(), task("excel_export", "book", "typed", sheets=[{
        "input": "source", "sheet_name": "Data", "selected_columns": ["Date"], "rename_columns": {"Date": "Datum"}}])]
    original = copy.deepcopy(steps)
    data = declared_filter_metadata(steps)
    assert data["book"] == {"logical_types": {"Datum": "date"}, "display_formats": {"Datum": "%d.%m.%Y"}}
    assert steps == original


def test_main_window_passes_current_declarations_instead_of_stale_checkpoint(tmp_path):
    from app.excel_compat import preload_openpyxl
    preload_openpyxl()
    from app.ui.main_window import MainWindow

    stale = tmp_path / "old.sqlite"
    stale.write_bytes(b"Not read: columns are already known and runtime types cannot override declarations")
    steps = [source(), convert("to_string")]
    context = SimpleNamespace(current_scenario={"id": "example", "steps": steps},
        repository=SimpleNamespace(latest_run=lambda _: {"pipeline_database": str(stale), "steps": [
            {"step_id": "typed", "checkpoint_table": "old_date_table", "logical_types": {"Date": "date"}}]}),
        _cached_preview_result=lambda *_: None)
    options = MainWindow._available_output_options_before(context, 2)
    typed = next(item for item in options if item["value"] == "typed")
    assert typed["checkpoint_table"] == "old_date_table"
    assert typed["logical_types"] == {"Date": "text", "Other": "text", "Text": "text"}
    assert typed["display_formats"] == {}


@pytest.mark.parametrize("kind,settings", [
    ("convert_data_type", {"rules": 7}),
    ("convert_data_type", {"rules": [{"column": "Date", "operations": 7}]}),
    ("convert_data_type", {"rules": [{"column": "Date", "operations": "to_date"}]}),
    ("replace_column_values", {"rules": {"column": "Date"}}),
    ("calculated_or_conditional_column", {"calculations": 7}),
    ("deduplicate", {"deduplication": 7}),
    ("deduplicate", {"deduplication": {"columns": 7}}),
    ("excel_export", {"sheets": 7}),
    ("excel_export", {"sheets": [{"input": "source", "selected_columns": 7}]}),
    ("excel_export", {"sheets": [{"input": "source", "rename_columns": 7}]}),
    ("csv_load", {"discovered_tables": {"A": 7}}),
])
def test_malformed_nested_settings_yield_unknown_instead_of_crashing(kind, settings):
    malformed = task(kind, "changed", "typed", **settings)
    steps = [source(), convert(), malformed]
    original = copy.deepcopy(steps)
    assert declared_filter_metadata(steps)["changed"] == {"logical_types": {}, "display_formats": {}}
    assert steps == original


def test_invalid_consolidation_mapping_keeps_metadata_optional_and_other_branches_valid():
    bad = task("multi_source_consolidate", "bad", keys=[
        {"left": "Date", "right": "Date"}, {"left": "Date", "right": "Text"}],
        merge_key_columns=True, prefix_source_columns=True)
    bad["inputs"] = {"left": "raw", "right": "raw"}
    steps = [source(), bad, task("filter_rows", "after_bad", "bad"), convert()]
    result = declared_filter_metadata(steps)
    assert result["bad"] == {"logical_types": {}, "display_formats": {}}
    assert result["after_bad"] == {"logical_types": {}, "display_formats": {}}
    assert result["typed"]["logical_types"]["Date"] == "date"
    assert result["typed"]["display_formats"]["Date"] == "%d.%m.%Y"


def test_invalid_join_schema_does_not_throw_or_override_an_explicit_other_conversion():
    bad = task("data_join", "bad", left_columns_mode="selected", left_columns=["Date"],
               right_columns_mode="selected", right_columns=["Date"], right_suffix="")
    bad["inputs"] = {"left": "raw", "right": "raw"}
    result = declared_filter_metadata([source(), bad, convert()])
    assert result["bad"] == {"logical_types": {}, "display_formats": {}}
    assert result["typed"]["logical_types"]["Date"] == "date"
