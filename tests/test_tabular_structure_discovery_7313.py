"""Real Excel samples and MDB reader boundaries for process-only discovery."""
from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.columns import protect_source_column_names
from app.core import tabular_structure_discovery as discovery
from app.excel_compat import import_openpyxl
from app.excel_snapshot import open_excel_snapshot, read_excel_source_frame
from app.provenance import INTERNAL_PROVENANCE_PREFIX
from app.source_text import source_frame_as_text


def _book(path, sheets):
    book = import_openpyxl().Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(path)
    book.close()
    return path


def _excel(path, **settings):
    return {"step_type": "excel_load", "base_directory": str(path.parent),
            "settings": {"file": path.name, "sheet": "", "header_mode": "first_row", **settings}}


def _mdb(tmp_path, **settings):
    source = tmp_path / "source.mdb"
    source.write_bytes(b"mock reader boundary, not a native MDB fixture")
    return source, {"step_type": "mdb_load", "base_directory": str(tmp_path),
                    "settings": {"file": source.name, **settings}}


def _parser(monkeypatch, tables):
    from app import mdb_reader

    class Parser:
        catalog = {**tables, "MSysObjects": ["ignored"]}

        def get_table(self, name):
            return SimpleNamespace(columns=[SimpleNamespace(col_name_str=value) for value in tables[name]])

    monkeypatch.setattr(mdb_reader, "reader1_runtime_safe", lambda: True)
    monkeypatch.setattr(mdb_reader, "_access_parser_class", lambda: lambda path: Parser())
    return mdb_reader


def test_excel_single_native_values_match_source_reader_and_are_json_safe(tmp_path):
    stamp = datetime(2026, 10, 31, 12, 34, 56, 123000)
    path = _book(tmp_path / "native.xlsx", {
        "Data": [["Value", "Flag", "When", ""],
                 ["#DIV/0!", True, stamp, "00123"],
                 ["#N/A", False, None, ""], ["text", None, stamp, "tail"]],
    })
    snapshot = _excel(path, sheet="Data")
    original = copy.deepcopy(snapshot)
    contents = path.read_bytes()
    events = []
    result = discovery.discover_excel_structure(snapshot, events.append)
    assert result["status"] == "ok"
    assert result["columns"] == ["Value", "Flag", "When", "Spalte_4"]
    assert result["preview"]["rows"] == [
        ["#DIV/0!", "True", stamp.isoformat(sep=" "), "00123"],
        ["#N/A", "False", None, None], ["text", None, stamp.isoformat(sep=" "), "tail"],
    ]
    with open_excel_snapshot(path) as book:
        expected = read_excel_source_frame(book, sheet_name="Data", nrows=50)
    assert source_frame_as_text(expected).fillna("<missing>").values.tolist() == [
        ["<missing>" if value is None else value for value in row] for row in result["preview"]["rows"]
    ]
    assert result["records"] == 3 and result["header_rows"] == 1
    assert result["max_records"] == 50 and result["source_records_read"] == 4
    assert result["bytes_read"] == len(contents)
    assert events[0]["phase"] == "file_open" and events[0]["files"] == 1
    assert snapshot == original and path.read_bytes() == contents
    json.dumps({"result": result, "events": events}, allow_nan=False)


@pytest.mark.parametrize("requested,selected", [("", "First"), ("Missing", None), ("1", "Second"), ("Second", "Second")])
def test_excel_sheet_selection_matches_existing_refresh_rules(tmp_path, requested, selected):
    path = _book(tmp_path / "selection.xlsx", {"First": [["A"], [1]], "Second": [["B"], [2]]})
    result = discovery.discover_excel_structure(_excel(path, sheet=requested))
    if selected is None:
        with pytest.raises(ValueError, match="Missing"):
            discovery._select_sheet(requested, ["First", "Second"])
        assert result["status"] == "error"
        assert "Missing" in result["message"]
        assert result["preview"] == {"columns": [], "rows": []}
        return
    assert result["status"] == "ok"
    assert result["sheet_names"] == ["First", "Second"]
    assert result["selected_sheet"] == selected
    assert result["columns"] == (["A"] if selected == "First" else ["B"])


