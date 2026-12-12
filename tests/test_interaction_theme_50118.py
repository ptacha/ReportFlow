from __future__ import annotations

from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION
from app.ui import theme

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
VISUALS = (ROOT / "app" / "ui" / "task_visuals.py").read_text(encoding="utf-8")
MAIN = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")


def test_release_identity_50118():
    assert APP_VERSION == "7.5.1.1"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_calm_interaction_palette_is_centralized():
    assert theme.SELECTION_BACKGROUND == "#EAF0F6"
    assert theme.HOVER_BACKGROUND == "#F4F5F6"
    assert theme.FOCUS_BORDER == "#AEB7C2"
    assert theme.ERROR_BACKGROUND == "#FDEBEC"
    assert theme.WARNING_BACKGROUND == "#FFF6D8"
    assert theme.SUCCESS_BACKGROUND == "#EAF6ED"
    assert "QTableWidget::item:selected" in theme.INTERACTION_STYLE
    assert "QTableWidget::item:hover" in theme.INTERACTION_STYLE
    assert "QComboBox QAbstractItemView::item:selected" in theme.INTERACTION_STYLE
    assert "QTableWidget::item:selected {\n    background-color: transparent;" in theme.INTERACTION_STYLE
    assert "QTableWidget::item:hover {\n    background-color: transparent;" in theme.INTERACTION_STYLE


def test_dialogs_and_main_window_use_shared_interaction_style():
    assert "MODERN_SETTINGS_STYLE = INTERACTION_STYLE" in DIALOGS
    assert "PROGRAM_ELEMENT_STYLE = INTERACTION_STYLE" in MAIN
    assert "#FDE7E9" not in DIALOGS
    assert "#B42318" not in DIALOGS


def test_extension_inline_editor_does_not_auto_select_all():
    start = DIALOGS.index("class ExtensionFilterEditor(QWidget):")
    end = DIALOGS.index("class DiscoveredColumnViewer(QWidget):", start)
    block = DIALOGS[start:end]
    assert ".selectAll()" not in block
    assert "editor.setCursorPosition(len(editor.text()))" in block


def test_table_action_embedded_cells_keep_neutral_background_when_selected():
    block = VISUALS[VISUALS.index("def refresh_table_action_icons"):VISUALS.index("class _TableActionStateController")]
    assert "SELECTION_BACKGROUND" not in block
    assert 'background_css = "transparent"' in block
    assert "ColorRole.Highlight" not in block


def test_embedded_control_rows_have_symmetric_odd_geometry():
    assert "TABLE_CONTROL_ROW_HEIGHT = FORM_CONTROL_HEIGHT + (TABLE_CONTROL_VERTICAL_MARGIN * 2) + 1" in DIALOGS
    assert "EXTENSION_INLINE_ROW_HEIGHT = TABLE_CONTROL_ROW_HEIGHT + 2" in DIALOGS
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem
    from app.ui.history_message_wrap import install_history_message_wrap

    app = QApplication.instance() or QApplication(["history-row-geometry"])
    table = QTableWidget(2, 7)
    table.setColumnWidth(5, 180)
    table.setItem(0, 5, QTableWidgetItem("Abgeschlossen"))
    table.setItem(1, 5, QTableWidgetItem("Lange Warnung mit zusätzlichen Angaben " * 12))
    controller = install_history_message_wrap(table)
    try:
        controller.reflow()
        assert table.rowHeight(0) >= 41
        assert table.rowHeight(1) > table.rowHeight(0)
        assert all(table.rowHeight(row) % 2 == 1 for row in range(table.rowCount()))
    finally:
        table.close()
        table.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
