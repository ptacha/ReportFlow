"""Unused task cards use a subtle background tint without moving their content."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_unused_background_is_scoped_to_task_body_and_comment():
    """Keep the category accent and normal selection/interaction styles intact."""
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    assert 'UNUSED_CARD_BACKGROUND = "#FCEAEA"' in source
    assert "self.body.setStyleSheet(" in source
    assert "QWidget#stepCardBody" in source
    assert "QFrame#stepDescriptionBlock" in source
    assert "QScrollArea#stepDescriptionScroll" in source
    assert "QLabel#stepDescriptionText" in source
    assert "self._unused_outline.setVisible(highlighted)" in source


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Qt needed for live card styling checks")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["reportflow-unused-background-test"])
    yield app
    for widget in app.topLevelWidgets():
        widget.close()
    app.processEvents()


@pytest.mark.parametrize("important", [False, True])
def test_unused_tint_covers_body_and_comment_and_is_reversible(qt_app, important):
    from app.ui.step_chain import StepCard, UNUSED_CARD_BACKGROUND

    card = StepCard(
        step_id="unused", position=12, category="Datenquellen", name="Unbenutzte Quelle",
        input_values=[], output_values=["Quelle"], output_rows=[None],
        editable=True, can_move_up=True, can_move_down=True,
        description="Ausgabe nicht verbunden", description_important=important,
    )
    card.resize(680, card.sizeHint().height())
    card.show()
    qt_app.processEvents()

    # The accent is a frame, not an interactive part of the unused marker.
    from PySide6.QtWidgets import QFrame
    accent = card.findChild(QFrame, "groupAccent")
    accent_style = accent.styleSheet()
    normal_height = card.height()
    assert card.body.styleSheet() == ""
    assert "#FFFFFF" in card.description_block.styleSheet()

    card.set_selected(True)
    card.set_unused_result_highlighted(True)
    qt_app.processEvents()
    assert card._unused_result_highlighted
    for element in (card.body, card.description_block, card.description_scroll, card.description_label):
        assert UNUSED_CARD_BACKGROUND in element.styleSheet()
    assert card._unused_outline.isVisible()
    assert card._selected
    assert card.height() == normal_height
    assert accent.styleSheet() == accent_style
    assert ("#B42318" if important else "#666666") in card.description_label.styleSheet()

    card.set_unused_result_highlighted(False)
    qt_app.processEvents()
    assert card.body.styleSheet() == ""
    for element in (card.description_block, card.description_scroll, card.description_label):
        assert "#FFFFFF" in element.styleSheet()
        assert UNUSED_CARD_BACKGROUND not in element.styleSheet()
    assert not card._unused_outline.isVisible()
    assert card._selected
    assert card.height() == normal_height
    card.close()


def test_unused_tint_with_no_description_does_not_add_a_comment(qt_app):
    from app.ui.step_chain import StepCard, UNUSED_CARD_BACKGROUND

    card = StepCard(
        step_id="no_comment", position=1, category="Datenquellen", name="Quelle",
        input_values=[], output_values=["Ausgabe"], output_rows=[None],
        editable=True, can_move_up=False, can_move_down=False,
    )
    card.show()
    card.set_unused_result_highlighted(True)
    assert UNUSED_CARD_BACKGROUND in card.body.styleSheet()
    assert card.description_block is None
    card.set_unused_result_highlighted(False)
    assert card.body.styleSheet() == ""
    card.close()
