"""MDB reader paths import business values as text before explicit conversion."""
from __future__ import annotations

import copy
import io
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from app.conversion_errors import conversion_error_diagnostic_columns
from app.mdb_reader import _frame_from_parsed, iter_mdb_ado_chunks
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import QUELLDATEI, QUELLPFAD, QUELLTABELLE
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("MDB text contract")
    scenario["options"] = {"chunk_rows": 500}
    value = ScenarioRunner(repository, paths, scenario, run_id="mdb_text")
    try:
        yield value
    finally:
        value.close()


def load_native_rows(runner, tmp_path: Path, frame: pd.DataFrame, reader: str = "standard"):
    source = tmp_path / "source.mdb"
    source.write_bytes(b"MDB-reader-boundary-fixture")
    original = source.read_bytes()
    settings = copy.deepcopy(STEP_TEMPLATES["mdb_load"])
    settings.update(file=str(source), table="Business", discovered_columns=list(frame.columns),
                    add_source_file_column=False, add_source_path_column=False, add_source_table_column=False)

    def chunks(*_args, **kwargs):
        assert kwargs["selected_columns"] is None
        # Two batches ensure the import contract is applied at every reader boundary.
        yield frame.iloc[:1].copy()
        yield frame.iloc[1:].copy()

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("Reader unavailable in this boundary test")

    def native_chunks(*args, **kwargs):
        expected = "odbc-ace" if reader == "odbc" else "standard"
        if reader != "ado" and kwargs["mode"] == expected:
            yield from chunks(*args, **kwargs)
        else:
            unavailable()

    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
            patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=native_chunks), \
            patch("app.tasks.mdb_runtime.iter_mdb_ado_chunks", side_effect=chunks if reader == "ado" else unavailable):
        result = runner._mdb_load({"type": "mdb_load", "inputs": {}, "output": "raw", "settings": settings})
    assert source.read_bytes() == original
    return result


@pytest.mark.parametrize("reader", ["standard", "ado", "odbc"])
def test_mdb_readers_preserve_source_text_and_keep_provenance_rows_numeric(runner, tmp_path, reader):
    stamp = datetime(2026, 10, 20, 12, 34, 56, 123456)
    frame = pd.DataFrame({
        "NativeInteger": [9007199254740993, None, -(2**63)],
        "NativeFloat": [1.0, 1e20, 1.2345],
        "NativeDecimal": [Decimal("123.4500"), None, Decimal("1.23E+15")],
        "NativeDate": [date(2026, 10, 20), None, date(2026, 1, 2)],
        "NativeDatetime": [stamp, None, stamp],
        "NativeBoolean": [True, False, None],
        "Binary": [b"\x00\x01\xff", bytearray(), memoryview(b"abc")],
        "Scientific": ["1.23E+15", "1,23E+15", "00123"],
        "abc": ["  untouched\ntext  ", "lower", "0"],
        "ABC": ["00123", "UPPER", "  trailing  "],
    }, dtype=object)
    original = frame.copy(deep=True)
    imported = load_native_rows(runner, tmp_path, frame, reader)
    fresh = runner._store().ref(imported.table_name)
    assert fresh.logical_types[PROVENANCE_SOURCE_ROW] == "integer"
    assert all(fresh.logical_types[column] == "text" for column in frame.columns)
    assert fresh.physical_column("abc").casefold() != fresh.physical_column("ABC").casefold()
    internal = fresh.head(10)
    assert internal[PROVENANCE_SOURCE_ROW].tolist() == [1, 2, 3]
    observed = drop_internal_provenance(internal)
    assert observed.columns.tolist() == frame.columns.tolist()
    assert observed["NativeInteger"].iloc[0] == "9007199254740993"
    assert pd.isna(observed["NativeInteger"].iloc[1])
    assert observed["NativeInteger"].iloc[2] == str(-(2**63))
    assert observed["NativeFloat"].tolist() == ["1.0", "1e+20", "1.2345"]
    assert observed["NativeDecimal"].iloc[0] == "123.4500"
    assert pd.isna(observed["NativeDecimal"].iloc[1])
    assert observed["NativeDecimal"].iloc[2] == "1.23E+15"
    assert observed["NativeDate"].iloc[0] == "2026-10-20"
    assert pd.isna(observed["NativeDate"].iloc[1])
    assert observed["NativeDate"].iloc[2] == "2026-01-02"
    assert observed["NativeDatetime"].iloc[0] == stamp.isoformat(sep=" ")
    assert pd.isna(observed["NativeDatetime"].iloc[1])
    assert observed["NativeDatetime"].iloc[2] == stamp.isoformat(sep=" ")
    assert observed["NativeBoolean"].iloc[:2].tolist() == ["True", "False"]
    assert pd.isna(observed["NativeBoolean"].iloc[2])
    assert observed["Binary"].tolist() == ["base64:AAH/", "base64:", "base64:YWJj"]
    for column in ("Scientific", "abc", "ABC"):
        assert observed[column].tolist() == frame[column].tolist()
    pd.testing.assert_frame_equal(frame, original)