def test_excel_single_caps_data_rows_and_excludes_header_from_budget(tmp_path):
    path = _book(tmp_path / "many.xlsx", {"Data": [["ID"], *[[str(index)] for index in range(80)]]})
    result = discovery.discover_excel_structure(_excel(path))
    assert result["status"] == "ok"
    assert result["preview"]["rows"] == [[str(index)] for index in range(50)]
    assert result["records"] == 50 and result["source_records_read"] == 51
    assert result["max_files"] == 1 and result["max_sheets"] == 1


@pytest.mark.parametrize("custom,expected", [([], ["Spalte_1", "Spalte_2", "Spalte_3"]),
                                           (["ID", "ID"], ["ID", "ID_2", "Spalte_3"])])
def test_excel_no_header_width_custom_names_and_first_row_are_preserved(tmp_path, custom, expected):
    path = _book(tmp_path / "headerless.xlsx", {"Data": [["00123", 1, True], ["00456", 2, False]]})
    result = discovery.discover_excel_structure(_excel(path, header_mode="no_header", custom_columns=custom))
    assert result["status"] == "ok" and result["columns"] == expected
    assert result["preview"]["rows"] == [["00123", "1", "True"], ["00456", "2", "False"]]
    assert result["automatic_columns"] == ([] if custom else expected)
    assert result["header_rows"] == 0 and result["records"] == 2


def test_excel_header_only_is_valid_and_formatted_tail_does_not_extend_preview(tmp_path):
    path = _book(tmp_path / "headers.xlsx", {"Data": [["A", "A", None, "Unnamed: 3"]]})
    result = discovery.discover_excel_structure(_excel(path))
    assert result["status"] == "ok" and result["columns"] == ["A", "A_2", "Spalte_3", "Spalte_4"]
    assert result["preview"]["rows"] == [] and result["records"] == 0
    book = import_openpyxl().load_workbook(path)
    book.active["A40"].number_format = "0"
    book.save(path)
    book.close()
    result = discovery.discover_excel_structure(_excel(path))
    assert result["status"] == "ok" and result["preview"]["rows"] == []
    assert result["records"] == 39  # Real physical blank rows, before trailing-blank trim.


def test_excel_all_sheets_strict_error_keeps_sheet_metadata_and_rejects_cached_columns(tmp_path):
    path = _book(tmp_path / "strict.xlsx", {"Good": [["A"], [1]], "Changed": [["B"], [2]]})
    result = discovery.discover_excel_structure(_excel(path, sheet="Changed", all_sheets=True,
        all_sheets_structure_mode="strict", discovered_columns=["OLD"], automatic_columns=["OLD"]))
    assert result["status"] == "error"
    assert result["message"] == "Tabellenblatt 'Changed' besitzt eine abweichende Spaltenstruktur"
    assert result["sheet_names"] == ["Good", "Changed"] and result["selected_sheet"] == "Changed"
    assert result["columns"] == [] and result["raw_columns"] == []
    assert result["automatic_columns"] == [] and result["preview"] == {"columns": [], "rows": []}


def test_excel_all_sheets_flexible_union_and_first_sample_preview(tmp_path):
    path = _book(tmp_path / "flex.xlsx", {"One": [["A"], ["001"]], "Two": [["B", "A"], [2, 3]]})
    result = discovery.discover_excel_structure(_excel(path, all_sheets=True, all_sheets_structure_mode="flexible"))
    assert result["status"] == "ok" and result["columns"] == ["A", "B"]
    assert result["preview"] == {"columns": ["A"], "rows": [["001"]]}
    assert result["records"] == 2 and result["sheets"] == 2


@pytest.mark.parametrize("data_rows,expected_records", [(1, 25), (10, 100)])
def test_excel_all_sheets_bounded_even_sample_25_sheets_100_data_rows(tmp_path, data_rows, expected_records):
    names = [f"Sheet{index:02d}" for index in range(30)]
    path = _book(tmp_path / "many_sheets.xlsx", {name: [["ID"], *[[index] for index in range(data_rows)]] for name in names})
    result = discovery.discover_excel_structure(_excel(path, all_sheets=True))
    expected_indexes = sorted({round(position * 29 / 24) for position in range(25)})
    assert result["status"] == "ok" and result["sampled_sheets"] == [names[index] for index in expected_indexes]
    assert result["sheets"] == 25 and result["records"] == expected_records
    assert result["max_sheets"] == 25 and result["max_records"] == 100
    assert result["header_rows"] == 25 and result["source_records_read"] == expected_records + 25
    assert result["additional_header_pass_sheets"] == []


