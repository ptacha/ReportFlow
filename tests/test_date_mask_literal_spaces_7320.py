"""Custom date/time masks retain literal spaces through typed data and output."""
from __future__ import annotations

import copy
import csv
from datetime import date, datetime

import pandas as pd
import pytest

from app.core.data_audit import audit_frame
from app.core.types import coerce_scalar_to_logical_type, coerce_series_to_logical_type
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.preview_data import prepare_preview_frame
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Literal date masks")
    current = ScenarioRunner(repository, paths, scenario, run_id="literal_dates")
    try:
        yield current
    finally:
        current.close()


@pytest.mark.parametrize("text,mask,kind,expected", [
    (" 06.11.2026 ", " %d.%m.%Y ", "date", date(2026, 11, 6)),
    (" 14:25 ", " %H:%M ", "datetime", pd.Timestamp(1900, 1, 1, 14, 25)),
    (" 06.11.2026   14:25 ", " %d.%m.%Y   %H:%M ", "datetime", pd.Timestamp(2026, 11, 6, 14, 25)),
])
def test_custom_source_mask_edges_are_literal(text, mask, kind, expected):
    result = coerce_series_to_logical_type(pd.Series([text, None]), kind, date_format=mask, errors="raise")
    assert result.iloc[0] == expected
    assert pd.isna(result.iloc[1])
    assert coerce_scalar_to_logical_type(text, kind, date_format=mask) == expected


def test_fallback_mask_keeps_its_own_literal_edges():
    result = coerce_series_to_logical_type(
        pd.Series(["06/11/2026", " 06.11.2026 "]), "date",
        date_format="%d/%m/%Y", fallback_date_formats=[" %d.%m.%Y "], errors="raise",
    )
    assert result.tolist() == [date(2026, 11, 6), date(2026, 11, 6)]


def test_typed_and_iso_dates_remain_valid_with_padded_custom_mask():
    result = coerce_series_to_logical_type(
        pd.Series([date(2026, 11, 6), "2026-11-07"], dtype=object), "date",
        date_format=" %d.%m.%Y ", errors="raise",
    )
    assert result.tolist() == [date(2026, 11, 6), date(2026, 11, 7)]


def test_normal_numeric_and_implicit_date_whitespace_handling_is_unchanged():
    assert coerce_scalar_to_logical_type(" 5,0 ", "float", decimal_separator=",") == 5.0
    assert coerce_scalar_to_logical_type(" 06.11.2026 ", "date") == date(2026, 11, 6)
    assert coerce_scalar_to_logical_type(" 2026-11-06 14:25:00 ", "datetime") == pd.Timestamp(2026, 11, 6, 14, 25)
    assert coerce_scalar_to_logical_type("06.11.2026", "date", date_format="%d.%m.%Y") == date(2026, 11, 6)


def test_preview_preserves_target_edges_without_changing_typed_input():
    frame = pd.DataFrame({"Datum": [date(2026, 11, 6), None],
                          "Zeit": [datetime(2026, 11, 6, 14, 25), pd.NaT]})
    preview = prepare_preview_frame(frame, display_formats={"Datum": " %d.%m.%Y ", "Zeit": " %H:%M "})
    assert preview["Datum"].tolist() == [" 06.11.2026 ", ""]
    assert preview["Zeit"].tolist() == [" 14:25 ", ""]
    assert frame.iloc[0]["Datum"] == date(2026, 11, 6)
    assert frame.iloc[0]["Zeit"] == pd.Timestamp(2026, 11, 6, 14, 25)


