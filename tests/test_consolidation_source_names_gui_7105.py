"""Windows/Qt regressions for named consolidation and insert-after action."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture
def qt_app():
    pytest.importorskip("PySide6", reason="PySide6 required for native GUI tests")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-test"])
    yield app
    app.processEvents()


def test_conflict_and_separator_sections_follow_prefix_checkbox(qt_app):
    from app.ui.dialogs import SettingsPage
    from app.task_catalog import STEP_TEMPLATES
    page = SettingsPage("multi_source_consolidate", dict(STEP_TEMPLATES["multi_source_consolidate"]))
    try:
        sections = dict(page.sections)
        check = page.widgets["prefix_source_columns"]
        mode = page.widgets["value_conflict"]
        separator = page.widgets["separator_mode"]
        values_section = sections["Umgang mit Werten in gleichnamigen Spalten"]
        separator_section = sections["Trennzeichen für zusammengeführte Werte"]
        assert check.isChecked()
        assert not values_section.isEnabled()
        assert not separator_section.isEnabled()
        check.setChecked(False)
        assert values_section.isEnabled()
        assert not separator_section.isEnabled()
        mode.setCurrentIndex(mode.findData("join_unique"))
        assert separator_section.isEnabled()
        check.setChecked(True)
        assert not values_section.isEnabled()
        assert not separator_section.isEnabled()
        check.setChecked(False)
        assert values_section.isEnabled()
        assert separator_section.isEnabled()
        assert separator.currentData() == "linebreak"
    finally:
        page.close()


def test_four_key_transform_checkboxes_are_on_one_row(qt_app):
    from PySide6.QtWidgets import QGridLayout
    from app.ui.dialogs import ConsolidationKeyTransformEditor
    editor = ConsolidationKeyTransformEditor({"key_transformations": ["trim"]})
    try:
        grid = editor.layout().itemAt(0).layout()
        assert isinstance(grid, QGridLayout)
        assert grid.count() == 4
        assert [grid.getItemPosition(i)[0] for i in range(4)] == [0, 0, 0, 0]
    finally:
        editor.close()


def test_case_caption_and_all_radios_share_one_horizontal_layout(qt_app):
    from PySide6.QtWidgets import QHBoxLayout
    from app.ui.dialogs import ConsolidationKeyTransformEditor
    editor = ConsolidationKeyTransformEditor({"key_transformations": ["trim"]})
    try:
        row = editor.layout().itemAt(1).layout()
        assert isinstance(row, QHBoxLayout)
        assert row.itemAt(0).widget().text() == "Groß-/Kleinschreibung:"
        assert row.itemAt(1).widget() is editor._case_choice
        assert editor._case_choice.count() == 3
    finally:
        editor.close()


def test_plus_button_emits_card_id_between_copy_and_delete(qt_app):
    from PySide6.QtWidgets import QToolButton
    from app.ui.step_chain import StepCard
    card = StepCard(
        step_id="middle", position=3, category="Verknüpfungen", name="Konsolidierung",
        input_values=["X"], output_values=["Y"], output_rows=[5], editable=True,
        can_move_up=True, can_move_down=True,
    )
    emitted = []
    card.insert_after_requested.connect(emitted.append)
    try:
        button = card.findChild(QToolButton, "stepInsertAfterButton")
        assert button is not None and button.isEnabled()
        action_widgets = [card._actions_layout.itemAt(i).widget() for i in range(card._actions_layout.count())]
        assert action_widgets[-2] is button
        copied, deleted = [], []
        card.duplicate_requested.connect(copied.append)
        card.delete_requested.connect(deleted.append)
        action_widgets[-3].click()
        button.click()
        action_widgets[-1].click()
        assert copied == ["middle"]
        assert emitted == ["middle"]
        assert deleted == ["middle"]
    finally:
        card.close()


def test_insert_after_uses_existing_index_and_editor(qt_app):
    from app.ui.main_window import MainWindow
    opened = []
    selected = []
    fake = SimpleNamespace(
        _step_editor_active=False,
        current_scenario={"steps": [{"id": "a"}, {"id": "b"}, {"id": "c"}]},
        _can_edit_current_scenario=lambda: True,
        _select_step_id=selected.append,
        _open_step_editor=lambda *args, **kwargs: opened.append((args, kwargs)),
    )
    MainWindow.add_step_after_id(fake, "b")
    assert selected == ["b"]
    assert opened == [((None, 2), {"is_new": True})]
    opened.clear()
    MainWindow.add_step_after_id(fake, "missing")
    assert opened == []
