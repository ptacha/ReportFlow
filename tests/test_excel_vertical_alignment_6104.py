from __future__ import annotations

import copy
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pandas as pd
import pytest

from app.branding import APP_NAME, APP_VERSION
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEI_VORHANDEN


@pytest.fixture
def runner(tmp_path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "vertical_alignment", "name": "Ausrichtung", "steps": [], "options": {}}
    instance = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="alignment")
    try:
        yield instance
    finally:
        instance.close()


def _mixed_frame():
    return pd.DataFrame({
        "Text": ["Zeile 1\nZeile 2", "=1+1", None],
        "Betrag": [12.5, -2.75, None],
        "Anzahl": pd.Series([1, 0, None], dtype="Int64"),
        "Datum": [date(2026, 9, 14), date(2026, 9, 15), None],
        "Zeitpunkt": [datetime(2026, 9, 14, 13, 25, 40), datetime(2026, 9, 15, 8, 9, 10), None],
        "Standarddatum": [date(2026, 9, 14), date(2026, 9, 15), None],
        "Standardzeitpunkt": [datetime(2026, 9, 14, 13, 25, 40), datetime(2026, 9, 15, 8, 9, 10), None],
        "Aktiv": pd.Series([True, False, None], dtype="boolean"),
        "Leer": [None, None, None],
    })


def _mixed_ref(runner, label="mixed", frame=None):
    store = runner._store()
    name = store.new_name(label)
    store.append_frame(
        name, _mixed_frame() if frame is None else frame, create=True,
        logical_types={"Datum": "date", "Zeitpunkt": "datetime", "Standarddatum": "date",
                       "Standardzeitpunkt": "datetime", "Aktiv": "boolean"},
        display_formats={"Datum": "%d.%m.%Y", "Zeitpunkt": "%d.%m.%Y %H:%M:%S"},
    )
    return store.ref(name)


def _export(runner, refs, *, include_info=True):
    settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    inputs = {}
    sheets = []
    for index, ref in enumerate(refs, start=1):
        input_name = "source" if index == 1 else f"sheet_{index}"
        reference = f"source_{index}"
        runner.values[reference] = ref
        inputs[input_name] = reference
        sheets.append({"input": input_name, "sheet_name": f"Daten {index}",
                       "selected_columns": list(ref.columns), "rename_columns": {}})
    settings.update(output_file_name="alignment.xlsx", overwrite=True,
                    include_run_info=include_info, sheets=sheets)
    outcome = runner._excel_export({"id": "excel", "type": "excel_export", "inputs": inputs,
                                    "output": "exported", "settings": settings})
    assert outcome.result_file is not None
    return Path(outcome.result_file)


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("include_info", [False, True])
def test_all_export_sheets_center_each_cell_without_changing_other_formatting(runner, preview, include_info):
    runner.preview_mode = preview
    path = _export(runner, [_mixed_ref(runner, "first"), _mixed_ref(runner, "second")],
                   include_info=include_info)
    if preview:
        assert "preview_exports" in path.parts
    workbook = import_openpyxl().load_workbook(path)
    try:
        assert workbook.sheetnames == ["Daten 1", "Daten 2"] + (["SysInfo"] if include_info else [])
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    assert cell.alignment.vertical == "center", (sheet.title, cell.coordinate)
            if sheet.title == "SysInfo":
                assert sheet["A1"].alignment.horizontal == "center"
                assert sheet["B1"].alignment.horizontal == "center"
                assert sheet["A1"].font.bold
                assert sheet["A2"].alignment.horizontal == "left"
                assert sheet["B2"].alignment.horizontal == "left"
                assert sheet["A2"].border.bottom.style == "thin"
                assert sheet["B2"].value == APP_NAME
                assert sheet["B3"].value == APP_VERSION
                continue
            assert sheet.freeze_panes == "A2"
            assert sheet.auto_filter.ref == "A1:I4"
            for row in sheet.iter_rows():
                for cell in row:
                    assert cell.alignment.horizontal is None
            assert sheet["A1"].alignment.wrap_text
            assert sheet["A2"].alignment.wrap_text
            assert sheet["A2"].value == "Zeile 1\nZeile 2"
            assert sheet["A3"].value == "=1+1"
            assert sheet["A3"].data_type == "s"
            assert sheet["B2"].value == 12.5
            assert sheet["B2"].number_format == "General"
            assert not sheet["B2"].alignment.wrap_text
            assert sheet["C2"].value == 1
            assert sheet["D2"].number_format == "dd.mm.yyyy"
            assert sheet["E2"].number_format == "dd.mm.yyyy hh:mm:ss"
            assert sheet["F2"].number_format != "General"
            assert sheet["G2"].number_format != "General"
            for address in ("D2", "E2", "F2", "G2"):
                assert sheet[address].data_type == "d"
            # Nullable pandas booleans may be serialized as 1/0 by openpyxl.
            # Their existing values must be preserved by the alignment change.
            assert sheet["H2"].value == 1
            assert sheet["H3"].value == 0
            assert all(cell.value is None for cell in sheet[4])
    finally:
        workbook.close()


