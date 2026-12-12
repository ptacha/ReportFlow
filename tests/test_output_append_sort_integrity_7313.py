"""Output limits, empty-source schemas and sorted duplicate marks stay explicit."""
from __future__ import annotations

import copy

import pandas as pd
import pytest

from app.disk_table import quote_identifier
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Output integrity"), run_id="output_integrity")
    try:
        yield instance
    finally:
        instance.close()


def put(runner, name, frame):
    value = runner._store().from_frame(frame, name)
    runner.values[name] = value
    return value


def export(runner, path, inputs, sheets):
    settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    settings.update(output_file_name=str(path), overwrite=True, include_run_info=False, sheets=sheets)
    return runner._excel_export({"id": "excel", "name": "Excel", "type": "excel_export",
                                 "output": "saved", "inputs": inputs, "settings": settings})


def sheet(input_name, name, columns, rename=None):
    return {"input": input_name, "sheet_name": name, "selected_columns": columns,
            "rename_columns": rename or {}}


def test_excel_maximum_text_length_is_saved_and_forwarded_without_truncation(runner, tmp_path):
    text = "x" * 32767
    put(runner, "source", pd.DataFrame({"Text": [text]}))
    path = tmp_path / "maximum.xlsx"
    outcome = export(runner, path, {"source": "source"}, [sheet("source", "Data", ["Text"])])
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        assert workbook["Data"]["A2"].value == text
    finally:
        workbook.close()
    assert outcome.value.head(1)["Text"].iloc[0] == text


@pytest.mark.parametrize("existing", [False, True])
def test_excel_overlong_text_errors_before_publication_and_preserves_existing_file(runner, tmp_path, existing):
    text = "x" * 32768
    source = put(runner, "source", pd.DataFrame({"Text": [text]}))
    path = tmp_path / "must_not_truncate.xlsx"
    original = b"existing-file-must-remain-byte-identical"
    if existing:
        path.write_bytes(original)
    with pytest.raises(ValueError, match=r"32767|32.?767|Zeichen"):
        export(runner, path, {"source": "source"}, [sheet("source", "Data", ["Text"])])
    assert path.read_bytes() == original if existing else not path.exists()
    assert source.head(1)["Text"].iloc[0] == text
    assert not list(tmp_path.glob(".*.tmp.xlsx"))


def test_excel_overlong_renamed_header_errors_instead_of_changing_schema(runner, tmp_path):
    put(runner, "source", pd.DataFrame({"Text": ["data"]}))
    path = tmp_path / "header_must_not_truncate.xlsx"
    with pytest.raises(ValueError, match=r"32767|32.?767|Zeichen"):
        export(runner, path, {"source": "source"}, [sheet("source", "Data", ["Text"], {"Text": "H" * 32768})])
    assert not path.exists()


def test_second_sheet_invalid_value_is_checked_before_opening_workbook(runner, tmp_path, monkeypatch):
    put(runner, "first", pd.DataFrame({"Text": ["valid first sheet"]}))
    put(runner, "second", pd.DataFrame({"Text": ["x" * 32768]}))
    path = tmp_path / "second_sheet_invalid.xlsx"
    original = b"existing-destination"
    path.write_bytes(original)

    def premature_workbook(*args, **kwargs):
        raise AssertionError("The workbook must be created after every configured sheet validates")

    monkeypatch.setattr(import_openpyxl(), "Workbook", premature_workbook)
    with pytest.raises(ValueError, match=r"32767|32.?767|Zeichen"):
        export(runner, path, {"one": "first", "two": "second"}, [
            sheet("one", "First", ["Text"]), sheet("two", "Second", ["Text"]),
        ])
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".*.tmp.xlsx"))


def test_excel_integer_precision_limit_errors_without_replacing_existing_destination(runner, tmp_path):
    number = 1234567890123456789
    source = put(runner, "source", pd.DataFrame({"ID": pd.Series([number], dtype="Int64")}))
    path = tmp_path / "integer_precision.xlsx"
    original = b"existing-destination"
    path.write_bytes(original)
    with pytest.raises(ValueError, match=r"15|Genauigkeit|Präzision|verlustfrei"):
        export(runner, path, {"source": "source"}, [sheet("source", "Data", ["ID"])])
    assert path.read_bytes() == original
    assert source.head(1)["ID"].iloc[0] == number
    assert not list(tmp_path.glob(".*.tmp.xlsx"))