def test_excel_private_name_header_pass_preserves_alias_context_from_unsampled_sheet(tmp_path):
    private = INTERNAL_PROVENANCE_PREFIX + "Code"
    public = "Quelle_" + private
    names = [f"Sheet{index:02d}" for index in range(30)]
    sampled = {round(position * 29 / 24) for position in range(25)}
    missing = next(index for index in range(30) if index not in sampled)
    sheets = {name: [[private], [1]] for name in names}
    sheets[names[missing]] = [[public], [2]]
    path = _book(tmp_path / "private.xlsx", sheets)
    result = discovery.discover_excel_structure(_excel(path, all_sheets=True))
    assert result["status"] == "ok"
    assert result["raw_columns"] == [private] and result["columns"] == [public + "_2"]
    assert result["preview"]["columns"] == [public + "_2"]
    assert result["additional_header_pass_sheets"] == [names[index] for index in range(30) if index not in sampled]
    assert result["sheets"] == 30 and result["records"] == 25
    assert result["metadata_records"] == 5 and result["header_rows"] == 30
    assert result["source_records_read"] == 60


@pytest.mark.parametrize("kind", ["missing", "unsupported", "invalid", "empty"])
def test_excel_failures_are_json_results_without_cached_success(tmp_path, kind):
    path = tmp_path / ("bad.csv" if kind == "unsupported" else "bad.xlsx")
    if kind == "invalid":
        path.write_bytes(b"not an Excel file")
    elif kind == "empty":
        _book(path, {"Data": []})
    result = discovery.discover_excel_structure(_excel(path, discovered_columns=["Cached"]))
    assert result["status"] == "error" and result["message"]
    assert result["columns"] == [] and result["preview"]["rows"] == []
    json.dumps(result, allow_nan=False)


def test_excel_workbook_closes_after_schema_failure(tmp_path, monkeypatch):
    path = _book(tmp_path / "close.xlsx", {"A": [["A"]], "B": [["B"]]})
    real = discovery.pd.ExcelFile
    closed = []

    class Tracked:
        def __init__(self, *args, **kwargs):
            self.inner = real(*args, **kwargs)

        def __enter__(self):
            return self.inner

        def __exit__(self, *args):
            self.inner.close()
            closed.append(True)

    monkeypatch.setattr(discovery.pd, "ExcelFile", Tracked)
    result = discovery.discover_excel_structure(_excel(path, all_sheets=True))
    assert result["status"] == "error" and closed == [True]
    path.unlink()  # No source file handle is retained on Windows.


def test_mdb_parser_schema_selection_private_names_and_no_business_rows(tmp_path, monkeypatch):
    private = INTERNAL_PROVENANCE_PREFIX + "Code"
    tables = {"Zulu": ["Z"], "alpha": [private, "Quelle_" + private, "00123"]}
    readers = _parser(monkeypatch, tables)
    monkeypatch.setattr(readers, "_inspect_mdb_ado", lambda path: pytest.fail("unexpected fallback"))
    source, snapshot = _mdb(tmp_path, table="missing", discovered_columns=["OLD"])
    original = copy.deepcopy(snapshot)
    events = []
    result = discovery.discover_mdb_structure(snapshot, events.append)
    assert result["status"] == "ok" and result["selected_table"] == "alpha"
    assert result["discovered_tables"] == {"alpha": tables["alpha"], "Zulu": ["Z"]}
    assert result["raw_columns"] == tables["alpha"]
    assert result["columns"] == protect_source_column_names(tables["alpha"])
    assert result["records"] == 0 and result["tables"] == 2 and result["column_count"] == 4
    assert result["preview"] == {"columns": result["columns"], "rows": []}
    assert any(event.get("table") == "alpha" and event["column_count"] == 3 for event in events)
    assert snapshot == original and source.read_bytes().startswith(b"mock reader")
    json.dumps(result, allow_nan=False)


def test_mdb_preserves_available_selected_table(tmp_path, monkeypatch):
    _parser(monkeypatch, {"alpha": ["A"], "Zulu": ["Z"]})
    _source, snapshot = _mdb(tmp_path, table="Zulu")
    result = discovery.discover_mdb_structure(snapshot)
    assert result["status"] == "ok" and result["selected_table"] == "Zulu" and result["columns"] == ["Z"]


