"""Important task notes keep selectable text beside the shared warning icon."""
from __future__ import annotations

import os

import pytest


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication(["reportflow-important-warning-icon"])
    yield application
    for window in application.topLevelWidgets():
        window.close()
        window.deleteLater()
    application.processEvents()


def _settle(application):
    for _ in range(8):
        application.processEvents()


def _card(description, *, important=True):
    from app.ui.step_chain import StepCard

    card = StepCard(
        step_id="warning", position=1, category="Datenquellen", name="CSV lesen",
        input_values=[], output_values=["Daten"], output_rows=[12],
        editable=True, can_move_up=False, can_move_down=False,
        description=description, description_important=important,
    )
    card.resize(720, card.sizeHint().height())
    card.show()
    return card


@pytest.mark.parametrize("important", [False, True])
def test_only_important_notes_receive_an_icon_without_changing_user_text(qt_app, important):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget

    original = 'CSV "10.01.2026" prüfen; <b>kein HTML</b> - Кириллица'
    card = _card(original, important=important)
    _settle(qt_app)
    text = card.description_label
    assert text.text() == original
    assert text.textFormat() == Qt.TextFormat.PlainText
    assert text.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert text.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard
    assert text.font().bold() is important
    assert card.description_block.layout().count() == 1
    icon = card.description_warning_icon
    assert (icon is not None) is important
    if important:
        assert icon.isVisible()
        assert not icon.pixmap().isNull()
        assert icon.accessibleName() == "Wichtig"
    assert not any(widget.toolTip() for widget in card.findChildren(QWidget))


@pytest.mark.parametrize("important", [False, True])
def test_empty_notes_have_neither_description_block_nor_icon(qt_app, important):
    card = _card("  ", important=important)
    _settle(qt_app)
    assert card.description_block is None
    assert card.description_warning_icon is None


def test_short_important_note_keeps_icon_visible_and_before_text(qt_app):
    from PySide6.QtCore import QPoint

    card = _card("Wichtig")
    _settle(qt_app)
    icon = card.description_warning_icon
    scroll = card.description_scroll
    block = card.description_block
    icon_top = icon.mapTo(block, QPoint())
    scroll_top = scroll.mapTo(block, QPoint())
    assert icon.size().width() == icon.size().height() == 20
    assert icon_top.x() + icon.width() + 8 <= scroll_top.x()
    assert abs(icon_top.y() - scroll_top.y()) <= 1
    assert icon_top.y() >= 0
    assert icon_top.y() + icon.height() <= block.height()
    assert scroll.horizontalScrollBar().maximum() == 0
    assert scroll.verticalScrollBar().maximum() == 0
    assert card.output_anchor_y(0, card) < block.geometry().top()


def test_important_note_reflows_after_narrowing_and_restoring_width(qt_app):
    description = ("Importierte Datumswerte prüfen und fehlerhafte Werte korrigieren. " * 7)[:450]
    card = _card(description)
    _settle(qt_app)
    wide_height = card.description_label.height()
    for width in (535, 950, 535, 720):
        card.resize(width, card.sizeHint().height())
        _settle(qt_app)
        block = card.description_block
        assert block.height() <= card.body.height()
        assert card.description_scroll.horizontalScrollBar().maximum() == 0
        assert card.description_label.text() == description
        required, _ = card._wrapped_description_height(
            card.description_label, card.description_scroll.viewport().width(),
        )
        assert abs(card.description_label.height() - required) <= 1
    assert abs(card.description_label.height() - wide_height) <= 1


def test_unused_result_tint_preserves_important_icon_and_text(qt_app):
    from app.ui.step_chain import UNUSED_CARD_BACKGROUND

    card = _card("Originaler Hinweis")
    _settle(qt_app)
    icon = card.description_warning_icon
    pixmap_key = icon.pixmap().cacheKey()
    for highlighted in (True, False, True):
        card.set_unused_result_highlighted(highlighted)
        _settle(qt_app)
        background = UNUSED_CARD_BACKGROUND if highlighted else "#FFFFFF"
        assert background in card.description_block.styleSheet()
        assert background in card.description_scroll.styleSheet()
        assert background in card.description_label.styleSheet()
        assert "#B42318" in card.description_label.styleSheet()
        assert icon.isVisible()
        assert "transparent" in icon.styleSheet()
        assert icon.pixmap().cacheKey() == pixmap_key
        assert card.description_label.text() == "Originaler Hinweis"
