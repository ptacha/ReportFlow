"""The optional JOIN key trim checkbox persists independently of per-key rules."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest
from PySide6.QtWidgets import QApplication, QCheckBox

from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import SettingsPage, _full_width_add_button


_APP = None
LABEL = "Entfernung von Rand-Leerzeichen in Schlüsseln"
LEFT, RIGHT = "Barcode Haupt", "Barcode Hilf"


@pytest.fixture
def qt_app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


def _page(app, settings=None):
    widget = SettingsPage("data_join", copy.deepcopy(STEP_TEMPLATES["data_join"] if settings is None else settings))
    widget.set_available_columns([LEFT, "Zweiter Hauptschlüssel"], [RIGHT, "Zweiter Hilfsschlüssel"])
    widget.resize(1180, 1350)
    widget.show()
    for _ in range(3):
        app.processEvents()
    return widget


def _add_key(app, editor, left=LEFT, right=RIGHT):
    add = _full_width_add_button(editor.table)
    assert add is not None and add.isEnabled()
    add.click()
    app.processEvents()
    row = editor._data_row_count() - 1
    for column, key in ((0, left), (1, right)):
        combo = editor._combo_at(row, column)
        combo.hidePopup()
        index = combo.findData(key)
        assert index >= 0
        combo.setCurrentIndex(index)
    app.processEvents()
    return row


def test_checkbox_has_the_existing_label_and_lives_after_the_key_table(qt_app):
    page = _page(qt_app)
    try:
        checkbox = page.widgets["trim_strings"]
        keys = page.widgets["keys"]
        assert isinstance(checkbox, QCheckBox) and checkbox.text() == LABEL
        section = next(widget for title, widget in page.sections if title == "Schlüssel")
        assert section.isAncestorOf(checkbox) and section.isAncestorOf(keys)
        assert checkbox.parentWidget() is keys.parentWidget()
        form = checkbox.parentWidget().layout()
        check_row = form.getItemPosition(form.indexOf(checkbox))[0]
        key_row = form.getItemPosition(form.indexOf(keys))[0]
        assert check_row == key_row + 1
        assert sum(control.text() == LABEL for control in page.findChildren(QCheckBox)) == 1
    finally:
        page.close()


@pytest.mark.parametrize("kind", ["new", "legacy"])
def test_new_and_legacy_join_defaults_leave_key_trimming_disabled(qt_app, kind):
    settings = copy.deepcopy(STEP_TEMPLATES["data_join"]) if kind == "new" else {"join_type": "left", "keys": []}
    if kind == "legacy":
        assert "trim_strings" not in settings
    page = _page(qt_app, settings)
    try:
        assert not page.widgets["trim_strings"].isChecked()
        assert page.value()["trim_strings"] is False
    finally:
        page.close()


@pytest.mark.parametrize("nested_trim", [False, True])
def test_checkbox_click_json_and_reopen_preserve_both_states_and_nested_deduplication(tmp_path, qt_app, nested_trim):
    nested = {"enabled": True, "trim_strings": nested_trim, "columns": [LEFT], "keep": "first"}
    page = _page(qt_app, {"join_type": "left", "keys": [], "deduplication": nested})
    try:
        checkbox = page.widgets["trim_strings"]
        for expected in (True, False):
            checkbox.click()
            qt_app.processEvents()
            settings = page.value()
            assert checkbox.isChecked() is expected
            assert settings["trim_strings"] is expected
            assert settings["deduplication"] == nested
            path = tmp_path / ("join-checked.json" if expected else "join-unchecked.json")
            path.write_text(json.dumps({"type": "data_join", "settings": settings}, ensure_ascii=False), encoding="utf-8")
            saved = json.loads(path.read_text(encoding="utf-8"))["settings"]
            reopened = _page(qt_app, saved)
            try:
                assert reopened.widgets["trim_strings"].isChecked() is expected
                assert reopened.value()["trim_strings"] is expected
                assert reopened.value()["deduplication"] == nested
            finally:
                reopened.close()
    finally:
        page.close()


def test_checkbox_and_source_refresh_keep_saved_and_default_per_key_transformations(qt_app):
    original_key = {"left_column": LEFT, "right_column": RIGHT,
                    "left_transformations": [], "right_transformations": ["uppercase"]}
    page = _page(qt_app, {"join_type": "left", "keys": [original_key]})
    try:
        editor = page.widgets["keys"]
        row = _add_key(qt_app, editor, "Zweiter Hauptschlüssel", "Zweiter Hilfsschlüssel")
        assert row == 1
        expected_rows = [[LEFT, RIGHT, "", "uppercase"],
                         ["Zweiter Hauptschlüssel", "Zweiter Hilfsschlüssel", "to_string", "to_string"]]
        assert editor.rows() == expected_rows
        saved_keys = page.value()["keys"]
        checkbox = page.widgets["trim_strings"]
        checkbox.click()
        qt_app.processEvents()
        page.set_available_columns([LEFT, "Zweiter Hauptschlüssel", "Weitere Hauptspalte"],
                                   [RIGHT, "Zweiter Hilfsschlüssel", "Weitere Hilfsspalte"])
        qt_app.processEvents()
        assert checkbox.isChecked()
        assert editor.rows() == expected_rows
        assert page.value()["keys"] == saved_keys
        reopened = _page(qt_app, page.value())
        try:
            assert reopened.widgets["trim_strings"].isChecked()
            assert reopened.widgets["keys"].rows() == expected_rows
            assert reopened.value()["keys"][0] == original_key
        finally:
            reopened.close()
    finally:
        page.close()


@pytest.mark.parametrize("trim_enabled", [False, True], ids=["unchecked", "checked"])
def test_gui_settings_to_actual_join_match_only_when_edge_trimming_is_checked(tmp_path, qt_app, trim_enabled):
    page = _page(qt_app, {"join_type": "inner", "keys": []})
    try:
        _add_key(qt_app, page.widgets["keys"])
        checkbox = page.widgets["trim_strings"]
        if trim_enabled:
            checkbox.click()
        qt_app.processEvents()
        settings = json.loads(json.dumps(page.value(), ensure_ascii=False))
        assert settings["trim_strings"] is trim_enabled
        assert settings["keys"][0]["left_transformations"] == ["to_string"]
        assert settings["keys"][0]["right_transformations"] == ["to_string"]
    finally:
        page.close()

    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository

    data = tmp_path / "data"
    (data / "scenarios").mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    repo = ScenarioRepository(paths)
    runner = ScenarioRunner(repo, paths, repo.create_scenario("JOIN trim from GUI"), run_id="join_gui_trim")
    try:
        left_frame = pd.DataFrame({LEFT: pd.Series([" 00123 ", "A B", None], dtype="string"),
                                   "LeftRow": ["L0", "L1", "L2"]})
        right_frame = pd.DataFrame({RIGHT: pd.Series(["00123", "AB", None], dtype="string"),
                                    "RightRow": ["R0", "R1", "R2"]})
        left = runner._store().from_frame(left_frame, "left")
        right = runner._store().from_frame(right_frame, "right")
        runner.values.update({"left": left, "right": right})
        before_left, before_right = left.head(10), right.head(10)
        outcome = runner._data_join({"type": "data_join", "inputs": {"left": "left", "right": "right"},
                                     "output": "joined", "settings": settings})
        result = outcome.value.head(10)
        assert outcome.value.row_count == (1 if trim_enabled else 0)
        assert list(zip(result["LeftRow"], result["RightRow"])) == ([("L0", "R0")] if trim_enabled else [])
        if trim_enabled:
            # Only comparison keys are normalized. Original output values,
            # internal spaces and missing-key behavior remain distinguishable.
            assert result[LEFT].tolist() == [" 00123 "]
            assert result[RIGHT].tolist() == ["00123"]
        pd.testing.assert_frame_equal(left.head(10), before_left)
        pd.testing.assert_frame_equal(right.head(10), before_right)
    finally:
        runner.close()