def test_explicit_integer_conversion_after_mdb_import_handles_scientific_text_and_errors(runner, tmp_path):
    frame = pd.DataFrame({
        "ID": ["dot", "comma", "zero", "overflow", "fraction", "missing"],
        "Code": ["1.23E+15", "1,23E+15", "00123", str(2**63), "1,5", None],
        "NullableInteger": [9007199254740993, None, 2**63 - 1, -(2**63), 3, 4],
    }, dtype=object)
    source = load_native_rows(runner, tmp_path, frame)
    raw = source.head(10)
    assert raw["Code"].iloc[:5].tolist() == frame["Code"].iloc[:5].tolist()
    assert pd.isna(raw["Code"].iloc[5])
    assert source.logical_types["Code"] == "text"
    assert raw["NullableInteger"].iloc[0] == "9007199254740993"
    assert pd.isna(raw["NullableInteger"].iloc[1])
    runner.values["raw"] = source
    settings = copy.deepcopy(STEP_TEMPLATES["convert_data_type"])
    settings.update(rules=[{"column": "Code", "operations": ["to_integer"]}],
                    decimal_separator=",", conversion_error_mode="separate", conversion_error_output="invalid")
    outcome = runner._convert_data_types({
        "id": "convert", "name": "Convert", "type": "convert_data_type", "output": "typed",
        "inputs": {"source": "raw"}, "settings": settings,
    })
    clean = outcome.value.head(10)
    assert outcome.value.logical_types["Code"] == "integer"
    assert clean["ID"].tolist() == ["dot", "comma", "zero", "missing"]
    assert clean["Code"].iloc[:3].tolist() == [1230000000000000, 1230000000000000, 123]
    assert pd.isna(clean["Code"].iloc[3])
    errors = outcome.extras["invalid"].head(10)
    diagnostics = conversion_error_diagnostic_columns(source.columns)
    assert errors["ID"].tolist() == ["overflow", "fraction"]
    assert errors["Code"].tolist() == [str(2**63), "1,5"]
    assert errors[diagnostics["value"]].tolist() == [str(2**63), "1,5"]
    assert "Ganzzahlbereich" in errors[diagnostics["message"]].iloc[0]
    assert "Dezimalwert" in errors[diagnostics["message"]].iloc[1]


@pytest.mark.parametrize("shape", ["columns", "records"])
def test_parser_frame_keeps_native_integer_null_and_decimal_before_text_import(shape):
    values = {"ID": [9007199254740993, None, 2**63 - 1],
              "Decimal": [Decimal("1.2300000000000000001"), None, Decimal("123.4500")]}
    parsed = values if shape == "columns" else [
        {name: column[index] for name, column in values.items()} for index in range(3)
    ]
    frame = _frame_from_parsed(object(), "Business", parsed)
    assert frame["ID"].iloc[0] == 9007199254740993
    assert frame["ID"].iloc[1] is None
    assert frame["ID"].iloc[2] == 2**63 - 1
    assert isinstance(frame["ID"].iloc[0], int)
    assert frame["Decimal"].iloc[0] == Decimal("1.2300000000000000001")
    assert isinstance(frame["Decimal"].iloc[0], Decimal)
    assert str(frame["Decimal"].iloc[2]) == "123.4500"


def test_ado_stream_preserves_json_decimal_integer_null_and_seven_digit_timestamp(tmp_path):
    source = tmp_path / "native.mdb"
    source.write_bytes(b"MDB-reader-boundary-fixture")
    payload = (
        '{"type":"meta","columns":["ID","Decimal","Stamp"]}\n'
        '{"type":"row","values":[9007199254740993,1.2345678901234567890123456789,'
        '{"__reportflow_type":"datetime","value":"2026-10-20T12:34:56.1234567"}]}\n'
        '{"type":"row","values":[null,null,null]}\n'
    )
    process = SimpleNamespace(stdout=io.StringIO(payload), stderr=io.StringIO(""),
                              wait=lambda **_kwargs: 0, poll=lambda: 0)
    with patch("app.mdb_reader._powershell_candidates", return_value=[("test", "powershell")]), \
            patch("app.mdb_reader._ado_helper_script", return_value=tmp_path / "reader.ps1"), \
            patch("app.mdb_reader.subprocess.Popen", return_value=process):
        chunks = list(iter_mdb_ado_chunks(source, "Business", chunk_size=500))
    assert len(chunks) == 1
    frame = chunks[0]
    assert frame["ID"].iloc[0] == 9007199254740993
    assert isinstance(frame["ID"].iloc[0], int)
    assert frame["ID"].iloc[1] is None
    assert frame["Decimal"].iloc[0] == Decimal("1.2345678901234567890123456789")
    assert isinstance(frame["Decimal"].iloc[0], Decimal)
    assert frame["Stamp"].iloc[0] == "2026-10-20 12:34:56.1234567"
    assert frame["Stamp"].iloc[1] is None


def test_empty_mdb_keeps_selected_business_and_metadata_columns_as_text(runner, tmp_path):
    source = tmp_path / "empty.mdb"
    source.write_bytes(b"MDB-empty-reader-boundary-fixture")
    original = source.read_bytes()
    selected = ["Code", "NativeInteger", "NativeDate"]
    settings = copy.deepcopy(STEP_TEMPLATES["mdb_load"])
    settings.update(file=str(source), table="Business", discovered_columns=[*selected, "NotSelected"],
                    selected_columns=selected, add_source_file_column=True,
                    add_source_path_column=True, add_source_table_column=True)
    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
            patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", return_value=iter(())) as reader:
        imported = runner._mdb_load({"type": "mdb_load", "inputs": {}, "output": "empty", "settings": settings})
    assert reader.call_args.kwargs["selected_columns"] == selected
    fresh = runner._store().ref(imported.table_name)
    columns = [*selected, QUELLDATEI, QUELLPFAD, QUELLTABELLE]
    assert fresh.row_count == 0
    assert list(fresh.columns) == columns
    assert all(fresh.logical_types[column] == "text" for column in columns)
    assert fresh.head(5).empty
    assert fresh.head(5).columns.tolist() == columns
    assert source.read_bytes() == original
