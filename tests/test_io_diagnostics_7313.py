"""IO errors must name the real source and preserve strict/atomic contracts."""
from __future__ import annotations

import copy
import csv
import ctypes
import os
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import pytest

from app.excel_compat import preload_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
import app.tasks.csv_profile_runtime as csv_profiles
import app.tasks.mdb_runtime as mdb_runtime
from app.mdb_reader import MDBContentError


@pytest.fixture
def io_runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    lines = []
    runner = ScenarioRunner(repository, paths, repository.create_scenario("IO diagnostics"),
                            progress=lines.append, run_id="io_diagnostics")
    try:
        yield runner, lines
    finally:
        runner.close()


def task(kind, *, settings=None, inputs=None):
    options = copy.deepcopy(STEP_TEMPLATES[kind])
    options.update(settings or {})
    return {"id": "io", "name": "IO diagnostics", "type": kind, "output": "loaded",
            "inputs": inputs or {}, "settings": options}


def csv_task(path, kind="csv_load", **settings):
    options = dict(csv_format_mode="manual", encoding="utf-8", delimiter=";", quote_character='"',
                   header_mode="each_file", discovered_columns=["ID", "Text"])
    options.update(file=str(path)) if kind == "csv_load" else options.update(source_directory=str(path.parent), recursive=False)
    options.update(settings)
    return task(kind, settings=options)


@contextmanager
def exclusive_read(path):
    if os.name != "nt":
        pytest.skip("A real Windows sharing lock is required")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
@pytest.mark.parametrize("late", [False, True])
def test_csv_bad_encoding_names_source_and_setting_without_relaxing_decoder(io_runner, tmp_path, monkeypatch, kind, late):
    runner, _lines = io_runner
    monkeypatch.setattr(csv_profiles, "CSV_AUTO_SAMPLE_BYTES", 32)
    payload = b"ID;Text\n" + (b"1;valid\n" * 40 if late else b"") + b"2;bad\xff\n"
    source = tmp_path / "bad_encoding.csv"
    source.write_bytes(payload)
    with pytest.raises(UnicodeDecodeError) as caught:
        getattr(runner, "_" + kind)(csv_task(source, kind))
    message = str(caught.value)
    assert str(source) in message and "utf-8" in message
    assert "Kodierung" in message and "auswählen" in message
    assert runner.current_source_label == str(source)
    assert source.read_bytes() == payload


def test_automatic_csv_unclosed_quote_names_source_and_repair(io_runner, tmp_path):
    runner, _lines = io_runner
    source = tmp_path / "unclosed.csv"
    source.write_text('ID;Text\nA;"unterminated\n', encoding="utf-8")
    with pytest.raises(csv.Error) as caught:
        runner._csv_load(csv_task(source, csv_format_mode="automatic"))
    assert str(source) in str(caught.value)
    assert "Anführungszeichen" in str(caught.value) and "Kodierung" in str(caught.value)
    assert "prüfen" in str(caught.value)


@pytest.mark.parametrize("extension", ["xlsx", "xls"])
def test_corrupt_excel_names_the_file_and_safe_repair(io_runner, tmp_path, extension):
    runner, _lines = io_runner
    source = tmp_path / ("corrupt." + extension)
    payload = b"Not an Excel workbook"
    source.write_bytes(payload)
    with pytest.raises(ValueError) as caught:
        runner._excel_load(task("excel_load", settings={"file": str(source)}))
    assert str(source) in str(caught.value)
    assert "beschädigt" in str(caught.value) and "Excel öffnen" in str(caught.value)
    assert source.read_bytes() == payload


@pytest.mark.parametrize("kind", ["csv_load", "excel_load"])
def test_real_windows_input_lock_names_file_and_close_hint(io_runner, tmp_path, kind):
    runner, _lines = io_runner
    if kind == "csv_load":
        source = tmp_path / "locked.csv"
        source.write_text("ID;Text\nA;valid\n", encoding="utf-8")
        configured = csv_task(source)
    else:
        source = tmp_path / "locked.xlsx"
        workbook = preload_openpyxl().Workbook()
        workbook.active.append(["ID", "Text"])
        workbook.active.append(["A", "valid"])
        workbook.save(source)
        workbook.close()
        configured = task(kind, settings={"file": str(source)})
    before = source.read_bytes()
    with exclusive_read(source):
        with pytest.raises(PermissionError) as caught:
            getattr(runner, "_" + kind)(configured)
    assert str(source) in str(caught.value) and "schließen" in str(caught.value)
    assert "Excel" in str(caught.value) and "Zugriffsrechte" in str(caught.value)
    assert source.read_bytes() == before


