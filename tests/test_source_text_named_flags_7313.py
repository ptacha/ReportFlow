"""A business column's name never implicitly changes its declared text type."""
from __future__ import annotations

import copy
import csv
from itertools import permutations

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.columns import protect_source_column_names
from app.provenance import PROVENANCE_SOURCE_ROW
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import (
    BARCODE_VORHANDEN, DATEI_VERSTECKT, DATEI_VORHANDEN,
    EINGEBETTETE_DATEIEN_VORHANDEN, OCR_SCHICHT_ERKANNT,
    PDF_VERSCHLUESSELT, TEXTSCHICHT_VORHANDEN,
)
from app.task_catalog import STEP_TEMPLATES


FLAGS = (
    DATEI_VORHANDEN, DATEI_VERSTECKT, PDF_VERSCHLUESSELT,
    TEXTSCHICHT_VORHANDEN, OCR_SCHICHT_ERKANNT,
    EINGEBETTETE_DATEIEN_VORHANDEN, BARCODE_VORHANDEN,
)


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "text_flags", "name": "Text flags", "steps": [],
    }, run_id="text_flags")
    yield instance
    instance.close()


def _export(runner, reference, tmp_path):
    runner.values["source"] = reference
    destination = tmp_path / "report.xlsx"
    settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    settings.update(output_file_name=str(destination), include_run_info=False, overwrite=True,
                    sheets=[{"input": "source", "sheet_name": "Data", "selected_columns": list(reference.columns)}])
    runner._excel_export({"id": "export", "type": "excel_export", "inputs": {"source": "source"},
                          "output": "exported", "settings": settings})
    return import_openpyxl().load_workbook(destination, read_only=True, data_only=False)


@pytest.mark.parametrize("kind", ["csv_load", "excel_load"])
def test_imported_boolean_like_headers_preserve_literal_text_in_preview_and_excel(runner, tmp_path, kind):
    columns = ["ID", *FLAGS, *(name.removeprefix("_Service.") for name in FLAGS)]
    literals = ["00123", "False", "0", "NA", "yes", "falsch", "business"]
    rows = [[f"00{index}", *([literal] * (len(columns) - 1))]
            for index, literal in enumerate(literals)]
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    if kind == "csv_load":
        source = tmp_path / "source.csv"
        with source.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(columns)
            writer.writerows(rows)
        settings.update(csv_format_mode="manual", delimiter=";", encoding="utf-8-sig")
    else:
        source = tmp_path / "source.xlsx"
        workbook = import_openpyxl().Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(columns)
        for row in rows:
            sheet.append(row)
        workbook.save(source)
        workbook.close()
        settings.update(sheet="Data", add_source_sheet_column=False)
    original = source.read_bytes()
    settings.update(file=str(source), discovered_columns=columns)
    reference = getattr(runner, "_" + kind)({"inputs": {}, "output": "raw", "settings": settings})
    assert all(reference.logical_types[column] == "text" for column in columns)
    assert reference.head(20)[columns].values.tolist() == rows
    assert runner._table_head(reference, 20)[columns].values.tolist() == rows
    workbook = _export(runner, reference, tmp_path)
    try:
        sheet = workbook["Data"]
        assert list(sheet.values)[1:] == [tuple(row) for row in rows]
        assert all(cell.data_type == "s" for row in sheet.iter_rows(min_row=2) for cell in row)
    finally:
        workbook.close()
    assert reference.head(20)[columns].values.tolist() == rows
    assert source.read_bytes() == original


def test_persisting_a_text_dataframe_never_interprets_business_flag_names(runner):
    frame = pd.DataFrame({name: pd.Series(["00123", "False", pd.NA], dtype="string") for name in FLAGS})
    before = frame.copy(deep=True)
    reference = runner._persist_tabular_value(frame, "raw")
    assert all(reference.logical_types[name] == "text" for name in FLAGS)
    pd.testing.assert_frame_equal(reference.head(10), before)
    assert runner._table_head(frame)[DATEI_VORHANDEN].tolist() == ["00123", "False", None]
    pd.testing.assert_frame_equal(frame, before)


def test_explicit_integer_conversion_remains_integer_even_for_flag_named_column(runner, tmp_path):
    runner.values["raw"] = runner._store().from_frame(pd.DataFrame({
        DATEI_VERSTECKT: pd.Series(["00123", "0", "2"], dtype="string"),
    }), "raw")
    settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
    settings.update(rules=[{"column": DATEI_VERSTECKT, "operations": ["to_integer"]}])
    reference = runner._convert_data_types({"inputs": {"source": "raw"}, "output": "typed", "settings": settings})
    assert reference.logical_types[DATEI_VERSTECKT] == "integer"
    assert runner._table_head(reference)[DATEI_VERSTECKT].tolist() == [123, 0, 2]
    workbook = _export(runner, reference, tmp_path)
    try:
        cells = [row[0] for row in workbook["Data"].iter_rows(min_row=2)]
        assert [cell.value for cell in cells] == [123, 0, 2]
        assert [cell.data_type for cell in cells] == ["n"] * 3
    finally:
        workbook.close()


def test_real_boolean_columns_keep_boolean_excel_cells_and_missing_values(runner, tmp_path):
    reference = runner._store().from_frame(pd.DataFrame({
        DATEI_VORHANDEN: pd.Series([True, False, pd.NA], dtype="boolean"),
        "ExplicitBoolean": pd.Series([False, True, pd.NA], dtype="boolean"),
    }), "flags")
    workbook = _export(runner, reference, tmp_path)
    try:
        rows = list(workbook["Data"].iter_rows(min_row=2))
        assert [tuple(cell.value for cell in row) for row in rows] == [
            (True, False), (False, True), (None, None),
        ]
        assert all(cell.data_type == "b" for row in rows[:2] for cell in row)
    finally:
        workbook.close()


def test_private_source_aliases_are_independent_of_discovery_and_runtime_header_order():
    private = PROVENANCE_SOURCE_ROW
    headers = [private, private + "_2", "Quelle_" + private]
    expected = dict(zip(headers, protect_source_column_names(headers)))
    assert len({name.casefold() for name in expected.values()}) == len(headers)
    for order in permutations(headers):
        assert dict(zip(order, protect_source_column_names(order))) == expected
        for header in headers:
            assert protect_source_column_names([header], source_columns=order) == [expected[header]]
