"""The saved XLSX is authoritative for values; verified styles survive for previews."""
from __future__ import annotations

import copy
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.preview_data import prepare_preview_frame
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "roundtrip_7109", "name": "Preview Excel", "steps": [], "options": {}}
    instance = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="roundtrip_7109")
    try:
        yield instance
    finally:
        instance.close()


def _convert(runner: ScenarioRunner):
    source = runner._store().from_frame(pd.DataFrame({
        "Datum": ["07.02.2026", "08.02.2026"],
        "Zeitpunkt": ["07.02.2026 14:30:05", "08.02.2026 01:02:03"],
        "Nummer": ["00123", "00456"],
        "Textcode": ["00123", "00456"],
    }), "source_7109")
    runner.values["source_7109"] = source
    settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
    settings.update(
        rules=[
            {"column": "Datum", "operations": ["to_date"]},
            {"column": "Zeitpunkt", "operations": ["to_datetime"]},
            {"column": "Nummer", "operations": ["to_integer"]},
        ],
        source_date_format="%d.%m.%Y",
        target_date_format="%Y/%m/%d",
        source_time_format="%H:%M:%S",
        target_time_format="%H:%M:%S",
        conversion_error_mode="error",
    )
    converted = runner._convert_data_types({
        "id": "convert", "type": "convert_data_type", "name": "Konvertierung",
        "inputs": {"source": "source_7109"}, "output": "converted_7109", "settings": settings,
    })
    runner.values["converted_7109"] = converted
    return converted


def _export(runner: ScenarioRunner, converted, *, renamed=True):
    columns = ["Datum", "Zeitpunkt", "Nummer", "Textcode"]
    rename = {"Datum": "DatumNeu", "Zeitpunkt": "ZeitNeu"} if renamed else {}
    return runner._excel_export({
        "id": "export", "type": "excel_export", "name": "Excel",
        "inputs": {"source": "converted_7109"}, "output": "excel_7109",
        "settings": {
            "output_file_name": "converted_7109.xlsx", "overwrite": True,
            "include_run_info": False,
            "sheets": [{"input": "source", "sheet_name": "Daten",
                        "selected_columns": columns, "rename_columns": rename}],
        },
    })


def test_excel_preview_reuses_verified_saved_styles_without_changing_types(runner):
    converted = _convert(runner)
    assert converted.logical_types["Nummer"] == "integer"
    assert converted.display_formats == {"Datum": "%Y/%m/%d", "Zeitpunkt": "%Y/%m/%d %H:%M:%S"}
    outcome = _export(runner, converted)
    saved = outcome.value
    assert list(saved.columns) == ["DatumNeu", "ZeitNeu", "Nummer", "Textcode"]
    assert saved.display_formats == {"DatumNeu": "%Y/%m/%d", "ZeitNeu": "%Y/%m/%d %H:%M:%S"}
    assert saved.logical_types["Nummer"] == "integer"
    assert saved.logical_types["Textcode"] == "text"

    workbook = import_openpyxl().load_workbook(outcome.result_file, read_only=True, data_only=True)
    try:
        sheet = workbook["Daten"]
        assert sheet["A2"].number_format == "yyyy/mm/dd"
        assert sheet["B2"].number_format == "yyyy/mm/dd hh:mm:ss"
        assert sheet["C2"].number_format == "0"
        assert sheet["C2"].value == 123
        assert sheet["D2"].value == "00123"
    finally:
        workbook.close()

    unformatted = runner._store().head(saved, 10)
    assert not isinstance(unformatted.iloc[0]["DatumNeu"], str)
    assert unformatted.iloc[0]["Nummer"] == 123
    assert unformatted.iloc[0]["Textcode"] == "00123"
    preview = runner._table_head(saved, 10)
    assert preview.loc[0, "DatumNeu"] == "2026/02/07"
    assert preview.loc[0, "ZeitNeu"] == "2026/02/07 14:30:05"
    assert str(preview.loc[0, "Nummer"]) == "123"
    assert preview.loc[0, "Textcode"] == "00123"

    # The same display mask must also be available after reopening the SQLite
    # checkpoint, not just in the live step preview.
    checkpoint = runner._store().ref(saved.table_name)
    assert checkpoint.display_formats == saved.display_formats
    checkpoint_preview = prepare_preview_frame(runner._store().head(checkpoint, 10), 10,
                                               display_formats=checkpoint.display_formats)
    assert checkpoint_preview.loc[0, "DatumNeu"] == "2026/02/07"


