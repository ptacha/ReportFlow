from __future__ import annotations

import os

import pytest

from app.step_description import limit_description


@pytest.fixture
def qt_app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6', reason='Actual Qt is required for strict description input and bold rendering')
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(['reportflow-strict-description'])
    yield app
    for window in app.topLevelWidgets():
        window.close()
    app.processEvents()


@pytest.mark.parametrize('size', [449, 450, 451, 1000])
def test_loading_legacy_text_is_capped_and_cannot_undo_to_a_longer_state(qt_app, size):
    from PySide6.QtCore import QMimeData, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from app.ui.description_edit import DescriptionEdit
    edit = DescriptionEdit()
    edit.show()
    original = '🙂' * size
    expected = limit_description(original)
    edit.load_description(original)
    assert edit.toPlainText() == expected
    assert edit.has_valid_length()
    assert not edit.document().isUndoAvailable()
    edit.undo()
    assert edit.toPlainText() == expected
    edit.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClicks(edit, 'new text')
    assert len(edit.toPlainText()) <= 450
    mime = QMimeData()
    mime.setText('PASTE' * 1000)
    edit.insertFromMimeData(mime)
    assert len(edit.toPlainText()) == 450
    for _ in range(5):
        edit.undo()
        assert len(edit.toPlainText()) <= 450
    for _ in range(5):
        edit.redo()
        assert len(edit.toPlainText()) <= 450
    QTest.keyClick(edit, Qt.Key.Key_Return)
    assert len(edit.toPlainText()) <= 450


def test_replacement_inside_loaded_legacy_text_preserves_the_suffix(qt_app):
    from PySide6.QtCore import QMimeData
    from PySide6.QtGui import QTextCursor
    from app.ui.description_edit import DescriptionEdit
    edit = DescriptionEdit()
    original = 'L' * 100 + 'M' * 200 + 'R' * 150
    edit.load_description(original + 'LEGACY OVERFLOW' * 80)
    cursor = edit.textCursor()
    cursor.setPosition(100)
    cursor.setPosition(300, QTextCursor.MoveMode.KeepAnchor)
    edit.setTextCursor(cursor)
    mime = QMimeData()
    mime.setText('N' * 700)
    edit.insertFromMimeData(mime)
    assert edit.toPlainText() == 'L' * 100 + 'N' * 200 + 'R' * 150
    edit.undo()
    assert edit.toPlainText() == original
    edit.redo()
    assert len(edit.toPlainText()) == 450


def test_direct_document_and_input_method_edits_cannot_bypass_cap_after_loading(qt_app):
    from PySide6.QtGui import QInputMethodEvent, QTextCursor
    from app.ui.description_edit import DescriptionEdit
    edit = DescriptionEdit()
    edit.load_description('X' * 1000)
    cursor = edit.textCursor()
    cursor.setPosition(0)
    cursor.insertText('Y' * 600)
    assert edit.toPlainText() == 'X' * 450
    edit.document().setPlainText('Z' * 1200)
    assert edit.toPlainText() == 'Z' * 450
    edit.moveCursor(QTextCursor.MoveOperation.End)
    event = QInputMethodEvent()
    event.setCommitString('数据')
    edit.inputMethodEvent(event)
    assert edit.toPlainText() == 'Z' * 450


@pytest.mark.parametrize('important', [False, True])
def test_card_caps_legacy_description_and_has_correct_font_and_color(qt_app, important):
    from PySide6.QtCore import Qt
    from app.ui.step_chain import StepCard
    text = ('Проверка данных\n' * 80)
    card = StepCard(
        step_id='strict', position=1, category='Datenquellen', name='Quelle',
        input_values=[], output_values=['result'], output_rows=[None],
        editable=True, can_move_up=False, can_move_down=False,
        description=text, description_important=important,
    )
    card.show()
    qt_app.processEvents()
    label = card.description_label
    assert label.text() == limit_description(text)
    assert label.font().bold() is important
    assert ('#B42318' if important else '#666666') in label.styleSheet()
    assert '#FFFFFF' in label.styleSheet()
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.wordWrap()
    assert not hasattr(card, 'description_button')
    assert card.output_anchor_y(0, card) < card.description_block.geometry().top()


def test_unchecking_important_resets_bold_and_color_after_chain_refresh(qt_app):
    from app.ui.step_chain import StepChainWidget
    chain = StepChainWidget()
    step = dict(id='a', type='file_list', name='A', output='out', inputs={}, settings={}, description='Hinweis')
    for important in [True, False, True]:
        step['description_important'] = important
        chain.set_steps([step], rows_by_id={}, additional_rows_by_id={}, type_categories={}, output_labels={})
        chain.show()
        qt_app.processEvents()
        label = chain._cards['a'].description_label
        assert label.font().bold() is important
        assert ('#B42318' if important else '#666666') in label.styleSheet()
