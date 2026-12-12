"""External source values remain text until an explicit conversion task."""
from __future__ import annotations

import base64
import copy
import csv
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET
import zipfile

import numpy as np
import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.runner import ScenarioRunner
from app.source_text import scalar_source_text, source_frame_as_text, source_rows_as_text_frame
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


LARGE = 9007199254740993


@pytest.mark.parametrize("value,expected", [
    ("00123", "00123"), ("1.23E+15", "1.23E+15"), ("1,23E+15", "1,23E+15"),
    ("  literal ; text\nwith whitespace  ", "  literal ; text\nwith whitespace  "),
    (LARGE, str(LARGE)), (np.int64(LARGE), str(LARGE)),
    (-(2**63), str(-(2**63))), (np.uint64(2**64 - 1), str(2**64 - 1)),
    (1.0, "1.0"), (np.float32(1.2), str(np.float32(1.2).item())),
    (True, "True"), (np.bool_(False), "False"),
    (Decimal("1.2300"), "1.2300"), (Decimal("1.23E+15"), "1.23E+15"),
    (date(2026, 10, 20), "2026-10-20"),
    (datetime(2026, 10, 20, 12, 34, 56, 123456), "2026-10-20 12:34:56.123456"),
    (datetime(2026, 10, 20, 12, 34, 56, 123456, timezone(timedelta(hours=2))),
     "2026-10-20 12:34:56.123456+02:00"),
    (time(12, 34, 56, 123456), "12:34:56.123456"),
    (np.datetime64("2026-10-20T12:34:56.123456789"), "2026-10-20 12:34:56.123456789"),
])
def test_source_scalar_text_preserves_literal_digits_and_native_value_precision(value, expected):
    assert scalar_source_text(value) == expected


@pytest.mark.parametrize("value", [None, pd.NA, pd.NaT, float("nan"), np.datetime64("NaT"), Decimal("NaN")])
def test_source_missing_values_stay_missing(value):
    assert pd.isna(scalar_source_text(value))


@pytest.mark.parametrize("value", [b"\x00\xffdata", bytearray(b"\x00\xffdata"), memoryview(b"\x00\xffdata"), b""])
def test_binary_source_text_has_reversible_base64_encoding(value):
    encoded = scalar_source_text(value)
    assert encoded.startswith("base64:")
    assert base64.b64decode(encoded.removeprefix("base64:")) == bytes(value)


def test_unrecognized_source_scalar_is_rejected():
    with pytest.raises(ValueError):
        scalar_source_text(object())


def test_source_dataframe_keeps_headers_indices_nulls_and_original_values():
    original = pd.DataFrame({
        "abc": pd.Series([LARGE, pd.NA], dtype="Int64", index=[4, 9]),
        "ABC": pd.Series(["00123", "1,23E+15"], dtype="string", index=[4, 9]),
        "When": pd.Series([datetime(2026, 10, 20, 12, 34, 56, 123456), pd.NaT], index=[4, 9]),
        "Decimal": pd.Series([Decimal("1.2300"), None], dtype=object, index=[4, 9]),
    })
    before = original.copy(deep=True)
    result = source_frame_as_text(original)
    pd.testing.assert_frame_equal(original, before)
    assert result.columns.tolist() == ["abc", "ABC", "When", "Decimal"]
    assert result.index.tolist() == [4, 9]
    assert result.loc[4].tolist() == [str(LARGE), "00123", "2026-10-20 12:34:56.123456", "1.2300"]
    assert result.loc[9, "ABC"] == "1,23E+15"
    assert all(pd.isna(result.loc[9, column]) for column in ("abc", "When", "Decimal"))


def test_source_rows_are_text_before_dataframe_inference_can_round_a_nullable_integer():
    rows = [[LARGE, Decimal("1.2300"), "00123"], [None, Decimal("2.5000"), "1.23E+15"]]
    original = copy.deepcopy(rows)
    result = source_rows_as_text_frame(rows, ["ID", "Amount", "Code"])
    assert rows == original
    assert result.iloc[0].tolist() == [str(LARGE), "1.2300", "00123"]
    assert pd.isna(result.iloc[1]["ID"])
    assert result.iloc[1]["Amount"] == "2.5000"
    assert result.iloc[1]["Code"] == "1.23E+15"


