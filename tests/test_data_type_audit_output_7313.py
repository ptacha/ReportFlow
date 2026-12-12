"""An XLSX boundary keeps compatible logical types and rejects value loss."""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.excel_export_preflight import validate_excel_value
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "d", tmp_path / "d/s", tmp_path / "d/l", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    value = ScenarioRunner(ScenarioRepository(paths), paths,
                           {"id": "dt", "name": "Types", "steps": [], "options": {}}, run_id="dt")
    try:
        yield value
    finally:
        value.close()


def export_frame(runner, frame, *, rename=None, preview=False):
    runner.preview_mode = preview
    runner.values["source"] = runner._store().from_frame(frame, "source")
    return runner._excel_export({
        "id": "export", "type": "excel_export", "name": "Excel", "output": "exported",
        "inputs": {"source": "source"},
        "settings": {
            "output_file_name": "types.xlsx", "overwrite": True, "include_run_info": False,
            "sheets": [{"input": "source", "sheet_name": "Data",
                        "selected_columns": list(frame.columns), "rename_columns": rename or {}}],
        },
    })


@pytest.mark.parametrize("preview", [False, True])
def test_excel_retains_declared_types_for_compatible_saved_values(runner, preview):
    frame = pd.DataFrame({
        "WholeFloat": pd.Series([1.0, None, 2.0], dtype="Float64"),
        "Date": [date(2026, 11, 1), None, date(2026, 11, 2)],
        "Integer": pd.Series([123, None, -42], dtype="Int64"),
        "Boolean": pd.Series([True, None, False], dtype="boolean"),
        "NullInteger": pd.Series([None] * 3, dtype="Int64"),
        "NullBoolean": pd.Series([None] * 3, dtype="boolean"),
        "NullText": pd.Series([None] * 3, dtype="string"),
        "Text": pd.Series(["00123", "=1+1", ""], dtype="string"),
    })
    outcome = export_frame(runner, frame, rename={"WholeFloat": "Amount", "Date": "Day"}, preview=preview)
    expected = {"Amount": "float", "Day": "date", "Integer": "integer", "Boolean": "boolean",
                "NullInteger": "integer", "NullBoolean": "boolean", "NullText": "text", "Text": "text"}
    assert outcome.value.logical_types == expected
    saved = outcome.value.head(10)
    assert str(saved["Amount"].dtype) == "Float64"
    assert saved["Day"].tolist() == frame["Date"].tolist()
    assert saved["Text"].tolist() == ["00123", "=1+1", ""]
    assert str(saved["NullInteger"].dtype) == "Int64"
    assert str(saved["NullBoolean"].dtype) == "boolean"
    assert str(saved["NullText"].dtype) == "string"
    assert runner._store().ref(outcome.value.table_name).logical_types == expected


def test_empty_typed_result_retains_column_types(runner):
    outcome = export_frame(runner, pd.DataFrame({
        "Integer": pd.Series([], dtype="Int64"),
        "Float": pd.Series([], dtype="Float64"),
        "Boolean": pd.Series([], dtype="boolean"),
        "Text": pd.Series([], dtype="string"),
    }))
    assert outcome.value.row_count == 0
    assert outcome.value.logical_types == {"Integer": "integer", "Float": "float",
                                            "Boolean": "boolean", "Text": "text"}


def test_empty_text_and_null_remain_distinct_in_saved_workbook_source(runner):
    outcome = export_frame(runner, pd.DataFrame({"ID": ["a", "b", "c"],
                                                 "Text": pd.Series(["", None, "00123"], dtype="string")}))
    text = outcome.value.head(10)["Text"]
    assert text.iloc[0] == ""
    assert pd.isna(text.iloc[1])
    assert text.iloc[2] == "00123"


def test_type_hints_never_replace_or_coerce_incompatible_saved_values(runner, tmp_path):
    openpyxl = import_openpyxl()
    path = tmp_path / "saved.xlsx"
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.append(["Fraction", "Text", "When", "Mixed"])
    worksheet.append([1.25, "00123", datetime(2026, 11, 1, 14, 30), True])
    worksheet.append([2, "00234", datetime(2026, 11, 2), 12])
    workbook.save(path)
    workbook.close()
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        saved = runner._excel_materialize_saved_sheet(
            workbook.active, 1, expected_rows=2,
            expected_logical_types={"Fraction": "integer", "Text": "float", "When": "date", "Mixed": "integer"},
        )
    finally:
        workbook.close()
    assert saved.logical_types == {"Fraction": "float", "Text": "text", "When": "datetime"}
    data = saved.head(10)
    assert data["Fraction"].tolist() == [1.25, 2.0]
    assert data["Text"].tolist() == ["00123", "00234"]
    assert data["When"].iloc[0] == pd.Timestamp("2026-11-01 14:30:00")


@pytest.mark.parametrize("value,message", [
    (datetime(2026, 11, 1, 12, 34, 56, 123456), "Millisekunde"),
    (datetime(2026, 11, 1, 12, 34, 56, 1), "Millisekunde"),
    (date(1899, 12, 30), "01.01.1900"),
    (date(1899, 12, 31), "01.01.1900"),
])
def test_lossy_dates_are_rejected_before_publishing_xlsx(runner, value, message):
    target = runner.repository.results_dir(runner.scenario_id) / "types.xlsx"
    with pytest.raises(ValueError, match=message) as caught:
        export_frame(runner, pd.DataFrame({"Value": [value]}))
    assert "Data" in str(caught.value) and "A2" in str(caught.value)
    assert "Text umwandeln" in str(caught.value)
    assert not target.exists()


def test_rejected_export_does_not_replace_existing_workbook(runner):
    target = runner.repository.results_dir(runner.scenario_id) / "types.xlsx"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"existing workbook")
    with pytest.raises(ValueError, match="Millisekunde"):
        export_frame(runner, pd.DataFrame({"Value": [datetime(2026, 11, 1, microsecond=1)]}))
    assert target.read_bytes() == b"existing workbook"


def test_explicit_text_preserves_dates_and_precise_timestamps(runner):
    values = ["1899-12-30", "2026-11-01 12:34:56.123456789"]
    outcome = export_frame(runner, pd.DataFrame({"Value": pd.Series(values, dtype="string")}))
    assert outcome.value.logical_types == {"Value": "text"}
    assert outcome.value.head(10)["Value"].tolist() == values


def test_millisecond_timestamp_passes_without_value_change(runner):
    value = datetime(2026, 11, 1, 12, 34, 56, 123000)
    outcome = export_frame(runner, pd.DataFrame({"Value": [value]}))
    assert outcome.value.head(10)["Value"].iloc[0] == value


@pytest.mark.parametrize("value,message", [
    (pd.Timestamp("2026-11-01 12:34:56.123000001"), "Millisekunde"),
    (datetime(2026, 11, 1, tzinfo=timezone.utc), "Zeitzone"),
])
def test_preflight_diagnoses_unrepresentable_native_datetime(value, message):
    from openpyxl.compat.strings import safe_string
    with pytest.raises(ValueError, match=message):
        validate_excel_value(value, "Data", "A2", safe_string)
