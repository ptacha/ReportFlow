from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.task_catalog import CREATABLE_TASK_TYPES

ROOT = Path(__file__).resolve().parents[1]


def test_all_task_names_are_preserved_and_no_extended_chooser_remains() -> None:
    source = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    texts = (ROOT / "app" / "texts_de.py").read_text(encoding="utf-8")
    assert len(CREATABLE_TASK_TYPES) == 26
    assert {"ocr_text_search", "table_group", "csv_table_export"}.issubset(CREATABLE_TASK_TYPES)
    assert "TASK_TYPE_DESCRIPTIONS" not in texts
    assert "super().__init__(label, parent)" in source
    assert "self.grid.addWidget(button, row, column)" in source
    assert "self.grid.setColumnStretch(2, 1)" in source
    assert "self.title_label = QLabel(self._label_text" not in source
    assert "self.detail_divider" not in source
    assert "_detailed_type_view_button" not in source
    assert "_compact_type_view_button" not in source
    assert "QSettings" not in source


def test_chooser_displays_normal_weight_titles_when_qt_is_available() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires real Qt widget font metrics")
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import StepDialog

    app = QApplication.instance() or QApplication(["reportflow-simple-task-chooser-test"])
    editor = StepDialog(None, [])
    try:
        assert len(editor._type_buttons) == len(CREATABLE_TASK_TYPES)
        assert not hasattr(editor, "_detailed_type_view_button")
        assert not hasattr(editor, "_compact_type_view_button")
        for button in editor._type_buttons.values():
            assert button.font().bold() is False
            assert button.text()
            assert button.height() >= 48
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()