@pytest.mark.parametrize("operation,input_text,expected,display", [
    ("to_date", " 06.11.2026 ", date(2026, 11, 6), " %Y/%m/%d "),
    ("to_datetime", " 06.11.2026   14:25 ", datetime(2026, 11, 6, 14, 25), " %Y/%m/%d   %H:%M "),
])
def test_conversion_sqlite_preview_csv_and_excel_keep_custom_masks(runner, tmp_path, operation, input_text, expected, display):
    original = runner._persist_tabular_value(pd.DataFrame({"ID": ["001"], "Datum": [input_text]}), "source")
    runner.values["source"] = original
    settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
    settings.update({"rules": [{"column": "Datum", "operations": [operation]}],
                     "source_date_format": " %d.%m.%Y ", "source_time_format": " %H:%M ",
                     "target_date_format": " %Y/%m/%d ", "target_time_format": " %H:%M ",
                     "conversion_error_mode": "error"})
    converted = runner._convert_data_types({"id": "convert", "output": "converted",
                                            "inputs": {"source": "source"}, "settings": settings})
    assert converted.logical_types["Datum"] == ("date" if operation == "to_date" else "datetime")
    assert converted.head(1).iloc[0]["Datum"] == expected
    assert converted.display_formats["Datum"] == display
    copied = runner._store().copy(converted, "copied")
    assert copied.display_formats["Datum"] == display
    rendered = expected.strftime(display)
    assert runner._table_head(copied, 10).iloc[0]["Datum"] == rendered
    completed = {"steps": [{"step_id": "convert", "status": "success", "checkpoint_table": copied.table_name}]}
    runner._attach_last_preview(completed)
    assert completed["preview_frame"].iloc[0]["Datum"] == rendered
    runner.values["converted"] = copied
    columns = ["ID", "Datum"]
    exported = runner._csv_row_export({"id": "csv", "output": "csv", "inputs": {"source": "converted"},
        "settings": {**copy.deepcopy(STEP_TEMPLATES["csv_row_export"]), "selected_columns": columns,
                     "selected_columns_order": columns, "filename_column": "ID"}})
    with (exported.result_file / "001.csv").open(encoding="utf-8-sig", newline="") as handle:
        assert list(csv.reader(handle, delimiter=";")) == [columns, ["001", rendered]]
    output = tmp_path / "literal.xlsx"
    excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel_settings.update({"output_file_name": str(output), "overwrite": True, "include_run_info": False,
        "sheets": [{"input": "source", "sheet_name": "Datum", "selected_columns": ["Datum"],
                    "selected_columns_order": ["Datum"], "rename_columns": {}}]})
    runner._excel_export({"id": "excel", "type": "excel_export", "output": "excel",
                          "inputs": {"source": "converted"}, "settings": excel_settings})
    workbook = import_openpyxl().load_workbook(output, data_only=True)
    try:
        cell = workbook["Datum"]["A2"]
        expected_datetime = datetime.combine(expected, datetime.min.time()) if operation == "to_date" else expected
        assert cell.value == expected_datetime
        assert cell.number_format == (" yyyy/mm/dd " if operation == "to_date" else " yyyy/mm/dd   hh:mm ")
    finally:
        workbook.close()
    assert original.head(1).iloc[0]["Datum"] == input_text


@pytest.mark.parametrize("operator,value", [("starts_with", " "), ("ends_with", " "), ("length_equals", "12")])
def test_text_filter_uses_untrimmed_date_presentation(runner, operator, value):
    frame = pd.DataFrame({"Datum": [date(2026, 11, 6)]})
    condition = {"column": "Datum", "operator": operator, "value": value}
    padded = runner._condition_mask(frame, condition, logical_types={"Datum": "date"},
                                    display_formats={"Datum": " %d.%m.%Y "})
    plain = runner._condition_mask(frame, condition, logical_types={"Datum": "date"},
                                   display_formats={"Datum": "%d.%m.%Y"})
    assert padded.tolist() == [True]
    assert plain.tolist() == [False]


def test_strict_date_audit_checks_literal_display_edges():
    frame = pd.DataFrame({"Datum": [date(2026, 11, 6)]})
    rules = [{"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"}]
    padded = audit_frame(frame, rules, "Prüfung", display_formats={"Datum": " %d.%m.%Y "})
    plain = audit_frame(frame, rules, "Prüfung", display_formats={"Datum": "%d.%m.%Y"})
    assert " 06.11.2026 " in padded.iloc[0]["Prüfung"]
    assert plain.iloc[0]["Prüfung"] == ""

