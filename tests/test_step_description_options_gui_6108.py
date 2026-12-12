from __future__ import annotations

import copy
import os

import pytest


@pytest.fixture
def qt_app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6', reason='Actual Qt is required for description controls, input, colors and geometry')
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(['reportflow-description-options'])
    yield app
    for window in app.topLevelWidgets():
        window.close()
    app.processEvents()


def test_all_task_types_have_unchecked_checkbox_immediately_below_description(qt_app):
    from app.models import new_step
    from app.task_catalog import CREATABLE_TASK_TYPES, STEP_TEMPLATES
    from app.ui.dialogs import StepDialog
    for kind in CREATABLE_TASK_TYPES:
        step = new_step(kind, copy.deepcopy(STEP_TEMPLATES[kind]))
        step.pop('description_important')
        editor = StepDialog(step, [])
        editor.resize(1200, 1200)
        editor.show()
        for _ in range(3):
            qt_app.processEvents()
        field = editor.description_edit
        checkbox = editor.description_important_check
        assert field.accessibleName() == 'Schrittbeschreibung'
        assert field.placeholderText() == ''
        assert checkbox.text() == 'Wichtig'
        assert not checkbox.isChecked()
        assert checkbox.parentWidget() is field.parentWidget()
        assert checkbox.y() >= field.y() + field.height()
        assert checkbox.y() - field.y() - field.height() <= 12
        assert checkbox.x() == field.x()
        assert editor.description_count_label.text() == '0 / 450 Zeichen'
        checkbox.setChecked(True)
        field.setPlainText('Проверка\nWichtiger Hinweis')
        assert editor.value()['description_important'] is True
        assert field.toPlainText() == 'Проверка Wichtiger Hinweis'
        assert editor.value()['description'] == 'Проверка Wichtiger Hinweis'
        assert 'description_important' not in step
        assert 'description_important' not in editor.value()['settings']
        editor.close()
        editor.deleteLater()
        qt_app.processEvents()


@pytest.mark.parametrize('important,color', [(False, '#666666'), (True, '#B42318')])
def test_card_has_single_plain_description_gray_or_red_on_white(qt_app, important, color):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QToolButton
    from app.ui.step_chain import StepCard
    card = StepCard(step_id='one', position=1, category='Datenquellen', name='Quelle',
                    input_values=[], output_values=['result'], output_rows=[None],
                    editable=True, can_move_up=False, can_move_down=False,
                    description='Описание\nKein <b>HTML</b>', description_important=important)
    card.show()
    qt_app.processEvents()
    assert card.description_block.layout().count() == 1
    assert card.findChild(QLabel, 'stepDescriptionHeading') is None
    assert card.findChild(QToolButton, 'taskDescriptionButton') is None
    assert not hasattr(card, '_description_dialog')
    assert color in card.description_label.styleSheet()
    assert card.description_label.font().bold() is important
    assert '#FFFFFF' in card.description_block.styleSheet()
    assert '#FFFFFF' in card.description_label.styleSheet()
    assert card.description_label.textFormat() == Qt.TextFormat.PlainText
    if important:
        assert 'Wichtig' in card.description_label.accessibleName()
    assert card.description_block.geometry().top() == card.body.geometry().bottom() + 1
    assert card.output_anchor_y(0, card) < card.description_block.geometry().top()


