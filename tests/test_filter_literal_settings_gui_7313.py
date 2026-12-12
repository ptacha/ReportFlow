"""Filter editor preserves exact literals through settings and execution."""
from __future__ import annotations

import copy
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import SettingsPage


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["filter-literal-settings-test"])


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Filter literal settings"), run_id="filter_literals")
    try:
        yield instance
    finally:
        instance.close()


def filter_page(settings=None):
    widget = SettingsPage("filter_rows", copy.deepcopy(settings if settings is not None else STEP_TEMPLATES["filter_rows"]))
    widget.set_available_columns(["Value", "Position"])
    return widget


def test_between_threshold_literals_keep_every_digit_through_json_and_reopen(application):
    lower, upper = "9007199254740993.0", "9007199254740993.0000001"
    created = filter_page()
    reopened = None
    try:
        created.widgets["conditions"].set_rows([["Value", "between", lower, upper]])
        saved = json.loads(json.dumps(created.value()))
        assert saved["conditions"] == [{"column": "Value", "operator": "between", "value": lower, "value2": upper}]
        reopened = filter_page(saved)
        assert reopened.widgets["conditions"].rows() == [["Value", "between", lower, upper]]
        assert reopened.value()["conditions"] == saved["conditions"]
    finally:
        created.close()
        if reopened is not None:
            reopened.close()


def test_text_literals_keep_leading_zeros_decimal_zeros_and_boolean_words(application):
    literals = ["00123", "1.00", "ja", "1E+3", "true"]
    created = filter_page()
    reopened = None
    try:
        created.widgets["conditions"].set_rows([["Value", "equals", literal, ""] for literal in literals])
        saved = json.loads(json.dumps(created.value()))
        assert [condition["value"] for condition in saved["conditions"]] == literals
        assert all(isinstance(condition["value"], str) for condition in saved["conditions"])
        reopened = filter_page(saved)
        assert [row[2] for row in reopened.widgets["conditions"].rows()] == literals
        assert reopened.value()["conditions"] == saved["conditions"]
    finally:
        created.close()
        if reopened is not None:
            reopened.close()


def test_gui_threshold_settings_select_exact_large_integer_rows(runner, application):
    source = runner._store().from_frame(pd.DataFrame({
        "Value": pd.Series([9007199254740992, 9007199254740993, 9007199254740994, None], dtype="Int64"),
        "Position": range(4),
    }), "source")
    runner.values["source"] = source
    before = source.head(10)
    editor = filter_page()
    try:
        editor.widgets["conditions"].set_rows([["Value", "greater_equal", "9007199254740993.0", ""]])
        settings = json.loads(json.dumps(editor.value()))

        result = runner._filter_rows({"type": "filter_rows", "inputs": {"source": "source"},
                                      "output": "filtered", "settings": settings})

        assert result.head(10)["Position"].tolist() == [1, 2]
        assert result.head(10)["Value"].tolist() == [9007199254740993, 9007199254740994]
        pd.testing.assert_frame_equal(source.head(10), before)
    finally:
        editor.close()


def test_gui_equals_settings_match_only_the_literal_code_with_leading_zeros(runner, application):
    source = runner._store().from_frame(pd.DataFrame({
        "Value": pd.Series(["00123", "123", "000123", None], dtype="string"), "Position": range(4),
    }), "source")
    runner.values["source"] = source
    editor = filter_page()
    try:
        editor.widgets["conditions"].set_rows([["Value", "equals", "00123", ""]])
        settings = json.loads(json.dumps(editor.value()))

        result = runner._filter_rows({"type": "filter_rows", "inputs": {"source": "source"},
                                      "output": "filtered", "settings": settings})

        assert result.head(10)["Value"].tolist() == ["00123"]
        assert result.head(10)["Position"].tolist() == [0]
    finally:
        editor.close()
