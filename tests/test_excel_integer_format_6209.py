from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "integer_excel_format", "name": "Ganzzahlformat", "steps": [], "options": {}}
    instance = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="integer-format")
    try:
        yield instance
    finally:
        instance.close()


def _converted_integer_ref(runner):
    store = runner._store()
    source_name = store.new_name("integer_source")
    store.append_frame(
        source_name,
        pd.DataFrame({
            "Ganzzahl": ["123456789012345", "42", None],
            "Dezimalzahl": [12.5, 7.25, None],
            "Text": ["123456789012345", "42", None],
        }),
        create=True,
        logical_types={"Ganzzahl": "text", "Dezimalzahl": "float", "Text": "text"},
    )
    source = store.ref(source_name)
    runner.values["source"] = source
    return runner._convert_data_types({
        "id": "convert",
        "type": "convert_types",
        "inputs": {"source": "source"},
        "output": "converted",
        "settings": {
            "rules": [{"column": "Ganzzahl", "operations": ["to_integer"]}],
            "decimal_separator": ",",
            "thousands_separator": "",
            "conversion_error_mode": "error",
            "integer_decimal_action": "error",
        },
    })


def _export(runner, ref, *, preview=False):
    runner.preview_mode = preview
    runner.values["converted"] = ref
    settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    settings.update(
        output_file_name="integer-format.xlsx",
        overwrite=True,
        include_run_info=False,
        sheets=[{
            "input": "source",
            "sheet_name": "Daten",
            "selected_columns": list(ref.columns),
            "rename_columns": {},
        }],
    )
    outcome = runner._excel_export({
        "id": "excel",
        "type": "excel_export",
        "inputs": {"source": "converted"},
        "output": "excel_result",
        "settings": settings,
    })
    return Path(outcome.result_file)


@pytest.mark.parametrize("preview", [False, True])
def test_converted_integer_columns_are_written_with_excel_zero_number_format(runner, preview):
    ref = _converted_integer_ref(runner)
    assert ref.logical_types["Ganzzahl"] == "integer"

    path = _export(runner, ref, preview=preview)
    workbook = import_openpyxl().load_workbook(path, data_only=False)
    try:
        sheet = workbook["Daten"]
        assert sheet["A2"].value == 123456789012345
        assert sheet["A2"].number_format == "0"
        assert sheet["A3"].value == 42
        assert sheet["A3"].number_format == "0"
        assert sheet["A4"].value is None
        assert sheet["A4"].number_format == "0"

        # Nur logische Ganzzahlspalten bekommen das Ganzzahlformat.
        assert sheet["B2"].number_format == "General"
        assert sheet["C2"].number_format == "General"
        assert sheet["C2"].data_type == "s"
    finally:
        workbook.close()


def test_integer_format_survives_duplicate_highlight_style(runner):
    ref = _converted_integer_ref(runner)
    marker = runner._store().new_name("integer_marker")
    with runner._store().connect() as connection:
        connection.execute(f'CREATE TABLE "{marker}" (row_id INTEGER PRIMARY KEY)')
        connection.execute(f'INSERT INTO "{marker}" (row_id) VALUES (1)')
        connection.commit()
    runner._excel_row_highlights = {ref.table_name: marker}

    path = _export(runner, ref)
    workbook = import_openpyxl().load_workbook(path)
    try:
        sheet = workbook["Daten"]
        assert sheet["A2"].number_format == "0"
        assert sheet["A2"].fill.fill_type == "solid"
        assert sheet["A3"].number_format == "0"
        assert sheet["A3"].fill.fill_type is None
    finally:
        workbook.close()