def test_centered_highlight_styles_do_not_leak_to_other_rows_or_sheets(runner):
    frame = _mixed_frame()
    frame.insert(0, "ID", [1, 2, 3])
    # Only the first ID has a duplicate; the other two rows must stay unfilled.
    frame = pd.concat([frame.iloc[:1], frame], ignore_index=True)
    source = _mixed_ref(runner, frame=frame)
    runner.values["dedup_source"] = source
    result = runner._deduplicate({
        "type": "deduplicate", "inputs": {"source": "dedup_source"}, "output": "cleaned",
        "settings": {"deduplication": {"columns_mode": "selected", "columns": ["ID"],
            "keep": "first", "trim_strings": False, "case_sensitive": True,
            "empty_values_as_duplicates": True, "highlight_duplicates_in_cleaned": True,
            "removed_output": ""}},
    })
    path = _export(runner, [result.value, _mixed_ref(runner, "unmarked")], include_info=False)
    workbook = import_openpyxl().load_workbook(path)
    try:
        sheet = workbook["Daten 1"]
        assert [sheet.cell(row, 1).value for row in (2, 3, 4)] == [1, 2, 3]
        for row in sheet.iter_rows():
            for cell in row:
                assert cell.alignment.vertical == "center"
                if cell.row == 2:
                    assert cell.fill.fill_type == "solid"
                    assert cell.fill.fgColor.rgb == "FFFFE3E3"
                else:
                    assert cell.fill.fill_type is None
        assert sheet["E2"].number_format == sheet["E3"].number_format == "dd.mm.yyyy"
        assert sheet["G2"].data_type == "d"
        assert sheet["G2"].number_format == sheet["G3"].number_format != "General"
        for row in workbook["Daten 2"].iter_rows():
            for cell in row:
                assert cell.alignment.vertical == "center"
                assert cell.fill.fill_type is None
    finally:
        workbook.close()


def test_header_only_export_is_centered(runner):
    ref = runner._store().from_frame(pd.DataFrame(columns=["Spalte A", "Spalte B"]), "empty")
    path = _export(runner, [ref], include_info=False)
    workbook = import_openpyxl().load_workbook(path)
    try:
        sheet = workbook.active
        assert sheet.max_row == 1
        assert sheet.auto_filter.ref == "A1:B1"
        for cell in sheet[1]:
            assert cell.alignment.vertical == "center"
            assert cell.alignment.wrap_text
    finally:
        workbook.close()


def test_streamed_rows_reuse_styles_across_chunks(runner):
    frame = pd.concat([_mixed_frame()] * 401, ignore_index=True)
    runner.chunk_size = 500
    path = _export(runner, [_mixed_ref(runner, frame=frame)], include_info=False)
    workbook = import_openpyxl().load_workbook(path, read_only=True)
    try:
        sheet = workbook.active
        seen = 0
        for row in sheet.iter_rows():
            seen += 1
            for cell in row:
                assert cell.alignment.vertical == "center"
        assert seen == len(frame) + 1
    finally:
        workbook.close()
    # The style table must not grow in proportion to the number of exported cells.
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("xl/styles.xml"))
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    styles = root.find("x:cellXfs", ns)
    assert styles is not None
    assert len(styles) <= 12


def test_native_system_boolean_cells_keep_boolean_type_and_center_alignment(runner):
    ref = runner._store().from_frame(pd.DataFrame({DATEI_VORHANDEN: [True, False]}), "flags")
    path = _export(runner, [ref], include_info=False)
    workbook = import_openpyxl().load_workbook(path)
    try:
        sheet = workbook.active
        for row, value in ((2, True), (3, False)):
            cell = sheet.cell(row, 1)
            assert cell.value is value
            assert cell.data_type == "b"
            assert cell.alignment.vertical == "center"
            assert cell.alignment.horizontal is None
    finally:
        workbook.close()
