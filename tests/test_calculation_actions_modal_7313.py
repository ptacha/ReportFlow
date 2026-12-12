"""Calculation actions retain their cells inside a nested modal event loop."""
from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(['calculation-modal-actions'])


def _assert_action_cells(editor):
    from PySide6.QtWidgets import QWidget

    table = editor.table
    cells = [table.cellWidget(row, 2) for row in range(1, table.rowCount()-1)]
    assert all(cell is not None and cell.isVisible() for cell in cells)
    visible = [cell for cell in table.viewport().findChildren(QWidget, 'TableActionCell')
               if cell.isVisible()]
    assert set(visible) == set(cells), 'A replaced action widget is covering another cell'
    name = editor.name_edit
    point = name.mapTo(table.viewport(), name.rect().center())
    assert table.viewport().childAt(point) is name
    for row, cell in enumerate(cells, start=1):
        area = table.visualRect(table.model().index(row, 2))
        assert area.contains(cell.geometry())
        assert not cell.geometry().intersects(table.visualRect(table.model().index(0, 0)))


def _modal_edit(app, host, values, inspect):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QDialog
    from app.qt_callback_guard import capture_qt_callback_exceptions
    from app.ui.dialogs import CalculationRowsEditor

    loop = QEventLoop()
    errors, results = [], []

    def examine():
        dialog = app.activeModalWidget()
        try:
            assert isinstance(dialog, QDialog)
            assert dialog.windowTitle() == 'Berechnung bearbeiten'
            editor = dialog.findChild(CalculationRowsEditor)
            assert editor is not None
            inspect(dialog, editor)
        except BaseException as error:
            errors.append(error)
        finally:
            if isinstance(dialog, QDialog) and dialog.isVisible():
                dialog.reject()

    def open_dialog():
        QTimer.singleShot(30, examine)
        try:
            results.append(host._edit_values_dialog('Berechnung bearbeiten', values, -1))
        except BaseException as error:
            errors.append(error)
        finally:
            loop.quit()

    def timeout():
        errors.append(AssertionError('Calculation modal did not finish'))
        for widget in app.topLevelWidgets():
            if isinstance(widget, QDialog) and widget.isVisible():
                widget.reject()
        loop.quit()

    watchdog = QTimer()
    watchdog.setSingleShot(True)
    watchdog.timeout.connect(timeout)
    watchdog.start(5000)
    with capture_qt_callback_exceptions() as callbacks:
        QTimer.singleShot(0, open_dialog)
        loop.exec()
    watchdog.stop()
    assert not callbacks
    if errors:
        raise errors[0]
    assert len(results) == 1
    return results[0]


@pytest.mark.parametrize('count', [1, 2, 6])
def test_open_and_reopen_saved_calculation_has_no_stray_actions(app, count):
    from app.ui.dialogs import CalculatedColumnsEditor

    host = CalculatedColumnsEditor()
    host.set_columns(['FrontPages'])
    rows = [{'kind': 'column', 'column': 'FrontPages',
             'operation': 'add' if index < count-1 else ''} for index in range(count)]
    values = ['Result', '', json.dumps(rows)]
    try:
        for _ in range(2):
            def inspect(_dialog, editor):
                _assert_action_cells(editor)
                assert editor.name_edit.text() == 'Result'
                assert editor.rows_data() == rows
            assert _modal_edit(app, host, values, inspect) is None
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_real_edit_move_delete_and_add_keep_actions_in_their_cells(app):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QToolButton
    from app.ui.dialogs import CalculatedColumnsEditor
    from app.ui.task_visuals import TABLE_ACTION_ICON_PROPERTY

    host = CalculatedColumnsEditor()
    host.set_columns(['FrontPages', 'BackPages'])
    rows = [{'kind': 'column', 'column': 'FrontPages', 'operation': 'add'},
            {'kind': 'column', 'column': 'BackPages', 'operation': ''}]

    def inspect(dialog, editor):
        def check():
            app.processEvents()
            _assert_action_cells(editor)

        def action(index, name):
            cell = editor.table.cellWidget(index+1, 2)
            return next(button for button in cell.findChildren(QToolButton)
                        if button.property(TABLE_ACTION_ICON_PROPERTY) == name)

        def answer_value(value):
            errors = []
            def respond():
                child = app.activeModalWidget()
                try:
                    assert isinstance(child, QDialog) and child is not dialog
                    combo = child.findChild(QComboBox, 'CalculationValueCombo')
                    index = combo.findData('column:' + value)
                    combo.setCurrentIndex(max(0, index))
                    if index < 0:
                        combo.setEditText(value)
                    save = child.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
                    assert save.isEnabled()
                    save.click()
                except BaseException as error:
                    errors.append(error)
                    if isinstance(child, QDialog):
                        child.reject()
            QTimer.singleShot(10, respond)
            return errors

        check()
        errors = answer_value('5')
        action(0, 'edit').click()
        assert not errors
        check()
        assert editor.rows_data()[0] == {'kind': 'constant', 'value': '5', 'operation': 'add'}
        action(0, 'down').click()
        check()
        assert editor.rows_data()[1]['value'] == '5'
        action(1, 'up').click()
        check()
        assert editor.rows_data()[0]['value'] == '5'
        action(1, 'delete').click()
        check()
        assert len(editor.rows_data()) == 1
        errors = answer_value('BackPages')
        add = editor.table.cellWidget(editor.table.rowCount()-1, 0).findChild(QToolButton, 'TableAddButton')
        assert add.isEnabled()
        add.click()
        assert not errors
        check()
        assert editor.is_valid()
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

    try:
        updated = _modal_edit(app, host, ['Result', '', json.dumps(rows)], inspect)
        assert updated[0] == 'Result'
        assert json.loads(updated[2]) == [
            {'kind': 'constant', 'value': '5', 'operation': 'add'},
            {'kind': 'column', 'column': 'BackPages', 'operation': ''},
        ]
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()