def test_real_excel_nullable_native_integer_reaches_text_import_and_explicit_conversion_exactly(tmp_path):
    source = tmp_path / "native_numbers.xlsx"
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["ID", "NativeInt", "NativeFloat"])
    sheet.append(["exact", LARGE, 1.5])
    sheet.append(["missing", None, None])
    sheet.append(["small", 100, 2.5])
    workbook.save(source)
    workbook.close()
    # Store the exact numeric source literal, independently of the writer's
    # significant-digit formatting. The real XLSX reader then returns an int.
    with zipfile.ZipFile(source) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    document = ET.fromstring(members["xl/worksheets/sheet1.xml"])
    namespace = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    document.find(".//s:c[@r='B2']/s:v", namespace).text = str(LARGE)
    members["xl/worksheets/sheet1.xml"] = ET.tostring(document, encoding="utf-8")
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    original = source.read_bytes()
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    runner = ScenarioRunner(repository, paths, repository.create_scenario("Native numbers"), run_id="native_numbers")
    try:
        settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
        settings.update(file=str(source), sheet="Data", add_source_sheet_column=False)
        raw = runner._excel_load({"inputs": {}, "output": "raw", "settings": settings})
        runner.values["raw"] = raw
        frame = raw.head(5)
        assert frame["NativeInt"].iloc[0] == str(LARGE)
        assert pd.isna(frame["NativeInt"].iloc[1])
        assert frame["NativeInt"].iloc[2] == "100"
        assert frame["NativeFloat"].tolist()[::2] == ["1.5", "2.5"]
        assert raw.logical_types["NativeInt"] == raw.logical_types["NativeFloat"] == "text"
        assert raw.logical_types[PROVENANCE_SOURCE_ROW] == "integer"
        conversion = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
        conversion.update(rules=[{"column": "NativeInt", "operations": ["to_integer"]}])
        typed = runner._convert_data_types({"inputs": {"source": "raw"}, "output": "typed", "settings": conversion})
        assert typed.logical_types["NativeInt"] == "integer"
        integers = typed.head(5)["NativeInt"]
        assert integers.iloc[0] == LARGE
        assert pd.isna(integers.iloc[1])
        assert integers.iloc[2] == 100
        assert source.read_bytes() == original
    finally:
        runner.close()