@pytest.mark.parametrize("safe", [True, False])
def test_mdb_ado_fallback_preserves_reader_order_and_py314_skip(tmp_path, monkeypatch, safe):
    from app import mdb_reader
    calls = []
    monkeypatch.setattr(mdb_reader, "reader1_runtime_safe", lambda: safe)

    def parser():
        calls.append("parser")
        raise RuntimeError("reader 1 unavailable")

    monkeypatch.setattr(mdb_reader, "_access_parser_class", parser)
    monkeypatch.setattr(mdb_reader, "_inspect_mdb_ado", lambda path: calls.append("ado") or {"Native": ["Date", "Flag"]})
    monkeypatch.setattr(mdb_reader, "_odbc_connection", lambda path: pytest.fail("unexpected ODBC fallback"))
    _source, snapshot = _mdb(tmp_path)
    result = discovery.discover_mdb_structure(snapshot)
    assert result["status"] == "ok" and result["columns"] == ["Date", "Flag"]
    assert calls == (["parser", "ado"] if safe else ["ado"])
    assert result["tables"] == 1 and result["column_count"] == 2


@pytest.mark.parametrize("fail_columns", [False, True])
def test_mdb_odbc_schema_fallback_deduplication_progress_and_native_cleanup(tmp_path, monkeypatch, fail_columns):
    from app import mdb_reader
    closed = []

    class Cursor:
        def tables(self, **kwargs):
            assert kwargs == {"tableType": "TABLE"}
            return [SimpleNamespace(table_name=name) for name in [" Zulu ", "alpha", "MSysObjects", "alpha"]]

        def columns(self, **kwargs):
            if fail_columns:
                raise RuntimeError("native columns failure")
            return [SimpleNamespace(column_name=value) for value in (["ID", "ID", ""] if kwargs["table"] == "alpha" else ["Text"])]

        def close(self):
            closed.append("cursor")

    class Connection:
        def cursor(self):
            return Cursor()

        def close(self):
            closed.append("connection")

    monkeypatch.setattr(mdb_reader, "reader1_runtime_safe", lambda: False)
    monkeypatch.setattr(mdb_reader, "_inspect_mdb_ado", lambda path: {})
    monkeypatch.setattr(mdb_reader, "_odbc_connection", lambda path: (Connection(), "test driver"))
    _source, snapshot = _mdb(tmp_path)
    events = []
    result = discovery.discover_mdb_structure(snapshot, events.append)
    assert closed == ["cursor", "connection"]
    if fail_columns:
        assert result["status"] == "error" and "Reader 3 (ODBC/ACE): native columns failure" in result["message"]
    else:
        assert result["status"] == "ok" and result["discovered_tables"] == {"alpha": ["ID"], "Zulu": ["Text"]}
        assert result["tables"] == 2 and result["column_count"] == 2
        assert any(event["phase"] == "mdb_reader_3" for event in events)


def test_mdb_all_reader_errors_are_preserved_and_cached_schema_is_not_returned(tmp_path, monkeypatch):
    from app import mdb_reader
    monkeypatch.setattr(mdb_reader, "reader1_runtime_safe", lambda: True)

    def failure(name):
        def fail(*args):
            raise RuntimeError(name)
        return fail

    monkeypatch.setattr(mdb_reader, "_access_parser_class", failure("one"))
    monkeypatch.setattr(mdb_reader, "_inspect_mdb_ado", failure("two"))
    monkeypatch.setattr(mdb_reader, "_odbc_connection", failure("three"))
    _source, snapshot = _mdb(tmp_path, discovered_tables={"OLD": ["Cached"]}, table="OLD")
    result = discovery.discover_mdb_structure(snapshot)
    assert result["status"] == "error" and result["columns"] == [] and result["discovered_tables"] == {}
    assert result["message"] == (
        "MDB-Struktur konnte mit keinem Reader gelesen werden. Reader 1 (access-parser): one | "
        "Reader 2 (ADO/Jet/ACE): two | Reader 3 (ODBC/ACE): three"
    )


@pytest.mark.parametrize("file", ["", "missing.mdb", "invalid.xlsx"])
def test_mdb_invalid_source_is_error_before_any_reader(tmp_path, monkeypatch, file):
    from app import mdb_reader
    monkeypatch.setattr(mdb_reader, "_access_parser_class", lambda: pytest.fail("reader must not start"))
    if file == "invalid.xlsx":
        (tmp_path / file).write_bytes(b"wrong suffix")
    result = discovery.discover_mdb_structure({"settings": {"file": file}, "base_directory": str(tmp_path)})
    assert result["status"] == "error" and result["columns"] == []
