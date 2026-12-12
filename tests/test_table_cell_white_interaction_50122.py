from __future__ import annotations

from app.branding import APP_RELEASE_DATE, APP_VERSION
from app.ui import theme


def test_release_identity_50122():
    assert APP_VERSION == "7.5.1.2"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_table_cells_do_not_receive_hover_or_selection_fill():
    style = theme.INTERACTION_STYLE
    assert "QTableWidget::item:hover {\n    background-color: transparent;" in style
    assert "QTableWidget::item:selected {\n    background-color: transparent;" in style


def test_non_table_semantic_and_selection_colors_remain_available():
    assert theme.SELECTION_BACKGROUND == "#EAF0F6"
    assert theme.HOVER_BACKGROUND == "#F4F5F6"
    assert theme.TEXT_SELECTION_BACKGROUND == "#DCE6F0"
    assert theme.FOCUS_BORDER == "#AEB7C2"
    assert theme.ERROR_BACKGROUND == "#FDEBEC"
    assert theme.WARNING_BACKGROUND == "#FFF6D8"
    assert theme.SUCCESS_BACKGROUND == "#EAF6ED"
