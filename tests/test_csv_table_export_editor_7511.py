from __future__ import annotations

import os

import pytest

from app.models import new_step


def test_csv_table_export_compact_settings_and_persistent_column_picker():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel, QRadioButton

    from app.ui.dialogs import InlineRadioChoice, StepDialog, WrappedRadioChoice

    app = QApplication.instance() or QApplication(["ReportFlow CSV table export test"])
    step = new_step("csv_table_export", {"delimiter_mode": "custom", "custom_delimiter": "~"})
    step["inputs"] = {"source": "orders"}
    editor = StepDialog(step, [{"label": "Aufträge", "value": "orders", "schema": ["Preis", "Datum"]}])
    try:
        editor.resize(815, 840)
        editor.show()
        app.processEvents()
        settings = editor._settings_pages["csv_table_export"]
        filename = settings.widgets["output_file_name"]
        encoding = settings.widgets["encoding"]
        delimiter = settings.widgets["delimiter_mode"]
        assert isinstance(encoding, InlineRadioChoice)
        assert isinstance(delimiter, WrappedRadioChoice)
        for field in (filename, encoding, delimiter):
            label = next(label for label in field.parentWidget().findChildren(QLabel) if label.buddy() is field)
            assert field.geometry().left() > label.geometry().right()
        assert editor._settings_scroll.horizontalScrollBar().maximum() == 0

        custom = settings.widgets["custom_delimiter"]
        custom_button = custom.parentWidget().findChild(QRadioButton)
        assert custom.isVisible() and custom_button.isChecked()
        assert custom.geometry().left() > custom_button.geometry().right()
        assert editor.value()["settings"]["custom_delimiter"] == "~"
        delimiter.setCurrentIndex(delimiter.findData("pipe"))
        assert custom.isHidden()
        encoding.setCurrentIndex(encoding.findData("utf-8"))
        assert editor.value()["settings"]["delimiter_mode"] == "pipe"
        assert editor.value()["settings"]["encoding"] == "utf-8"

        mode = settings.widgets["csv_table_columns_mode"]
        columns = settings.widgets["selected_columns"]
        assert columns.isVisible() and not columns.isEnabled()
        mode.setCurrentIndex(mode.findData("selected"))
        assert columns.isVisible() and columns.isEnabled()
        columns.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        columns.table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
        choice = columns.values()
        assert len(choice) == 1
        mode.setCurrentIndex(mode.findData("all"))
        assert columns.isVisible() and not columns.isEnabled()
        assert editor.value()["settings"]["selected_columns"] == []
        mode.setCurrentIndex(mode.findData("selected"))
        assert editor.value()["settings"]["selected_columns"] == choice
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()