def test_excel_fifteen_digit_integer_is_saved_exactly_as_a_numeric_cell(runner, tmp_path):
    number = 999999999999999
    put(runner, "source", pd.DataFrame({"ID": pd.Series([number], dtype="Int64")}))
    path = tmp_path / "integer_boundary.xlsx"
    outcome = export(runner, path, {"source": "source"}, [sheet("source", "Data", ["ID"])])
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        assert workbook["Data"]["A2"].data_type == "n"
        assert workbook["Data"]["A2"].value == number
    finally:
        workbook.close()
    assert outcome.value.head(1)["ID"].iloc[0] == number
    assert outcome.value.logical_types["ID"] == "integer"


def test_excel_explicit_text_integer_preserves_all_digits_and_text_type(runner, tmp_path):
    text = "1234567890123456789"
    put(runner, "source", pd.DataFrame({"ID": pd.Series([text], dtype="string")}))
    path = tmp_path / "integer_as_text.xlsx"
    outcome = export(runner, path, {"source": "source"}, [sheet("source", "Data", ["ID"])])
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        assert workbook["Data"]["A2"].data_type == "s"
        assert workbook["Data"]["A2"].value == text
    finally:
        workbook.close()
    assert outcome.value.head(1)["ID"].iloc[0] == text
    assert outcome.value.logical_types["ID"] == "text"


def test_excel_float_that_changes_during_writer_serialization_errors_before_publication(runner, tmp_path):
    number = 1.2345678901234567
    put(runner, "source", pd.DataFrame({"Amount": pd.Series([number], dtype="Float64")}))
    path = tmp_path / "float_precision.xlsx"
    with pytest.raises(ValueError, match=r"15|16|Genauigkeit|Präzision|verlustfrei"):
        export(runner, path, {"source": "source"}, [sheet("source", "Data", ["Amount"])])
    assert not path.exists()


def test_excel_ordinary_float_values_remain_numeric_and_unchanged(runner, tmp_path):
    numbers = [0.1, 1 / 3]
    put(runner, "source", pd.DataFrame({"Amount": pd.Series(numbers, dtype="Float64")}))
    path = tmp_path / "normal_floats.xlsx"
    outcome = export(runner, path, {"source": "source"}, [sheet("source", "Data", ["Amount"])])
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        assert [workbook["Data"].cell(row=row, column=1).value for row in (2, 3)] == numbers
        assert all(workbook["Data"].cell(row=row, column=1).data_type == "n" for row in (2, 3))
    finally:
        workbook.close()
    assert outcome.value.head(2)["Amount"].tolist() == numbers


def test_every_configured_sheet_is_saved_even_when_two_roles_use_same_source(runner, tmp_path):
    put(runner, "source", pd.DataFrame({"ID": ["00123"], "Value": ["second"]}))
    path = tmp_path / "two_views.xlsx"
    outcome = export(runner, path, {"one": "source", "two": "source"}, [
        sheet("one", "First", ["ID"]), sheet("two", "Second", ["ID", "Value"], {"Value": "Label"}),
    ])
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        assert workbook.sheetnames == ["First", "Second"]
        assert list(workbook["First"].values) == [("ID",), ("00123",)]
        assert list(workbook["Second"].values) == [("ID", "Label"), ("00123", "second")]
    finally:
        workbook.close()
    assert list(outcome.value.columns) == ["ID"]
    assert len(outcome.extras) == 1
    assert next(iter(outcome.extras.values())).head(5).to_dict("records") == [{"ID": "00123", "Label": "second"}]


def test_configured_empty_sheet_keeps_headers_and_a_downstream_output(runner, tmp_path):
    put(runner, "source", pd.DataFrame({"ID": ["A"]}))
    put(runner, "empty", pd.DataFrame({"EmptyID": pd.Series(dtype="string")}))
    path = tmp_path / "empty_sheet.xlsx"
    outcome = export(runner, path, {"one": "source", "two": "empty"}, [
        sheet("one", "Data", ["ID"]), sheet("two", "Empty", ["EmptyID"]),
    ])
    workbook = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        assert workbook.sheetnames == ["Data", "Empty"]
        assert list(workbook["Empty"].values) == [("EmptyID",)]
    finally:
        workbook.close()
    assert len(outcome.extras) == 1
    empty = next(iter(outcome.extras.values()))
    assert empty.row_count == 0
    assert list(empty.columns) == ["EmptyID"]


