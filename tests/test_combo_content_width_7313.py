"""Long column choices remain readable without expanding their surrounding form."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout, QWidget

from app.ui.dialogs import DeferredPopupComboBox, JoinKeyTableEditor, MultiSourceKeyEditor
from app.ui.theme import INTERACTION_STYLE


LONG_NAME = "_Service.Auftrag.Positionen.ExterneKennung.DesDokuments"


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def selector(app, items, *, minimum=420, width=180):
    window = QWidget()
    window.setStyleSheet(INTERACTION_STYLE)
    window.resize(360, 220)
    layout = QVBoxLayout(window)
    combo = DeferredPopupComboBox(minimum, window)
    combo.setFixedWidth(width)
    for index, text in enumerate(items):
        combo.addItem(text, {"original": text, "index": index})
    layout.addWidget(combo)
    window.show()
    app.processEvents()
    return window, combo


def open_popup(app, combo):
    combo.showPopup()
    app.processEvents()
    assert combo.view().isVisible()
    return combo.view().window()


def assert_popup_on_screen(combo, popup):
    screen = QApplication.screenAt(combo.mapToGlobal(combo.rect().center())) or combo.screen()
    available = screen.availableGeometry()
    assert popup.frameGeometry().width() <= available.width()
    assert popup.frameGeometry().left() >= available.left()
    assert popup.frameGeometry().right() <= available.right()
    return available


def assert_content_fits(combo, popup):
    available = assert_popup_on_screen(combo, popup)
    view = combo.view()
    chrome = popup.width() - view.viewport().width()
    content = view.sizeHintForColumn(combo.modelColumn())
    frame = popup.frameGeometry().width() - popup.width()
    if content + chrome + frame <= available.width():
        assert view.viewport().width() >= content


def test_short_choices_keep_field_width_despite_legacy_minimum(app):
    window, combo = selector(app, ["ABC", "DEF"], minimum=420, width=240)
    original = combo.geometry()
    popup = open_popup(app, combo)
    assert popup.width() == combo.width()
    assert combo.geometry() == original
    assert_content_fits(combo, popup)


def test_long_choice_fits_full_styled_row_and_preserves_closed_field(app):
    window, combo = selector(app, ["Kurz", LONG_NAME])
    original = combo.geometry()
    popup = open_popup(app, combo)
    assert popup.width() > combo.width()
    assert combo.geometry() == original
    assert_content_fits(combo, popup)
    assert combo.itemText(1) == LONG_NAME
    assert combo.itemData(1) == {"original": LONG_NAME, "index": 1}


def test_extreme_name_is_screen_limited_and_still_uses_middle_ellipsis(app):
    name = LONG_NAME * 30
    window, combo = selector(app, [name])
    popup = open_popup(app, combo)
    available = assert_popup_on_screen(combo, popup)
    assert popup.width() > available.width() * 0.9
    assert combo.view().textElideMode() == Qt.TextElideMode.ElideMiddle
    assert combo.currentText() == name
    assert combo.currentData()["original"] == name


def test_reopening_after_item_changes_can_shrink_and_expand_again(app):
    window, combo = selector(app, [LONG_NAME])
    wide = open_popup(app, combo).width()
    assert wide > combo.width()
    combo.hidePopup()
    combo.clear()
    combo.addItems(["A", "B"])
    assert open_popup(app, combo).width() == combo.width()
    combo.hidePopup()
    combo.setItemText(1, LONG_NAME)
    popup = open_popup(app, combo)
    assert popup.width() == wide
    assert_content_fits(combo, popup)


def test_reopening_remeasures_changed_font(app):
    window, combo = selector(app, ["ABCDEFGHIJKLMNOPQRSTUVWXYZABCDEFGHIJ"], minimum=0)
    small = QFont(combo.font())
    small.setPointSize(9)
    combo.setFont(small)
    first = open_popup(app, combo).width()
    combo.hidePopup()
    large = QFont(small)
    large.setPointSize(15)
    combo.setFont(large)
    popup = open_popup(app, combo)
    assert popup.width() > first
    assert_content_fits(combo, popup)


def test_popup_near_right_screen_edge_moves_left(app):
    window, combo = selector(app, [LONG_NAME])
    available = combo.screen().availableGeometry()
    window.move(available.right() - window.width(), available.top() + 30)
    app.processEvents()
    anchor = combo.mapToGlobal(QPoint(0, 0)).x()
    popup = open_popup(app, combo)
    assert_popup_on_screen(combo, popup)
    assert popup.x() < anchor
    assert_content_fits(combo, popup)


def test_many_choices_reserve_visible_scrollbar_and_remain_selectable(app):
    items = [LONG_NAME + str(index) for index in range(45)]
    window, combo = selector(app, items)
    combo.setMaxVisibleItems(5)
    popup = open_popup(app, combo)
    assert_content_fits(combo, popup)
    view = combo.view()
    if view.verticalScrollBar().isVisible():
        assert popup.width() - view.viewport().width() >= view.verticalScrollBar().width()
    index = combo.model().index(1, combo.modelColumn())
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center())
    app.processEvents()
    assert combo.currentData() == {"original": items[1], "index": 1}
    open_popup(app, combo)
    QTest.keyClick(view, Qt.Key.Key_End)
    QTest.keyClick(view, Qt.Key.Key_Return)
    app.processEvents()
    assert combo.currentData() == {"original": items[-1], "index": 44}


@pytest.mark.parametrize("kind", ["join", "consolidation"])
def test_actual_key_cells_use_content_width_without_resizing_columns(app, kind):
    if kind == "join":
        editor = JoinKeyTableEditor()
        editor.set_combo_options(0, [LONG_NAME])
        editor.set_combo_options(1, [LONG_NAME])
        editor.set_rows([[LONG_NAME, LONG_NAME, "", ""]])
        combo = editor._combo_at(0, 0)
    else:
        editor = MultiSourceKeyEditor([{"source_1": LONG_NAME, "source_2": LONG_NAME}])
        editor.set_sources([
            {"input_name": "source_1", "reference": "a", "label": "Haupttabelle", "columns": [LONG_NAME]},
            {"input_name": "source_2", "reference": "b", "label": "Hilfstabelle", "columns": [LONG_NAME]},
        ])
        combo = editor._combo_at(0, 0)
    editor.setStyleSheet(INTERACTION_STYLE)
    editor.resize(620, 260)
    editor.show()
    app.processEvents()
    original_columns = [editor.table.columnWidth(i) for i in range(editor.table.columnCount())]
    original_field = combo.geometry()
    popup = open_popup(app, combo)
    assert popup.width() > combo.width()
    assert_content_fits(combo, popup)
    assert combo.geometry() == original_field
    assert original_columns == [editor.table.columnWidth(i) for i in range(editor.table.columnCount())]
    assert combo.currentData() == LONG_NAME


def test_consolidation_modal_popup_keeps_replaced_action_cells_hidden(app):
    # Reproduce creation in the main loop followed by dialog.exec(): Qt must
    # not postpone the disappearance of replaced action widgets until close.
    outer = QEventLoop()
    failures = []

    def open_dialog():
        dialog = QDialog()
        dialog.setStyleSheet(INTERACTION_STYLE)
        dialog.resize(620, 320)
        layout = QVBoxLayout(dialog)
        editor = MultiSourceKeyEditor([
            {"source_1": LONG_NAME, "source_2": LONG_NAME} for _ in range(3)
        ])
        editor.set_sources([
            {"input_name": "source_1", "reference": "a", "columns": [LONG_NAME]},
            {"input_name": "source_2", "reference": "b", "columns": [LONG_NAME]},
        ])
        layout.addWidget(editor)

        def inspect():
            try:
                combo = editor._combo_at(2, 0)
                open_popup(app, combo)
                table = editor.table
                registered = {table.cellWidget(row, editor._action_column)
                              for row in range(editor._data_row_count())}
                visible = {cell for cell in table.findChildren(QWidget, "TableActionCell")
                           if cell.isVisible()}
                assert visible == registered
                for cell in visible:
                    assert cell.mapTo(table.viewport(), QPoint(0, 0)).x() >= (
                        table.columnWidth(0) + table.columnWidth(1)
                    )
            except BaseException as error:
                failures.append(error)
            finally:
                editor._combo_at(2, 0).hidePopup()
                dialog.accept()

        QTimer.singleShot(10, inspect)
        dialog.exec()
        outer.quit()

    QTimer.singleShot(0, open_dialog)
    outer.exec()
    assert not failures, failures
