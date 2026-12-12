"""External headers cannot overwrite private provenance or trigger type conversion."""
from __future__ import annotations

import copy
import csv
from pathlib import Path
from unittest.mock import patch
import zipfile

import pandas as pd
import pytest

from app.columns import normalize_column_names, normalize_source_column_names, protect_source_column_names
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


PRIVATE = PROVENANCE_SOURCE_ROW
SUFFIX = PRIVATE + "_Business"
LITERAL = "Quelle_" + PRIVATE
PUBLIC = LITERAL + "_2"


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Source header boundary"), run_id="header_boundary")
    instance.chunk_size = 2
    try:
        yield instance
    finally:
        instance.close()


def task(kind, **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    settings.update(overrides)
    return {"type": kind, "inputs": {}, "output": "raw", "settings": settings}


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output, delimiter=";")
        writer.writerow(columns)
        writer.writerows(rows)


def test_only_external_headers_are_aliased_without_hiding_or_colliding():
    headers = [PRIVATE, SUFFIX, LITERAL, "__reportflow_herkunft_BilanzZeile", "Value"]
    protected = normalize_source_column_names(headers)
    assert protected == [PUBLIC, "Quelle_" + SUFFIX, LITERAL, "Quelle___reportflow_herkunft_BilanzZeile", "Value"]
    assert normalize_source_column_names(protected) == protected
    assert normalize_column_names(headers) == headers
    assert protect_source_column_names([PRIVATE], source_columns=[LITERAL, PRIVATE]) == [PUBLIC]


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge", "excel_load"])
@pytest.mark.parametrize("no_header", [False, True])
def test_source_headers_keep_literal_values_across_chunks_and_schema(runner, tmp_path, kind, no_header):
    headers = ["ID", PRIVATE, SUFFIX, LITERAL, "When"]
    rows = [[str(index), "00123", "000456", "literal", "24.10.2026"] for index in range(5)]
    source = tmp_path / ("source.xlsx" if kind == "excel_load" else "source.csv")
    if kind == "excel_load":
        workbook = import_openpyxl().Workbook()
        worksheet = workbook.active
        worksheet.title = "Data"
        if not no_header:
            worksheet.append(headers)
        for row in rows:
            worksheet.append(row)
        workbook.save(source)
        workbook.close()
    else:
        if no_header:
            with source.open("w", encoding="utf-8-sig", newline="") as output:
                csv.writer(output, delimiter=";").writerows(rows)
        else:
            write_csv(source, headers, rows)
    options = dict(file=str(source), source_directory=str(tmp_path), recursive=False,
                   csv_format_mode="manual", encoding="utf-8-sig", delimiter=";", sheet="Data",
                   header_mode="no_header" if no_header else "first_row", custom_columns=headers if no_header else [],
                   discovered_columns=[] if no_header else headers, add_source_sheet_column=False,
                   add_source_file_column=False, add_source_path_column=False)
    step = task(kind, **options)
    original_step = copy.deepcopy(step)
    before = source.read_bytes()
    ref = getattr(runner, "_" + kind)(step)
    observed = drop_internal_provenance(ref.head(10))
    expected_headers = normalize_source_column_names(headers)
    assert observed.columns.tolist() == expected_headers
    assert observed.values.tolist() == rows
    assert all(ref.logical_types[column] == "text" for column in expected_headers)
    assert ref.logical_types[PRIVATE] == "integer"
    assert ref.head(10)[PRIVATE].tolist() == list(range(1 if no_header else 2, 6 if no_header else 7))
    assert infer_step_schema(step, {}) == expected_headers
    assert step == original_step
    assert source.read_bytes() == before


