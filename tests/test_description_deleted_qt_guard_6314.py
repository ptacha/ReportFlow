from __future__ import annotations

from pathlib import Path

import pytest


def test_description_height_callbacks_check_shiboken_validity_and_are_coalesced() -> None:
    source = (Path(__file__).parents[1] / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    assert "from shiboken6 import isValid as _qt_object_is_valid" in source
    assert "def _queue_description_height_update" in source
    assert "def _run_queued_description_height_update" in source
    assert "if not _qt_object_is_valid(self):" in source
    assert "all(_qt_object_is_valid(obj) for obj in (block, scroll, text, body))" in source
    assert "QTimer.singleShot(0, self._update_description_height)" not in source


def test_deleted_description_qframe_is_ignored_when_qt_is_available() -> None:
    pytest.importorskip("PySide6", reason="Real Qt is required for deleted-wrapper regression")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid
    from app.ui.step_chain import StepCard

    app = QApplication.instance() or QApplication(["reportflow-description-delete-test"])
    card = StepCard(
        step_id="a", position=1, category="Datenquellen", name="A",
        input_values=[], output_values=["Ergebnis"], output_rows=[None],
        editable=True, can_move_up=False, can_move_down=False,
        description="Testbeschreibung",
    )
    card.show()
    for _ in range(3):
        app.processEvents()
    block = card.description_block
    assert block is not None and isValid(block)

    # Reproduce the real failure: an update is queued, the child QFrame is
    # deleted during a scenario refresh, and the queued callback fires later.
    card._queue_description_height_update()
    block.deleteLater()
    QCoreApplication.sendPostedEvents(block, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not isValid(block)
    card._update_description_height()  # must be a no-op, never a RuntimeError
    app.processEvents()
    card.deleteLater()
    QCoreApplication.sendPostedEvents(card, QEvent.Type.DeferredDelete)