def test_excel_missing_selected_columns_keep_existing_skip_policy(runner, tmp_path):
    put(runner, "source", pd.DataFrame({"ID": ["00123"]}))
    outcome = export(runner, tmp_path / "missing_skipped.xlsx", {"source": "source"}, [
        sheet("source", "Data", ["ID", "Missing"]),
    ])
    assert list(outcome.value.columns) == ["ID"]
    assert outcome.value.head(1)["ID"].iloc[0] == "00123"


def append_step(mode):
    return {"type": "append_tables", "output": "appended", "inputs": {"source_1": "empty", "source_2": "data"},
            "settings": {"column_structure_mode": mode, "empty_table_action": "skip"}}


def test_flexible_append_retains_empty_first_source_columns_advertised_to_successors(runner):
    first = put(runner, "empty", pd.DataFrame({"EmptyOnly": pd.Series(dtype="string"),
                                               "Shared": pd.Series(dtype="string")}))
    second = put(runner, "data", pd.DataFrame({"Shared": ["S"], "DataOnly": ["00123"]}))
    step = append_step("flexible")
    declared = infer_step_schema(step, {"empty": list(first.columns), "data": list(second.columns)})
    result = runner._append_tables(step).value
    assert list(result.columns) == declared == ["EmptyOnly", "Shared", "DataOnly"]
    row = result.head(1).iloc[0]
    assert pd.isna(row["EmptyOnly"])
    assert row["Shared"] == "S" and row["DataOnly"] == "00123"


@pytest.mark.parametrize("second_columns", [["Shared", "Different"], ["Shared", "EmptyOnly"]])
def test_strict_append_checks_empty_first_source_structure(runner, second_columns):
    put(runner, "empty", pd.DataFrame({"EmptyOnly": pd.Series(dtype="string"), "Shared": pd.Series(dtype="string")}))
    put(runner, "data", pd.DataFrame({column: ["value"] for column in second_columns}))
    with pytest.raises(ValueError, match="Struktur|Spalten|Streng"):
        runner._append_tables(append_step("strict"))


def test_all_empty_flexible_append_retains_union_schema_and_declared_types(runner):
    put(runner, "empty", pd.DataFrame({"ID": pd.Series(dtype="string")}))
    put(runner, "data", pd.DataFrame({"Count": pd.Series(dtype="Int64")}))
    result = runner._append_tables(append_step("flexible")).value
    assert result.row_count == 0
    assert list(result.columns) == ["ID", "Count"]
    assert result.logical_types == {"ID": "text", "Count": "integer"}


def test_empty_text_source_does_not_change_populated_append_column_to_text(runner):
    put(runner, "empty", pd.DataFrame({"ID": pd.Series(dtype="string")}))
    put(runner, "data", pd.DataFrame({"ID": pd.Series([123], dtype="Int64")}))
    result = runner._append_tables(append_step("flexible")).value
    assert result.logical_types["ID"] == "integer"
    assert result.head(1)["ID"].tolist() == [123]


def test_mixed_append_preserves_raw_values_before_existing_public_text_policy(runner):
    put(runner, "empty", pd.DataFrame({"ID": pd.Series([123], dtype="Int64")}))
    put(runner, "data", pd.DataFrame({"ID": pd.Series(["00123"], dtype="string")}))
    result = runner._append_tables(append_step("flexible")).value
    column = quote_identifier(result.physical_column("ID"))
    with runner._store().connect() as connection:
        raw = connection.execute(
            f"SELECT typeof({column}), {column} FROM {quote_identifier(result.table_name)} ORDER BY rowid"
        ).fetchall()
    assert raw == [("integer", 123), ("text", "00123")]
    assert result.logical_types["ID"] == "text"
    assert result.head(2)["ID"].tolist() == ["123", "00123"]