@pytest.mark.parametrize('important', [False, True])
def test_empty_description_does_not_create_a_block_even_when_important(qt_app, important):
    from app.ui.step_chain import StepChainWidget
    chain = StepChainWidget()
    step = {'id': 'a', 'type': 'file_list', 'name': 'A', 'output': 'out', 'inputs': {},
            'settings': {}, 'description': ' \n', 'description_important': important}
    chain.set_steps([step], rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
    card = chain._cards['a']
    assert card.description_block is None
    assert card.output_anchor_y(0, card) == card._row_anchor_y(card._output_row_widgets, 0, card)


def test_typing_paste_selection_unicode_and_undo_redo_obey_limit(qt_app):
    from PySide6.QtCore import QMimeData, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from app.ui.description_edit import DescriptionEdit
    edit = DescriptionEdit()
    edit.show()
    edit.setPlainText('A' * 220 + 'Z' * 220)
    cursor = edit.textCursor()
    cursor.setPosition(220)
    edit.setTextCursor(cursor)
    mime = QMimeData()
    mime.setText('B' * 1000)
    edit.insertFromMimeData(mime)
    expected = 'A' * 220 + 'B' * 10 + 'Z' * 220
    assert edit.toPlainText() == expected
    edit.undo()
    assert edit.toPlainText() == 'A' * 220 + 'Z' * 220
    edit.redo()
    assert edit.toPlainText() == expected
    edit.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClicks(edit, 'OVERFLOW')
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert edit.toPlainText() == expected
    edit.selectAll()
    mime.setText('🙂' * 500)
    edit.insertFromMimeData(mime)
    assert edit.toPlainText() == '🙂' * 450
    assert edit.has_valid_length()
    edit.undo()
    assert edit.toPlainText() == expected
    edit.redo()
    assert edit.toPlainText() == '🙂' * 450
    QTest.keyClick(edit, Qt.Key.Key_Backspace)
    assert len(edit.toPlainText()) == 449
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert len(edit.toPlainText()) == 449


def test_enter_is_inert_and_multiline_paste_is_flattened(qt_app):
    from PySide6.QtCore import QMimeData, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from app.ui.description_edit import DescriptionEdit

    edit = DescriptionEdit()
    edit.show()
    edit.setPlainText('Erste Zeile')
    edit.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(edit, Qt.Key.Key_Return)
    QTest.keyClick(edit, Qt.Key.Key_Enter)
    QTest.keyClicks(edit, ' zweite')
    assert edit.toPlainText() == 'Erste Zeile zweite'

    mime = QMimeData()
    mime.setText(' A\nB\r\nC\rD')
    edit.insertFromMimeData(mime)
    assert edit.toPlainText() == 'Erste Zeile zweite A B C D'
    assert '\n' not in edit.toPlainText() and '\r' not in edit.toPlainText()

    edit.setPlainText('Alt\nNeu')
    assert edit.toPlainText() == 'Alt Neu'


def test_direct_document_replacement_uses_exact_range_with_repeated_text(qt_app):
    from PySide6.QtGui import QTextCursor
    from app.ui.description_edit import DescriptionEdit
    edit = DescriptionEdit()
    old = 'bbccabaaaacb' + 'Ж🙂' * 214  # 440 code points
    edit.load_description(old)
    insertion = 'abaaaabaabaababcabbccabcccabbac' * 20
    cursor = edit.textCursor()
    cursor.setPosition(1)
    cursor.setPosition(3, QTextCursor.MoveMode.KeepAnchor)
    cursor.insertText(insertion)
    assert edit.toPlainText() == old[:1] + insertion[:12] + old[3:]
    assert len(edit.toPlainText()) == 450
    assert '\ufffd' not in edit.toPlainText()


def test_input_method_commits_are_limited(qt_app):
    from PySide6.QtGui import QInputMethodEvent, QTextCursor
    from app.ui.description_edit import DescriptionEdit
    edit = DescriptionEdit()
    edit.setPlainText('X' * 449)
    edit.moveCursor(QTextCursor.MoveOperation.End)
    event = QInputMethodEvent()
    event.setCommitString('数据')
    edit.inputMethodEvent(event)
    assert edit.toPlainText() == 'X' * 449 + '数'

    edit.setPlainText('Alt')
    edit.moveCursor(QTextCursor.MoveOperation.End)
    multiline = QInputMethodEvent()
    multiline.setCommitString('\nNeu\rWeiter')
    edit.inputMethodEvent(multiline)
    assert edit.toPlainText() == 'Alt Neu Weiter'


def test_legacy_long_text_is_capped_before_editing_and_saving(qt_app):
    from app.models import new_step
    from app.ui.dialogs import StepDialog
    step = new_step()
    step['description'] = 'Alter Text\n' * 60
    editor = StepDialog(step, [])
    field = editor.description_edit
    assert field.toPlainText() == step['description'].replace('\n', ' ')[:450]
    assert editor.description_count_label.text() == '450 / 450 Zeichen'
    assert field.has_valid_length()
    editor.description_important_check.setChecked(True)
    assert editor.value()['description'] == step['description'].replace('\n', ' ')[:450]
    assert editor.value()['description_important'] is True
    field.setPlainText(step['description'][:-1])
    assert field.toPlainText() == step['description'].replace('\n', ' ')[:450]
    assert field.has_valid_length()
    field.setPlainText('Kurzer Text')
    assert field.has_valid_length()
    assert editor.description_count_label.text() == '11 / 450 Zeichen'
    editor.reject()
    assert step['description_important'] is False
    assert len(step['description']) > 450


def test_checkbox_survives_same_type_navigation_and_chain_reorder(qt_app):
    from app.ui.dialogs import StepDialog
    from app.ui.step_chain import StepChainWidget
    editor = StepDialog(None, [])
    editor._go_next()
    editor.description_edit.setPlainText('Hinweis')
    editor.description_important_check.setChecked(True)
    editor._go_back()
    editor._go_next()
    assert editor.value()['description_important'] is True
    assert editor.value()['description'] == 'Hinweis'
    chain = StepChainWidget()
    steps = [dict(id='a', type='file_list', name='A', inputs={}, settings={}, output='out_a', description='A', description_important=True),
             dict(id='b', type='file_list', name='B', inputs={}, settings={}, output='out_b', description='B')]
    for ordered in (steps, list(reversed(steps))):
        chain.set_steps(ordered, rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
        assert '#B42318' in chain._cards['a'].description_label.styleSheet()
        assert '#666666' in chain._cards['b'].description_label.styleSheet()


def test_full_description_keeps_tab_navigation_to_important_checkbox(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from app.models import new_step
    from app.ui.dialogs import StepDialog
    editor = StepDialog(new_step(), [])
    editor.resize(1200, 1600)
    editor.show()
    field = editor.description_edit
    field.setPlainText('X' * 450)
    field.setFocus()
    qt_app.processEvents()
    QTest.keyClick(field, Qt.Key.Key_Tab)
    qt_app.processEvents()
    assert editor.description_important_check.hasFocus()
    assert field.toPlainText() == 'X' * 450
