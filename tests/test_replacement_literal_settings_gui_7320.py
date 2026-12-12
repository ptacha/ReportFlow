"""Replacement literals survive real inline editing, persistence and execution."""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pandas as pd
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.ui.dialogs import SettingsPage


_APP = None


@pytest.fixture
def qt_app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


def _page(app, rules=None, sensitive=True):
    page = SettingsPage("replace_column_values", {"rules": rules or [{
        "column": "Dateiname", "match_mode": "substring", "old_value": "seed", "new_value": "replacement", "target_column": ""}],
        "case_sensitive": sensitive})
    page.set_available_columns(["Dateiname", "Andere Spalte"])
    page.resize(1200, 760)
    page.show()
    page.activateWindow()
    for _ in range(3):
        app.processEvents()
    return page


def _editor(page, row, column):
    host = page.widgets["rules"].table.cellWidget(row, column)
    assert host is not None
    control = host.findChild(QLineEdit, "InlineTableTextEditor")
    assert control is not None
    return control


def _type_then_leave(page, app, row, column, text, *, type_keys=False):
    control = _editor(page, row, column)
    # Reopening a settings page or closing a dropdown can leave the original
    # top-level widget inactive in an offscreen Qt worker. Activate that page
    # before measuring a real line-edit focus transition.
    page.activateWindow()
    QApplication.setActiveWindow(page)
    app.processEvents()
    control.setFocus(Qt.FocusReason.OtherFocusReason)
    app.processEvents()
    assert control.hasFocus(), "The regression must exercise an actual focus change"
    finished = QSignalSpy(control.editingFinished)
    if type_keys:
        QTest.keyClick(control, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(control, text)
    else:
        control.setText(text)
    _editor(page, row, 4 if column != 4 else 2).setFocus(Qt.FocusReason.OtherFocusReason)
    app.processEvents()
    assert not control.hasFocus() and finished.count() >= 1
    return control


def test_filename_suffix_rule_retains_leading_space_after_focus_loss(qt_app):
    page = _page(qt_app)
    try:
        search = _type_then_leave(page, qt_app, 0, 2, " .pdf", type_keys=True)
        assert search.text() == " .pdf"
        assert page.value()["rules"][0]["old_value"] == " .pdf"
    finally:
        page.close()


def _roundtrip_settings(page, app, tmp_path):
    settings = page.value()
    path = tmp_path / "replacement-task.json"
    path.write_text(json.dumps({"type": "replace_column_values", "settings": settings}, ensure_ascii=False), encoding="utf-8")
    loaded = json.loads(path.read_text(encoding="utf-8"))["settings"]
    reopened = _page(app, loaded["rules"], loaded["case_sensitive"])
    try:
        assert reopened.value()["rules"] == loaded["rules"]
        assert reopened.value()["case_sensitive"] is loaded["case_sensitive"]
        for row, rule in enumerate(loaded["rules"]):
            assert _editor(reopened, row, 2).text() == rule["old_value"]
            assert _editor(reopened, row, 3).text() == rule["new_value"]
        return reopened.value()
    finally:
        reopened.close()


def _execute(tmp_path, settings, values):
    root = tmp_path / "runtime"
    data = root / "data"
    (data / "scenarios").mkdir(parents=True)
    (data / "logs").mkdir()
    paths = AppPaths(root, data, data / "scenarios", data / "logs", True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths,
                            {"id": "literal_replacement", "name": "Literal replacement", "steps": [], "options": {}},
                            run_id="literal_replacement")
    try:
        runner.values["source"] = runner._persist_tabular_value(
            pd.DataFrame({"Dateiname": pd.Series(values, dtype="string")}), "source")
        result = runner._replace_column_values({"inputs": {"source": "source"}, "output": "replaced", "settings": settings})
        frame = result.head(len(values) + 1)
        return {column: [None if pd.isna(value) else str(value) for value in frame[column].tolist()] for column in frame.columns}, dict(result.logical_types)
    finally:
        runner.close()


_LITERAL_CASES = [
    pytest.param("substring", " .pdf", ".pdf", ["A .pdf", "A.pdf", "A .PDF", "B .pdf more.pdf", None],
                 ["A.pdf", "A.pdf", "A .PDF", "B.pdf more.pdf", None],
                 ["A.pdf", "A.pdf", "A.pdf", "B.pdf more.pdf", None], id="space-before-pdf"),
    pytest.param("substring", " ", "_", [" A B ", "A  B", "", None],
                 ["_A_B_", "A__B", "", None], ["_A_B_", "A__B", "", None], id="single-space-search"),
    pytest.param("substring", "  ", " ", ["A  B", "A B", "  ", "   ", None],
                 ["A B", "A B", " ", "  ", None], ["A B", "A B", " ", "  ", None], id="multiple-space-search"),
    pytest.param("substring", "X", " .pdf", ["X", "x", "AXX", None],
                 [" .pdf", "x", "A .pdf .pdf", None], [" .pdf", " .pdf", "A .pdf .pdf", None], id="leading-space-in-result"),
    pytest.param("substring", "X", "  ", ["X", "x", "AX", "", None],
                 ["  ", "x", "A  ", "", None], ["  ", "  ", "A  ", "", None], id="space-only-result"),
    pytest.param("whole", " X ", " Y ", [" X ", "X", " X", "X ", " x ", None, ""],
                 [" Y ", "X", " X", "X ", " x ", None, ""], [" Y ", "X", " X", "X ", " Y ", None, ""], id="whole-spaces-are-significant"),
    pytest.param("whole", " ", "", [" ", "  ", "", None, "X"],
                 [None, "  ", "", None, "X"], [None, "  ", "", None, "X"], id="whole-space-cleared-to-null"),
    pytest.param("whole", "", " ", [None, "", " ", "X", "x"],
                 [" ", " ", " ", "X", "x"], [" ", " ", " ", "X", "x"], id="null-and-empty-to-literal-space"),
]


@pytest.mark.parametrize("case_sensitive", [True, False], ids=["sensitive", "insensitive"])
@pytest.mark.parametrize("mode,old,new,values,expected_sensitive,expected_insensitive", _LITERAL_CASES)
def test_edited_literals_survive_json_reopen_and_actual_replacement(tmp_path, qt_app, case_sensitive,
                                                                   mode, old, new, values, expected_sensitive, expected_insensitive):
    page = _page(qt_app, [{"column": "Dateiname", "match_mode": mode, "old_value": "seed", "new_value": "replacement", "target_column": ""}], case_sensitive)
    try:
        old_edit = _type_then_leave(page, qt_app, 0, 2, old)
        new_edit = _type_then_leave(page, qt_app, 0, 3, new)
        assert old_edit.text() == old and new_edit.text() == new
        assert page.configuration_ready()
        # Also read while the operand still has focus, before editingFinished.
        old_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        qt_app.processEvents()
        assert page.value()["rules"][0]["old_value"] == old
        settings = _roundtrip_settings(page, qt_app, tmp_path)
    finally:
        page.close()
    assert settings["rules"][0]["old_value"] == old
    assert settings["rules"][0]["new_value"] == new
    assert settings["case_sensitive"] is case_sensitive
    result, types = _execute(tmp_path, settings, values)
    assert result["Dateiname"] == (expected_sensitive if case_sensitive else expected_insensitive)
    assert types["Dateiname"] == "text"


def test_only_operand_fields_highlight_spaces_and_target_name_still_normalizes(tmp_path, qt_app):
    # The user-visible specialization must stay limited to literal operands.
    from app.ui.whitespace_line_edit import WhitespaceHighlightedLineEdit

    page = _page(qt_app)
    try:
        assert isinstance(_editor(page, 0, 2), WhitespaceHighlightedLineEdit)
        assert isinstance(_editor(page, 0, 3), WhitespaceHighlightedLineEdit)
        assert type(_editor(page, 0, 4)) is QLineEdit
        _type_then_leave(page, qt_app, 0, 2, " .pdf")
        _type_then_leave(page, qt_app, 0, 3, ".pdf")
        target = _type_then_leave(page, qt_app, 0, 4, "  Bereinigt  ")
        assert target.text() == "Bereinigt"
        settings = _roundtrip_settings(page, qt_app, tmp_path)
        assert settings["rules"][0]["target_column"] == "Bereinigt"
    finally:
        page.close()
    result, _types = _execute(tmp_path, settings, ["A .pdf", "A.pdf", None])
    assert result["Dateiname"] == ["A .pdf", "A.pdf", None]
    assert result["Bereinigt"] == ["A.pdf", "A.pdf", None]


def test_reordering_adding_and_refreshing_columns_keep_literal_values(qt_app):
    rules = [
        {"column": "Dateiname", "match_mode": "substring", "old_value": " .pdf", "new_value": ".pdf", "target_column": ""},
        {"column": "Dateiname", "match_mode": "whole", "old_value": "  X  ", "new_value": " Y ", "target_column": ""},
    ]
    page = _page(qt_app, rules)
    try:
        editor = page.widgets["rules"]
        editor._move_row(1, -1)
        assert page.value()["rules"] == list(reversed(rules))
        editor._add_inline_row()
        combo = editor._combo_at(2, 0)
        assert combo is not None
        combo.hidePopup()
        combo.setCurrentIndex(combo.findData("Dateiname"))
        mode = editor._combo_at(2, 1)
        mode.setCurrentIndex(mode.findData("substring"))
        _type_then_leave(page, qt_app, 2, 2, " ")
        _type_then_leave(page, qt_app, 2, 3, "   ")
        expected = [*reversed(rules), {"column": "Dateiname", "match_mode": "substring", "old_value": " ", "new_value": "   ", "target_column": ""}]
        assert page.value()["rules"] == expected
        page.set_available_columns(["Andere Spalte", "Dateiname", "Zusatz"])
        qt_app.processEvents()
        assert page.value()["rules"] == expected
        for row, rule in enumerate(expected):
            assert _editor(page, row, 2).text() == rule["old_value"]
            assert _editor(page, row, 3).text() == rule["new_value"]
    finally:
        page.close()


def test_nonbreaking_space_and_tab_literals_remain_exact_in_settings(tmp_path, qt_app):
    page = _page(qt_app)
    try:
        old, new = "\t A\u00a0", "\u00a0 \t"
        _type_then_leave(page, qt_app, 0, 2, old)
        _type_then_leave(page, qt_app, 0, 3, new)
        settings = _roundtrip_settings(page, qt_app, tmp_path)
        assert settings["rules"][0]["old_value"] == old
        assert settings["rules"][0]["new_value"] == new
        _type_then_leave(page, qt_app, 0, 2, "")
        empty_search_settings = page.value()
        assert empty_search_settings["rules"][0]["old_value"] == ""
    finally:
        page.close()
    with pytest.raises(ValueError, match="Textstelle"):
        _execute(tmp_path, empty_search_settings, ["", None, "A"])