@pytest.mark.parametrize("kind", ["csv_load", "xml_read", "excel_load"])
def test_real_source_text_scientific_notation_and_explicit_integer_conversion_to_csv(tmp_path: Path, kind):
    headers = ["ID", "Code", "When", "Note"]
    timestamp = datetime(2026, 10, 20, 12, 34, 56, 123000)
    iso = timestamp.isoformat(sep=" ")
    records = [
        ["dot", "1.23E+15", iso, "00123"],
        ["comma", "1,23E+15", iso, "00001"],
        ["exact", str(LARGE), iso, "business"],
        ["empty", "", iso, "missing"],
        ["overflow", str(2**63), iso, "out of range"],
        ["fraction", "1,5", iso, "fraction"],
    ]
    source_settings = {}
    sources = []
    if kind == "csv_load":
        source = tmp_path / "source.csv"
        with source.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(headers)
            writer.writerows(records)
        source_settings = {"file": str(source), "csv_format_mode": "manual", "delimiter": ";",
                           "encoding": "utf-8-sig", "header_mode": "first_row", "discovered_columns": headers}
        sources = [source]
    elif kind == "xml_read":
        folder = tmp_path / "xml"
        folder.mkdir()
        for index, values in enumerate(records):
            root = ET.Element("Record")
            for name, value in zip(headers, values):
                ET.SubElement(root, name).text = value
            source = folder / f"{index:03d}.xml"
            ET.ElementTree(root).write(source, encoding="utf-8", xml_declaration=True)
            sources.append(source)
        source_settings = {"source_directory": str(folder), "recursive": False, "prefix_to_remove": "Record",
                           "discovered_xml_paths": headers, "add_source_file_column": False,
                           "add_source_path_column": False, "add_archive_columns": False}
    else:
        source = tmp_path / "source.xlsx"
        workbook = import_openpyxl().Workbook()
        sheet = workbook.active
        sheet.title = "Data"
        sheet.append(headers)
        for row in records:
            sheet.append([row[0], row[1] or None, timestamp, row[3]])
        workbook.save(source)
        workbook.close()
        source_settings = {"file": str(source), "sheet": "Data", "header_mode": "first_row",
                           "discovered_columns": headers, "add_source_sheet_column": False}
        sources = [source]
    before = {source: source.read_bytes() for source in sources}
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Text import " + kind)

    def task(task_kind, output, previous="", **overrides):
        settings = copy.deepcopy(STEP_TEMPLATES[task_kind])
        settings.update(overrides)
        return {"id": output, "name": output, "type": task_kind, "output": output,
                "inputs": {"source": previous} if previous else {}, "settings": settings}

    scenario["steps"] = [
        task(kind, "raw", **source_settings),
        task("convert_data_type", "typed", "raw", rules=[{"column": "Code", "operations": ["to_integer"]}],
             decimal_separator=",", thousands_separator="", conversion_error_mode="separate",
             conversion_error_output="invalid"),
        task("filter_rows", "selected", "typed", conditions=[{
            "column": "ID", "operator": "in", "value": ["dot", "comma", "exact", "empty"],
        }], keep_matches=True),
        task("sort_rows", "sorted", "selected", columns=[{"column": "Code", "ascending": True}], na_position="last"),
        task("csv_row_export", "exported", "sorted", filename_column="ID",
             selected_columns=headers, selected_columns_order=headers),
    ]
    runner = ScenarioRunner(repository, paths, scenario, run_id="text_source", output_stamp="text_source")
    try:
        result = runner.run()
        assert result["status"] == "warning", result
        raw = runner.values["raw"]
        frame = drop_internal_provenance(raw.head(20)).set_index("ID")
        assert all(raw.logical_types[column] == "text" for column in headers)
        assert frame.loc["dot", "Code"] == "1.23E+15"
        assert frame.loc["comma", "Code"] == "1,23E+15"
        assert frame.loc["exact", "Code"] == str(LARGE)
        if kind == "excel_load":
            assert pd.isna(frame.loc["empty", "Code"])
        else:
            assert frame.loc["empty", "Code"] == ""
        assert frame["When"].tolist() == [iso] * len(records)
        assert frame.loc["dot", "Note"] == "00123"
        assert frame.loc["comma", "Note"] == "00001"
        if kind != "xml_read":
            assert raw.logical_types[PROVENANCE_SOURCE_ROW] == "integer"
            assert raw.head(20)[PROVENANCE_SOURCE_ROW].tolist() == list(range(2, 8))
        typed = runner.values["typed"]
        assert typed.logical_types["Code"] == "integer"
        converted = typed.head(20).set_index("ID")
        assert converted.loc["dot", "Code"] == 1230000000000000
        assert converted.loc["comma", "Code"] == 1230000000000000
        assert converted.loc["exact", "Code"] == LARGE
        assert pd.isna(converted.loc["empty", "Code"])
        errors = runner.values["invalid"].head(10)
        assert errors["ID"].tolist() == ["overflow", "fraction"]
        assert errors["Code"].tolist() == [str(2**63), "1,5"]
        exported = {}
        for path in repository.results_dir(scenario["id"]).rglob("*.csv"):
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle, delimiter=";"))
            assert rows[0] == headers
            exported[path.stem] = rows[1]
        assert exported == {
            "dot": ["dot", "1230000000000000", iso, "00123"],
            "comma": ["comma", "1230000000000000", iso, "00001"],
            "exact": ["exact", str(LARGE), iso, "business"],
            "empty": ["empty", "", iso, "missing"],
        }
        assert all(source.read_bytes() == content for source, content in before.items())
    finally:
        runner.close()