@pytest.mark.parametrize("zipped", [False, True])
@pytest.mark.parametrize("selected", [False, True])
def test_csv_merge_reserves_later_literal_alias_before_first_chunk(runner, tmp_path, zipped, selected):
    folder = tmp_path / "inputs"
    folder.mkdir()
    first = folder / "a.csv"
    second = folder / "b.csv"
    write_csv(first, ["ID", PRIVATE], [["a", "00123"], ["b", "00456"], ["c", "00789"]])
    write_csv(second, ["ID", LITERAL], [["d", "literal"]])
    step = task("csv_merge", source_directory=str(folder), recursive=False, csv_format_mode="manual",
                encoding="utf-8-sig", delimiter=";", header_mode="each_file", column_structure_mode="flexible",
                discovered_columns=["ID", PRIVATE, LITERAL], selected_columns=[PRIVATE] if selected else [],
                add_source_file_column=False, add_source_path_column=False)
    if zipped:
        archive = tmp_path / "inputs.zip"
        with zipfile.ZipFile(archive, "w") as output:
            output.write(first, "a.csv")
            output.write(second, "b.csv")
        runner.values["members"] = runner._zip_content({"type": "zip_content", "inputs": {}, "output": "members", "settings": {"file": str(archive)}})
        step["inputs"] = {"source": "members"}
    if selected:
        step["settings"]["missing_column_action"] = "fill"
    before = copy.deepcopy(step)
    ref = runner._csv_merge(step)
    frame = drop_internal_provenance(ref.head(10))
    assert frame[PUBLIC].tolist() == ["00123", "00456", "00789", ""]
    if not selected:
        assert frame[LITERAL].tolist() == ["", "", "", "literal"]
    else:
        assert frame.columns.tolist() == [PUBLIC]
    assert all(ref.logical_types[column] == "text" for column in frame.columns)
    assert step == before


@pytest.mark.parametrize("reverse", [False, True])
def test_excel_all_sheets_reserves_literal_alias_across_sheets(runner, tmp_path, reverse):
    source = tmp_path / "sheets.xlsx"
    workbook = import_openpyxl().Workbook()
    workbook.remove(workbook.active)
    sheets = [("Private", PRIVATE, "00123"), ("Literal", LITERAL, "literal")]
    for title, column, value in reversed(sheets) if reverse else sheets:
        worksheet = workbook.create_sheet(title)
        worksheet.append(["ID", column])
        worksheet.append([title, value])
    workbook.save(source)
    workbook.close()
    step = task("excel_load", file=str(source), all_sheets=True, all_sheets_structure_mode="flexible",
                add_source_sheet_column=False, add_source_file_column=False, add_source_path_column=False)
    result = runner._excel_load(step)
    observed = drop_internal_provenance(result.head(10)).set_index("ID")
    assert observed.loc["Private", PUBLIC] == "00123"
    assert observed.loc["Literal", LITERAL] == "literal"
    assert pd.isna(observed.loc["Private", LITERAL])
    assert pd.isna(observed.loc["Literal", PUBLIC])


@pytest.mark.parametrize("reader,empty", [("standard", False), ("standard", True), ("ado-oledb", False), ("odbc-ace", False)])
def test_mdb_selected_source_column_uses_full_native_schema_for_safe_alias(runner, tmp_path, reader, empty):
    source = tmp_path / "source.mdb"
    source.write_bytes(b"MDB reader boundary fixture")
    step = task("mdb_load", file=str(source), table="Data", selected_columns=[PRIVATE],
                discovered_columns=[PRIVATE, LITERAL], discovered_tables={"Data": [PRIVATE, LITERAL]},
                add_source_file_column=False, add_source_path_column=False, add_source_table_column=False)
    def chunks(*args, **kwargs):
        mode = "ado-oledb" if "mode" not in kwargs else kwargs["mode"]
        if mode != reader:
            raise RuntimeError("Reader unavailable in boundary test")
        assert kwargs["selected_columns"] == [PRIVATE]
        if not empty:
            yield pd.DataFrame({PRIVATE: ["00123"]})
            yield pd.DataFrame({PRIVATE: ["00456"]})
    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
         patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=chunks), \
         patch("app.tasks.mdb_runtime.iter_mdb_ado_chunks", side_effect=chunks):
        result = runner._mdb_load(step)
    frame = drop_internal_provenance(result.head(10))
    assert frame.columns.tolist() == [PUBLIC]
    assert frame[PUBLIC].tolist() == ([] if empty else ["00123", "00456"])
    assert result.logical_types[PUBLIC] == "text"
    assert infer_step_schema(step, {}) == [PUBLIC]


def test_stale_csv_alias_selection_is_rejected_when_later_literal_makes_it_ambiguous(runner, tmp_path):
    write_csv(tmp_path / "a.csv", [PRIVATE], [["00123"]])
    write_csv(tmp_path / "b.csv", [LITERAL], [["literal"]])
    step = task("csv_merge", source_directory=str(tmp_path), recursive=False, csv_format_mode="manual",
                encoding="utf-8-sig", delimiter=";", header_mode="each_file", column_structure_mode="flexible",
                discovered_columns=[LITERAL], selected_columns=[LITERAL], missing_column_action="fill")
    with pytest.raises(ValueError, match="Spaltenstruktur erneut ermitteln"):
        runner._csv_merge(step)