def test_real_windows_locked_excel_output_keeps_original_and_hides_temp_path(io_runner, tmp_path):
    runner, _lines = io_runner
    target = tmp_path / "locked_result.xlsx"
    before = b"Original destination must remain unchanged"
    target.write_bytes(before)
    runner.values["source"] = runner._persist_tabular_value(pd.DataFrame({"ID": ["001"]}), "source")
    configured = task("excel_export", inputs={"source": "source"}, settings={
        "output_file_name": str(target), "overwrite": True, "include_run_info": False,
        "sheets": [{"input": "source", "sheet_name": "Data", "selected_columns": ["ID"]}],
    })
    with exclusive_read(target):
        with pytest.raises(PermissionError) as caught:
            runner._excel_export(configured)
    message = str(caught.value)
    assert str(target) in message and "Excel" in message and "schließen" in message
    assert ".tmp.xlsx" not in message
    assert target.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp.xlsx"))


def test_csv_empty_filename_names_source_record_and_column_and_publishes_nothing(io_runner):
    runner, _lines = io_runner
    runner.values["source"] = runner._persist_tabular_value(pd.DataFrame({"ID": ["A", ""], "Text": ["first", "second"]}), "source")
    configured = task("csv_row_export", inputs={"source": "source"}, settings={
        "filename_column": "ID", "selected_columns": ["ID", "Text"],
        "selected_columns_order": ["ID", "Text"], "output_subdirectory": "CSV-output",
    })
    with pytest.raises(ValueError) as caught:
        runner._csv_row_export(configured)
    assert "Datensatz 2" in str(caught.value) and 'Spalte "ID"' in str(caught.value)
    assert "Keine Dateien veröffentlicht" in str(caught.value)
    results = runner.repository.results_dir(runner.scenario_id)
    assert not list(results.glob(".rf_csv_export_*"))
    assert not list(results.glob("CSV-output*"))


@pytest.mark.parametrize("reason,action", [
    ("MDB-Tabelle nicht gefunden: Gone", "Tabelle auswählen"),
    ("Failed to parse DB file header", "Beschädigung prüfen"),
    ("Permission denied", "schließen"),
])
def test_mdb_failed_readers_keep_traces_in_detail_logs_and_terminal_concise(io_runner, tmp_path, monkeypatch, reason, action):
    runner, lines = io_runner
    source = tmp_path / "reader_failure.mdb"
    source.write_bytes(b"Reader failures are injected; no successful MDB import is claimed")
    def failing_worker(*args, **kwargs):
        raise MDBContentError(reason if kwargs.get("mode") == "standard" else "ODBC technical detail")
    def failing_ado(*args, **kwargs):
        raise MDBContentError("ADO technical marker\nCategoryInfo: long provider stack trace")
    monkeypatch.setattr(mdb_runtime, "reader1_runtime_safe", lambda: True)
    monkeypatch.setattr(mdb_runtime, "iter_mdb_worker_chunks", failing_worker)
    monkeypatch.setattr(mdb_runtime, "iter_mdb_ado_chunks", failing_ado)
    with pytest.raises(MDBContentError) as caught:
        runner._mdb_load(task("mdb_load", settings={"file": str(source), "table": "Gone", "selected_columns": ["ID"]}))
    message = str(caught.value)
    assert str(source) in message and 'Tabelle "Gone"' in message and action in message
    assert "CategoryInfo" not in message and "ADO technical marker" not in message
    assert all("CategoryInfo" not in line and "ADO technical marker" not in line for line in lines)
    detail_files = list(runner.paths.logs_dir.rglob("*_mdb_reader_*_error.log"))
    assert len(detail_files) == 3
    assert any("ADO technical marker" in path.read_text(encoding="utf-8") for path in detail_files)
    assert any("[WARN]" in line for line in lines)