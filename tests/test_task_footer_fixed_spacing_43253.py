from pathlib import Path


def _source() -> str:
    return (Path(__file__).parents[1] / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def test_task_footer_is_suspended_in_same_fixed_position_as_type_selection():
    source = _source()
    assert "layout.setContentsMargins(16, 10, 16, 10)" in source
    assert '"save" if is_final else "forward"' in source
    assert "self._navigation_widget.setVisible(True)" in source
    assert "final_layout.setContentsMargins" not in source
    assert "content_layout.addWidget(final_actions)" not in source


def test_single_column_add_row_does_not_request_invalid_one_by_one_span():
    source = _source()
    assert "if table.columnCount() > 1:" in source
    assert "table.setSpan(row, 0, 1, table.columnCount())" in source