def test_mdb_legacy_recovery_updates_safe_business_alias_and_keeps_provenance(runner, tmp_path):
    source = tmp_path / "recover.mdb"
    source.write_bytes(b"MDB reader boundary fixture")
    columns = ["ID", PRIVATE, LITERAL, "abc", "ABC"]
    step = task("mdb_load", file=str(source), table="Data", discovered_columns=columns,
                discovered_tables={"Data": columns}, add_source_table_column=False,
                add_source_file_column=False, add_source_path_column=False)
    primary = pd.DataFrame([["a", None, "literal", None, None]], columns=columns, dtype=object)
    primary.attrs["mdb_decoded_columns"] = ["ID", LITERAL]
    primary.attrs["mdb_all_non_empty_counts"] = {"ID": 1, LITERAL: 1}
    recovered = pd.DataFrame([["a", "00123", "literal", "lower", "UPPER"]], columns=columns, dtype=object)
    recovered.attrs["mdb_decoded_columns"] = columns
    def chunks(*args, **kwargs):
        yield primary.copy() if kwargs["mode"] == "standard" else recovered.copy()
    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
         patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=chunks), \
         patch("app.tasks.mdb_runtime.iter_mdb_ado_chunks", side_effect=AssertionError("Legacy recovery must finish before fallback")):
        result = runner._mdb_load(step)
    frame = result.head(10)
    assert frame[PUBLIC].tolist() == ["00123"]
    assert frame["abc"].tolist() == ["lower"]
    assert frame["ABC"].tolist() == ["UPPER"]
    assert frame[PRIVATE].tolist() == [1]
    assert result.logical_types[PUBLIC] == "text"


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("all_sheets", [False, True])
def test_xls_native_reader_values_use_text_with_safe_source_headers(runner, tmp_path, monkeypatch, preview, all_sheets):
    import sys
    from types import SimpleNamespace
    import xlrd
    source = tmp_path / "native.xls"
    source.write_bytes(b"XLS reader boundary fixture")
    headers = ["ID", PRIVATE, "Date", "Flag", LITERAL]
    rows = [headers, ["a", 1.0, 46000.0, 1, "literal"], ["b", 2.0, None, 0, "text"]]
    types = [[1] * len(headers), [1, 2, 3, 4, 1], [1, 2, 0, 4, 1]]
    sheet = SimpleNamespace(name="Data", nrows=len(rows), ncols=len(headers),
        cell=lambda row, column: SimpleNamespace(value=rows[row][column], ctype=types[row][column]))
    workbook = SimpleNamespace(nsheets=1, datemode=0, sheet_names=lambda: ["Data"],
        sheet_by_index=lambda index: sheet, unload_sheet=lambda index: None, release_resources=lambda: None)
    monkeypatch.setitem(sys.modules, "xlrd", SimpleNamespace(open_workbook=lambda *args, **kwargs: workbook,
        XL_CELL_DATE=3, XL_CELL_BOOLEAN=4, xldate_as_datetime=xlrd.xldate_as_datetime))
    runner.preview_mode = preview
    step = task("excel_load", file=str(source), all_sheets=all_sheets, add_source_sheet_column=False)
    result = runner._excel_load(step)
    observed = drop_internal_provenance(result.head(10))
    assert observed[PUBLIC].tolist() == ["1.0", "2.0"]
    assert observed["Date"].iloc[0] == xlrd.xldate_as_datetime(46000.0, 0).isoformat(sep=" ")
    assert pd.isna(observed["Date"].iloc[1])
    assert observed["Flag"].tolist() == ["True", "False"]
    assert result.head(10)[PRIVATE].tolist() == [2, 3]
    assert all(result.logical_types[column] == "text" for column in observed.columns)


