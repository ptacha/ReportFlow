"""Real UI-saved literal parameters retain their effect through runtime and CSV."""
from __future__ import annotations

import copy
import csv
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest
from PySide6.QtWidgets import QApplication

from app.paths import AppPaths
from app.qt_callback_guard import capture_qt_callback_exceptions
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import SettingsPage
from app.ui.whitespace_line_edit import WhitespaceHighlightedLineEdit


_APP = None


@pytest.fixture
def app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    with capture_qt_callback_exceptions() as errors:
        yield _APP
    assert not errors


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Literal UI runtime"), run_id="literal_ui_runtime")
    instance.chunk_size = 2
    try:
        yield instance
    finally:
        instance.close()


def save_field(kind, key, literal, settings, configure=None):
    page = SettingsPage(kind, {**copy.deepcopy(STEP_TEMPLATES[kind]), **settings})
    try:
        if configure is not None:
            configure(page)
        field = page.widgets[key]
        assert isinstance(field, WhitespaceHighlightedLineEdit)
        field.setText(literal)
        field.editingFinished.emit()
        saved = json.loads(json.dumps(page.value(), ensure_ascii=False))
        assert saved[key] == literal
    finally:
        page.close()
    reopened = SettingsPage(kind, saved)
    try:
        if configure is not None:
            configure(reopened)
        assert reopened.widgets[key].text() == literal
        assert reopened.value()[key] == literal
    finally:
        reopened.close()
    return saved


def export_rows(runner, ref, name):
    runner.values["result"] = ref
    columns = list(ref.columns)
    exported = runner._csv_row_export({"id": "csv", "inputs": {"source": "result"}, "output": name,
        "settings": {**copy.deepcopy(STEP_TEMPLATES["csv_row_export"]), "filename_column": "ID",
                     "selected_columns": columns, "selected_columns_order": columns}})
    rows = {}
    for path in exported.result_file.glob("*.csv"):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            content = list(csv.reader(handle, delimiter=";"))
        assert content[0] == columns
        rows[content[1][0]] = dict(zip(content[0], content[1]))
    return rows


@pytest.mark.parametrize("literal", [" / ", " "])
def test_ui_csv_missing_value_is_written_literally_for_absent_columns(app, runner, tmp_path, literal):
    source = tmp_path / "csv_inputs"
    source.mkdir()
    (source / "a.csv").write_text("ID;Value\na;present\n", encoding="utf-8-sig")
    (source / "b.csv").write_text("ID\nb\n", encoding="utf-8-sig")
    settings = save_field("csv_merge", "missing_value_custom", literal, {
        "source_directory": str(source), "csv_format_mode": "manual", "encoding": "utf-8-sig",
        "delimiter": ";", "header_mode": "each_file", "column_structure_mode": "flexible",
        "missing_column_action": "fill", "missing_value_mode": "custom",
    })
    result = runner._csv_merge({"id": "merge", "type": "csv_merge", "output": "merged", "settings": settings})
    actual = result.head(10)
    assert actual["ID"].tolist() == ["a", "b"]
    assert actual["Value"].tolist() == ["present", literal]
    assert result.logical_types["Value"] == "text"
    assert export_rows(runner, result, "csv_merge_export")["b"]["Value"] == literal


@pytest.mark.parametrize("literal", [" / ", " "])
def test_ui_consolidation_separator_is_used_between_unchanged_source_values(app, runner, literal):
    left = pd.DataFrame({"ID": pd.Series(["a"], dtype="string"), "Value": pd.Series([" A "], dtype="string")})
    right = pd.DataFrame({"ID": pd.Series(["a"], dtype="string"), "Value": pd.Series(["B "], dtype="string")})
    for label, frame in (("left", left), ("right", right)):
        runner.values[label] = runner._persist_tabular_value(frame, label)
    sources = [{"input_name": "source_1", "reference": "left", "columns": list(left.columns)},
               {"input_name": "source_2", "reference": "right", "columns": list(right.columns)}]
    settings = save_field("multi_source_consolidate", "custom_separator", literal, {
        "keys": [{"source_1": "ID", "source_2": "ID"}], "key_transformations": [],
        "prefix_source_columns": False, "merge_key_columns": True, "key_scope": "all",
        "value_conflict": "join_unique", "separator_mode": "custom",
    }, configure=lambda page: page.set_available_columns(list(left.columns), multi_source_sources=sources))
    assert settings["keys"] == [{"source_1": "ID", "source_2": "ID"}]
    result = runner._multi_source_consolidate({"id": "cons", "type": "multi_source_consolidate", "output": "consolidated",
        "inputs": {"source_1": "left", "source_2": "right"}, "settings": settings}).value
    expected = " A " + literal + "B "
    assert result.head(2)["Value"].tolist() == [expected]
    assert result.logical_types["Value"] == "text"
    assert export_rows(runner, result, "consolidation_export")["a"]["Value"] == expected
    pd.testing.assert_frame_equal(runner.values["left"].head(2), left)
    pd.testing.assert_frame_equal(runner.values["right"].head(2), right)


@pytest.mark.parametrize("literal", [" (right) ", " "])
def test_ui_join_suffix_survives_as_an_exact_result_and_csv_header(app, runner, literal):
    left = pd.DataFrame({"ID": pd.Series(["a"], dtype="string"), "Value": pd.Series([" A "], dtype="string")})
    right = pd.DataFrame({"ID": pd.Series(["a"], dtype="string"), "Value": pd.Series(["B "], dtype="string")})
    for label, frame in (("left", left), ("right", right)):
        runner.values[label] = runner._persist_tabular_value(frame, label)
    settings = save_field("data_join", "right_suffix", literal, {
        "keys": [{"left_column": "ID", "right_column": "ID"}],
        "name_conflict_action": "suffix", "right_columns_mode": "selected", "right_columns": ["Value"],
    }, configure=lambda page: page.set_available_columns(list(left.columns), list(right.columns)))
    assert settings["keys"] == [{"left_column": "ID", "right_column": "ID",
                                 "left_transformations": [], "right_transformations": []}]
    result = runner._data_join({"id": "join", "type": "data_join", "output": "joined",
        "inputs": {"left": "left", "right": "right"}, "settings": settings}).value
    right_name = "Value" + literal
    assert list(result.columns) == ["ID", "Value", right_name]
    assert result.head(2)[right_name].tolist() == ["B "]
    assert result.logical_types[right_name] == "text"
    row = export_rows(runner, result, "join_export")["a"]
    assert row == {"ID": "a", "Value": " A ", right_name: "B "}
    pd.testing.assert_frame_equal(runner.values["left"].head(2), left)
    pd.testing.assert_frame_equal(runner.values["right"].head(2), right)
