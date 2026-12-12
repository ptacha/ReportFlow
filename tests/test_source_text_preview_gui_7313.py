"""Preview boundaries preserve source text and already declared native types."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import numpy as np
import pytest

from app.disk_table import RunTableStore
from app.excel_compat import import_openpyxl
from app.preview_data import prepare_preview_frame, preview_safe_value
from app.ui.main_window import MainWindow


BOOLEAN_NAMES = [
    "Versteckt", "Datei vorhanden", "PDF verschlüsselt", "Textschicht vorhanden",
    "OCR-Schicht erkannt", "Eingebettete Dateien vorhanden", "Barcode vorhanden",
]
BUSINESS_HEADERS = [name for base in BOOLEAN_NAMES for name in (base, "_Service." + base)]
SOURCE_VALUES = ["00123", "NA", "False", "fachlicher Wert"]


def _source_frame():
    frame = pd.DataFrame({column: pd.Series(SOURCE_VALUES, dtype="string")
                          for column in BUSINESS_HEADERS})
    frame["_Service.Versteckt 2"] = pd.Series([True, False, True, False], dtype="boolean")
    frame["Converted integer"] = pd.Series([1, pd.NA, 3, 4], dtype="Int64")
    return frame


def _assert_preview_values(frame):
    for column in BUSINESS_HEADERS:
        assert frame[column].tolist() == SOURCE_VALUES
        assert all(isinstance(value, str) for value in frame[column])
    assert frame["_Service.Versteckt 2"].tolist() == [True, False, True, False]
    assert all(isinstance(value, bool) for value in frame["_Service.Versteckt 2"])
    assert frame["Converted integer"].tolist() == [1, None, 3, 4]


def test_preview_preserves_nullable_native_booleans_without_parsing_strings():
    frame = pd.DataFrame({
        "Generated boolean": pd.Series([True, pd.NA, False], dtype="boolean"),
        "Source string": pd.Series(["True", "False", "NA"], dtype="string"),
    })
    preview = prepare_preview_frame(frame)
    assert preview["Generated boolean"].tolist() == [True, None, False]
    assert isinstance(preview["Generated boolean"].iloc[0], bool)
    assert isinstance(preview["Generated boolean"].iloc[2], bool)
    assert preview["Source string"].tolist() == ["True", "False", "NA"]
    assert preview_safe_value(np.bool_(True)) is True
    assert preview_safe_value(np.bool_(False)) is False


def test_checkpoint_preview_preserves_business_text_with_system_boolean_names(tmp_path):
    database = tmp_path / "checkpoint.sqlite"
    store = RunTableStore(database)
    try:
        ref = store.from_frame(_source_frame(), "text_import")
        loaded = MainWindow._disk_checkpoint_preview(
            object(), {"pipeline_database": str(database)},
            {"checkpoint_table": ref.table_name}, 10,
        )
        assert loaded is not None
        frame, row_count, columns = loaded
        assert row_count == 4
        assert columns == _source_frame().columns.tolist()
        _assert_preview_values(frame)
    finally:
        store.close()


def test_preview_cache_preserves_business_text_and_declared_boolean_values():
    window = SimpleNamespace(_preview_results={})
    original = _source_frame()
    before = original.copy(deep=True)
    MainWindow._remember_preview_result(
        window, "scenario", "source", {"preview_frame": original, "_worker_context": "private"},
    )
    result = MainWindow._cached_preview_result(window, "scenario", "source")
    assert "_worker_context" not in result
    _assert_preview_values(result["preview_frame"])
    pd.testing.assert_frame_equal(original, before)


def test_export_file_fallback_preview_preserves_literal_text_and_native_cells(tmp_path):
    output = tmp_path / "result.xlsx"
    workbook = import_openpyxl().Workbook()
    sheet = workbook.active
    headers = [*BUSINESS_HEADERS, "ID", "_Service.Versteckt 2", "Converted integer"]
    sheet.append(headers)
    for index, value in enumerate(SOURCE_VALUES):
        sheet.append([*([value] * len(BUSINESS_HEADERS)), f"00{index + 1}",
                      index % 2 == 0, None if index == 1 else index + 1])
    workbook.save(output)
    workbook.close()
    shown = []
    window = SimpleNamespace(
        current_scenario={"id": "scenario", "steps": [
            {"id": "export", "name": "Export", "type": "excel_export"},
        ]},
        preview_panel=SimpleNamespace(show_result=shown.append, clear=lambda *args: None),
        repository=SimpleNamespace(latest_run=lambda scenario_id: {
            "steps": [{"step_id": "export", "result_file": str(output)}],
        }),
        _current_scenario_is_running=lambda: False,
        _cached_preview_result=lambda *args: None,
        _disk_checkpoint_preview=lambda *args: None,
        _preview_metadata=lambda *args: {},
        _load_input_previews=lambda *args: [],
    )
    MainWindow._step_selected(window, "export")
    assert len(shown) == 1
    assert "message" not in shown[0]
    frame = shown[0]["preview_frame"]
    for column in BUSINESS_HEADERS:
        assert frame[column].tolist() == SOURCE_VALUES
    assert frame["ID"].tolist() == ["001", "002", "003", "004"]
    assert frame["_Service.Versteckt 2"].tolist() == [True, False, True, False]
    assert all(isinstance(value, bool) for value in frame["_Service.Versteckt 2"])
    assert frame["Converted integer"].tolist() == [1, "", 3, 4]
    assert all(isinstance(frame["Converted integer"].iloc[index], int) for index in (0, 2, 3))


@pytest.mark.parametrize("source_type", ["csv_merge", "xml_read"])
def test_source_structure_preparation_requests_complete_upstream_references(source_type):
    requests = []
    editor = SimpleNamespace(_current_type=lambda: source_type)
    scenario = {"steps": [{"id": "files"}, {"id": "unfinished"}]}
    window = SimpleNamespace(
        _step_editor=editor, current_scenario=scenario, sender=lambda: None,
        _step_editor_row=1, _cancel_editor_source_preview=lambda: None,
        _source_preview_controller=SimpleNamespace(request=lambda *args, **kwargs: requests.append((args, kwargs))),
    )
    MainWindow._request_editor_source_preview(window, "files")
    assert len(requests) == 1
    args, kwargs = requests[0]
    assert args[1] == "files"
    assert args[2] == {"steps": [{"id": "files"}]}
    assert kwargs == {"full_file_references": True}
    assert scenario == {"steps": [{"id": "files"}, {"id": "unfinished"}]}