@pytest.mark.parametrize("kind", ["csv_merge", "excel_load"])
def test_source_discovery_preview_matches_safe_aliases_across_sources(tmp_path, monkeypatch, kind):
    from PySide6.QtWidgets import QApplication
    from app.ui import dialogs
    application = QApplication.instance() or QApplication(["source-provenance-preview"])
    captured = []
    class Preview:
        def __init__(self, title, frame, *args):
            captured.append(frame.copy())
        def exec(self):
            return 0
    monkeypatch.setattr(dialogs, "SourceTablePreviewDialog", Preview)
    if kind == "csv_merge":
        write_csv(tmp_path / "a.csv", ["ID", PRIVATE], [["private", "00123"]])
        write_csv(tmp_path / "b.csv", ["ID", LITERAL], [["literal", "business"]])
        step = task(kind, source_directory=str(tmp_path), recursive=False, csv_format_mode="manual",
            delimiter=";", encoding="utf-8-sig", header_mode="each_file", column_structure_mode="flexible")
    else:
        source = tmp_path / "sheets.xlsx"
        workbook = import_openpyxl().Workbook()
        first = workbook.active
        first.title = "Private"
        first.append(["ID", PRIVATE])
        first.append(["private", "00123"])
        other = workbook.create_sheet("Literal")
        other.append(["ID", LITERAL])
        other.append(["literal", "business"])
        workbook.save(source)
        workbook.close()
        step = task(kind, file=str(source), all_sheets=True, all_sheets_structure_mode="flexible", add_source_sheet_column=False)
    page = dialogs.SettingsPage(kind, step["settings"])
    target = dialogs.DiscoveredColumnViewer([])
    try:
        assert page._discover_columns(kind, target, show_preview=True, show_messages=False)
        assert target.values() == ["ID", PUBLIC, LITERAL]
        assert captured[0][PUBLIC].iloc[0] == "00123"
        if kind == "csv_merge":
            assert captured[0][LITERAL].iloc[1] == "business"
    finally:
        target.close()
        target.deleteLater()
        page.close()
        page.deleteLater()
        application.processEvents()


@pytest.mark.parametrize("declared", [False, True])
def test_mdb_reader_schema_metadata_reserves_recovered_later_columns(runner, tmp_path, declared):
    from app.mdb_reader import MDBContentError
    source = tmp_path / "dynamic.mdb"
    source.write_bytes(b"MDB reader boundary fixture")
    step = task("mdb_load", file=str(source), table="Data", discovered_columns=[PRIVATE],
                add_source_table_column=False, add_source_file_column=False, add_source_path_column=False)
    def chunks(*args, **kwargs):
        first = pd.DataFrame({PRIVATE: ["00123"]})
        if declared:
            first.attrs["mdb_decoded_columns"] = [PRIVATE, LITERAL]
        yield first
        yield pd.DataFrame({PRIVATE: ["00456"], LITERAL: ["literal"]})
    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
         patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=chunks), \
         patch("app.tasks.mdb_runtime.iter_mdb_ado_chunks", side_effect=chunks):
        if not declared:
            with pytest.raises(MDBContentError):
                runner._mdb_load(step)
            with runner._store().connect() as connection:
                assert not connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%retry%'").fetchall()
            return
        result = runner._mdb_load(step)
    frame = drop_internal_provenance(result.head(10))
    assert frame[PUBLIC].tolist() == ["00123", "00456"]
    assert pd.isna(frame[LITERAL].iloc[0])
    assert frame[LITERAL].iloc[1] == "literal"


@pytest.mark.parametrize("kind", ["csv_merge", "excel_load"])
def test_discovery_reserves_literal_alias_in_unsampled_early_gap(tmp_path, monkeypatch, kind):
    from PySide6.QtWidgets import QApplication
    from app.ui import dialogs
    application = QApplication.instance() or QApplication(["source-provenance-gap"])
    count = dialogs.DEFAULT_PREVIEW_FILES + 5
    all_indexes = list(range(count))
    sampled = set(dialogs.SettingsPage._sample_paths(all_indexes, dialogs.DEFAULT_PREVIEW_FILES))
    literal_index = next(index for index in all_indexes if index not in sampled)
    if kind == "csv_merge":
        for index in all_indexes:
            column = LITERAL if index == literal_index else PRIVATE
            write_csv(tmp_path / f"{index:03d}.csv", ["ID", column], [[str(index), "00123"]])
        step = task(kind, source_directory=str(tmp_path), recursive=False, csv_format_mode="manual",
            delimiter=";", encoding="utf-8-sig", header_mode="each_file", column_structure_mode="flexible")
    else:
        source = tmp_path / "many_sheets.xlsx"
        workbook = import_openpyxl().Workbook()
        workbook.remove(workbook.active)
        for index in all_indexes:
            worksheet = workbook.create_sheet(str(index))
            worksheet.append(["ID", LITERAL if index == literal_index else PRIVATE])
            worksheet.append([str(index), "00123"])
        workbook.save(source)
        workbook.close()
        step = task(kind, file=str(source), all_sheets=True, all_sheets_structure_mode="flexible", add_source_sheet_column=False)
    page = dialogs.SettingsPage(kind, step["settings"])
    target = dialogs.DiscoveredColumnViewer([])
    try:
        assert page._discover_columns(kind, target, show_preview=False, show_messages=False)
        assert target.values() == ["ID", PUBLIC, LITERAL]
    finally:
        target.close()
        target.deleteLater()
        page.close()
        page.deleteLater()
        application.processEvents()