def test_excel_sheet_does_not_inherit_date_format_if_saved_style_differs(runner, tmp_path):
    book = import_openpyxl().Workbook()
    sheet = book.active
    sheet.title = "Daten"
    sheet.append(["Datum"])
    sheet.append([datetime(2026, 2, 7)])
    sheet["A2"].number_format = "mm/dd/yyyy"
    path = tmp_path / "different.xlsx"
    book.save(path)
    book.close()
    read_book = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        result = runner._excel_materialize_saved_sheet(
            read_book["Daten"], 1, expected_rows=1,
            expected_display_formats={"Datum": "%d.%m.%Y"},
        )
    finally:
        read_book.close()
    assert "Datum" not in result.display_formats
    assert result.row_count == 1


def test_integer_key_conversion_and_key_text_normalization_are_independent(runner):
    # Numeric conversion is a data operation. Textkonvertierung changes only
    # the comparison expression and must not destroy the integer source type.
    sources = []
    for i, values in enumerate((["00123"], ["123"], ["000123"]), 1):
        table = runner._store().from_frame(pd.DataFrame({f"Key_{i}": values}), f"input_{i}")
        runner.values[f"raw_{i}"] = table
        converted = runner._convert_data_types({
            "id": f"convert_{i}", "type": "convert_data_type", "output": f"int_{i}",
            "inputs": {"source": f"raw_{i}"},
            "settings": {
                "rules": [{"column": f"Key_{i}", "operations": ["to_integer"]}],
                "conversion_error_mode": "error", "decimal_separator": ",", "thousands_separator": "",
            },
        })
        assert converted.logical_types[f"Key_{i}"] == "integer"
        runner.values[f"int_{i}"] = converted
        sources.append(converted)
    outcome = runner._multi_source_consolidate({
        "id": "combine", "type": "multi_source_consolidate", "output": "shared",
        "inputs": {"source_1": "int_1", "source_2": "int_2", "source_3": "int_3"},
        "settings": {
            "keys": [{"source_1": "Key_1", "source_2": "Key_2", "source_3": "Key_3"}],
            "merge_key_columns": True, "key_scope": "all", "value_conflict": "first",
            "key_transformations": ["to_string", "trim"],
        },
    })
    assert outcome.value.row_count == 1
    assert outcome.value.logical_types["Key_1"] == "integer"
    assert outcome.value.head(10).iloc[0]["Key_1"] == 123


def test_each_saved_sheet_retains_its_own_verified_date_mask(runner):
    store = runner._store()
    table_a, table_b = store.new_name("date_source_a"), store.new_name("date_source_b")
    store.append_frame(table_a, pd.DataFrame({"Datum": [date(2026, 2, 7)], "Name": ["A"]}),
                       create=True, logical_types={"Datum": "date", "Name": "text"},
                       display_formats={"Datum": "%d.%m.%Y"})
    store.append_frame(table_b, pd.DataFrame({"Datum": [date(2026, 2, 7)], "Name": ["B"]}),
                       create=True, logical_types={"Datum": "date", "Name": "text"},
                       display_formats={"Datum": "%Y/%m/%d"})
    source_a, source_b = store.ref(table_a), store.ref(table_b)
    runner.values["date_input_a"] = source_a
    runner.values["date_input_b"] = source_b
    outcome = runner._excel_export({
        "id": "export_multi", "type": "excel_export", "name": "Excel",
        "output": "dated_sheets", "inputs": {"source": "date_input_a", "sheet_2": "date_input_b"},
        "settings": {
            "output_file_name": "multiple_dates.xlsx", "overwrite": True,
            "include_run_info": False,
            "sheets": [
                {"input": "source", "sheet_name": "Deutsch", "selected_columns": ["Datum", "Name"]},
                {"input": "sheet_2", "sheet_name": "ISO", "selected_columns": ["Datum", "Name"]},
            ],
        },
    })
    first = outcome.value
    second = outcome.extras["dated_sheets__sheet_2"]
    assert first.display_formats == {"Datum": "%d.%m.%Y"}
    assert second.display_formats == {"Datum": "%Y/%m/%d"}
    assert runner._table_head(first, 5).loc[0, "Datum"] == "07.02.2026"
    assert runner._table_head(second, 5).loc[0, "Datum"] == "2026/02/07"
    assert first.row_count == second.row_count == 1
