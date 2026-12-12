from __future__ import annotations

from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION
from app.ui import theme

ROOT = Path(__file__).resolve().parents[1]
VISUALS = (ROOT / "app" / "ui" / "task_visuals.py").read_text(encoding="utf-8")


def test_release_identity_50123():
    assert APP_VERSION == "7.5.1.1"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_table_qss_has_no_colored_selection_or_focus_fill():
    style = theme.INTERACTION_STYLE
    assert "QTableWidget {\n    selection-background-color: transparent;" in style
    assert "QTableWidget::item:selected:active" in style
    assert "QTableWidget::item:selected:!active" in style
    assert "QTableWidget::item:focus" in style
    assert "background-color: transparent;" in style
    assert "outline: none;" in style


def test_table_delegate_removes_native_selected_focus_and_hover_states():
    assert "class _NeutralTableItemDelegate(QStyledItemDelegate):" in VISUALS
    assert "State_Selected" in VISUALS
    assert "State_HasFocus" in VISUALS
    assert "State_MouseOver" in VISUALS
    install = VISUALS[VISUALS.index("def install_first_row_top_border"):]
    assert 'view.setItemDelegate(delegate)' in install


def test_semantic_error_color_is_not_removed_from_theme():
    assert theme.ERROR_BACKGROUND == "#FDEBEC"
    assert theme.ERROR_TEXT == "#8F2F36"
    assert theme.ERROR_BORDER == "#B54A52"