def test_case_insensitive_csv_comparison_cannot_merge_generated_alias_with_literal_header(runner, tmp_path):
    literal_lower = LITERAL.lower()
    write_csv(tmp_path / "a.csv", ["ID", PRIVATE], [["a", "00123"]])
    write_csv(tmp_path / "b.csv", ["ID", literal_lower], [["b", "literal"]])
    step = task("csv_merge", source_directory=str(tmp_path), recursive=False, csv_format_mode="manual",
                delimiter=";", encoding="utf-8-sig", header_mode="each_file", column_structure_mode="flexible",
                column_name_comparison="insensitive", add_source_file_column=False, add_source_path_column=False)
    result = runner._csv_merge(step)
    frame = drop_internal_provenance(result.head(10))
    assert frame[PUBLIC].tolist() == ["00123", ""]
    assert frame[literal_lower].tolist() == ["", "literal"]


def test_private_csv_context_requests_complete_upstream_file_list(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from app.ui import dialogs
    application = QApplication.instance() or QApplication(["source-provenance-complete-list"])
    write_csv(tmp_path / "a.csv", [PRIVATE], [["00123"]])
    page = dialogs.SettingsPage("csv_merge", task("csv_merge", csv_format_mode="manual")["settings"])
    option = {"value": "source", "checkpoint_database": "available.sqlite", "checkpoint_table": "members", "checkpoint_limited": True}
    requests = []
    monkeypatch.setattr(page, "_selected_source_output_option", lambda: option)
    monkeypatch.setattr(page, "_request_source_preview", requests.append, raising=False)
    try:
        with pytest.raises(dialogs.SourcePreviewPending):
            page._candidate_csv_structure_references(complete=True)
        assert requests == ["source"]
    finally:
        page.close()
        page.deleteLater()
        application.processEvents()


def test_report_only_csv_merge_uses_complete_discovered_alias_context(runner):
    from types import SimpleNamespace
    from app.tasks.csv_source_listing import empty_csv_merge_result
    step = task("csv_merge", discovered_columns=[PRIVATE, LITERAL], selected_columns=[PRIVATE],
                add_source_file_column=False, add_source_path_column=False)
    report = SimpleNamespace(outcome=lambda value: value)
    result = empty_csv_merge_result(runner, step, step["settings"], report)
    assert list(result.columns) == infer_step_schema(step, {}) == [PUBLIC]
    assert result.logical_types[PUBLIC] == "text"


def test_insensitive_private_source_spellings_merge_while_literal_alias_stays_distinct(runner, tmp_path):
    literal_lower = LITERAL.lower()
    write_csv(tmp_path / "a.csv", ["ID", PRIVATE], [["a", "00123"]])
    write_csv(tmp_path / "b.csv", ["ID", PRIVATE.lower()], [["b", "00456"]])
    write_csv(tmp_path / "c.csv", ["ID", literal_lower], [["c", "literal"]])
    step = task("csv_merge", source_directory=str(tmp_path), recursive=False, csv_format_mode="manual",
                delimiter=";", encoding="utf-8-sig", header_mode="each_file", column_structure_mode="flexible",
                column_name_comparison="insensitive", add_source_file_column=False, add_source_path_column=False)
    result = runner._csv_merge(step)
    frame = drop_internal_provenance(result.head(10))
    assert frame.columns.tolist() == ["ID", PUBLIC, literal_lower]
    assert frame[PUBLIC].tolist() == ["00123", "00456", ""]
    assert frame[literal_lower].tolist() == ["", "", "literal"]
