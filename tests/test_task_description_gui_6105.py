from __future__ import annotations

import copy
import os

import pytest

from app.step_description import limit_description, normalize_description

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@pytest.fixture
def qt_app():
    pytest.importorskip('PySide6', reason='PySide6 is required for real task-description widget tests')
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(['reportflow-description-test'])
    yield app
    for window in app.topLevelWidgets():
        window.close()
    app.processEvents()


def _card(description='', *, editable=True):
    from app.ui.step_chain import StepCard
    return StepCard(
        step_id='step_note', position=1, category='Datenquellen', name='<Name> & Beispiel',
        input_values=['Quelle'], output_values=['Ergebnis'], output_rows=[None],
        editable=editable, can_move_up=False, can_move_down=False, description=description,
    )


def test_description_button_absent_for_empty_or_legacy_task(qt_app):
    from app.ui.step_chain import StepChainWidget
    for text in ('', ' \n\t'):
        card = _card(text)
        assert not hasattr(card, 'description_button')
        card.close()
    chain = StepChainWidget()
    chain.set_steps(
        [{'id': 'old', 'name': 'Alt', 'type': 'file_list', 'output': 'result', 'inputs': {}, 'settings': {}}],
        rows_by_id={}, additional_rows_by_id={}, type_categories={'file_list': 'Datenquellen'},
        output_labels={}, editable=True,
    )
    assert not hasattr(chain._cards['old'], 'description_button')


def test_inline_plain_text_selection_does_not_open_another_window(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    text = '<b>Kein HTML</b>\nПроверка\nZeile & "Text"\n' + 'Langer Absatz\n' * 60
    card = _card(text)
    card.show()
    qt_app.processEvents()
    label = card.description_label
    assert label.text() == limit_description(text)
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.toolTip() == ''
    before = set(qt_app.topLevelWidgets())
    QTest.mouseClick(label, Qt.MouseButton.LeftButton)
    qt_app.processEvents()
    assert set(qt_app.topLevelWidgets()) == before
    assert not hasattr(card, '_description_dialog')
    assert not hasattr(card, 'description_button')


def test_locked_task_keeps_inline_description_selectable(qt_app):
    from PySide6.QtCore import Qt
    card = _card('Lesbare Beschreibung', editable=False)
    card.show()
    qt_app.processEvents()
    assert card.description_label.isEnabled()
    assert card.description_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard
    assert card.description_label.text() == 'Lesbare Beschreibung'
    assert not hasattr(card, 'description_button')


def test_chain_passes_description_to_the_correct_task_after_reorder(qt_app):
    from app.ui.step_chain import StepChainWidget
    chain = StepChainWidget()
    steps = [
        {'id': 'a', 'name': 'A', 'type': 'file_list', 'output': 'a_out', 'inputs': {}, 'settings': {}, 'description': 'Text A'},
        {'id': 'b', 'name': 'B', 'type': 'file_list', 'output': 'b_out', 'inputs': {}, 'settings': {}, 'description': 'Text B'},
    ]
    for ordered in (steps, list(reversed(steps))):
        chain.set_steps(ordered, rows_by_id={}, additional_rows_by_id={}, type_categories={'file_list': 'Datenquellen'}, output_labels={}, editable=True)
        for step in steps:
            card = chain._cards[step['id']]
            assert card.description_label.text() == step['description']


def test_every_task_editor_has_common_description_and_preserves_legacy_empty_value(qt_app):
    from app.models import new_step
    from app.task_catalog import CREATABLE_TASK_TYPES, STEP_TEMPLATES
    from app.ui.dialogs import StepDialog
    for task_type in CREATABLE_TASK_TYPES:
        step = new_step(task_type, copy.deepcopy(STEP_TEMPLATES[task_type]))
        step.pop('description')
        editor = StepDialog(step, [])
        assert editor.description_edit.toPlainText() == ''
        text = f'{task_type}\nZweck des Schritts\nПояснение'
        editor.description_edit.setPlainText(text)
        value = editor.value()
        assert value['description'] == normalize_description(text)
        assert 'description' not in value['settings']
        assert 'description' not in step
        editor.close()
        editor.deleteLater()
        qt_app.processEvents()


def test_unsaved_description_survives_navigation_with_same_task_type(qt_app):
    from app.ui.dialogs import StepDialog
    editor = StepDialog(None, [])
    editor._go_next()
    editor.description_edit.setPlainText('Gemeinsame Beschreibung')
    editor._go_back()
    editor._go_next()
    assert editor.description_edit.toPlainText() == 'Gemeinsame Beschreibung'
    assert editor.value()['description'] == 'Gemeinsame Beschreibung'


def test_editor_cancel_does_not_change_original_description(qt_app):
    from app.models import new_step
    from app.ui.dialogs import StepDialog
    step = new_step()
    step['description'] = 'Gespeichert'
    editor = StepDialog(step, [])
    editor.description_edit.setPlainText('Nicht gespeichert')
    editor.reject()
    assert step['description'] == 'Gespeichert'