def test_strict_append_keeps_explicit_error_policy_for_an_empty_source(runner):
    put(runner, "empty", pd.DataFrame({"ID": pd.Series(dtype="string")}))
    put(runner, "data", pd.DataFrame({"ID": pd.Series(["00123"], dtype="string")}))
    step = append_step("strict")
    step["settings"]["empty_table_action"] = "error"
    with pytest.raises(ValueError, match="leer"):
        runner._append_tables(step)


def test_append_rejects_lossy_integer_float_promotion_before_creating_output(runner, monkeypatch):
    number = 9007199254740993
    integers = put(runner, "empty", pd.DataFrame({"Amount": pd.Series([number], dtype="Int64")}))
    floats = put(runner, "data", pd.DataFrame({"Amount": pd.Series([2.5], dtype="Float64")}))

    def premature_output(*args, **kwargs):
        raise AssertionError("A lossy append must fail before creating its output table")

    monkeypatch.setattr(runner._store(), "create_as_select", premature_output)
    with pytest.raises(ValueError, match=r"Genauigkeit|Präzision|verlustfrei|Ganzzahl|Fließkomma"):
        runner._append_tables(append_step("flexible"))
    assert integers.logical_types["Amount"] == "integer"
    assert integers.head(1)["Amount"].tolist() == [number]
    assert floats.logical_types["Amount"] == "float"
    assert floats.head(1)["Amount"].tolist() == [2.5]


def test_append_allows_exact_large_integer_float_promotion(runner):
    number = 2 ** 60
    put(runner, "empty", pd.DataFrame({"Amount": pd.Series([number], dtype="Int64")}))
    put(runner, "data", pd.DataFrame({"Amount": pd.Series([2.5], dtype="Float64")}))
    result = runner._append_tables(append_step("flexible")).value
    values = result.head(2)["Amount"].tolist()
    assert result.logical_types["Amount"] == "float"
    assert values == [float(number), 2.5]
    assert int(values[0]) == number


def test_append_empty_integer_source_allows_nonempty_float_source(runner):
    put(runner, "empty", pd.DataFrame({"Amount": pd.Series(dtype="Int64")}))
    put(runner, "data", pd.DataFrame({"Amount": pd.Series([2.5], dtype="Float64")}))
    result = runner._append_tables(append_step("flexible")).value
    assert result.logical_types["Amount"] == "float"
    assert result.head(1)["Amount"].tolist() == [2.5]


@pytest.mark.parametrize("ascending", [True, False])
def test_sort_keeps_duplicate_representative_highlights_on_the_corresponding_records(runner, tmp_path, ascending):
    put(runner, "source", pd.DataFrame({"ID": [3, 1, 3, 2, 1], "Value": ["3a", "1a", "3b", "unique", "1b"]}))
    dedup = runner._deduplicate({"type": "deduplicate", "output": "deduped", "inputs": {"source": "source"},
                                 "settings": {"deduplication": {"columns_mode": "selected", "columns": ["ID"],
                                     "keep": "first", "case_sensitive": True, "highlight_duplicates_in_cleaned": True}}})
    runner.values["deduped"] = dedup.value
    sorted_ref = runner._sort_rows({"type": "sort_rows", "output": "sorted", "inputs": {"source": "deduped"},
                                     "settings": {"columns": [{"column": "ID", "ascending": ascending}]}})
    runner.values["sorted"] = sorted_ref
    path = tmp_path / "highlight_sorted.xlsx"
    export(runner, path, {"source": "sorted"}, [sheet("source", "Data", ["ID", "Value"])])
    workbook = import_openpyxl().load_workbook(path, read_only=False, data_only=True)
    try:
        worksheet = workbook["Data"]
        assert [worksheet.cell(row=row, column=1).value for row in range(2, 5)] == sorted([1, 2, 3], reverse=not ascending)
        for row in range(2, 5):
            should_mark = worksheet.cell(row=row, column=1).value in {1, 3}
            for column in (1, 2):
                cell = worksheet.cell(row=row, column=column)
                if should_mark:
                    assert cell.fill.fill_type == "solid"
                    assert cell.fill.fgColor.rgb == "FFFFE3E3"
                else:
                    assert cell.fill.fill_type is None
    finally:
        workbook.close()
