"""Excel editor: unset column choices differ from explicitly empty choices."""
from __future__ import annotations

from app.excel_column_sync import initial_excel_source_columns


def test_new_excel_sheet_selects_all_columns_when_selection_is_not_set():
    columns = ["A", "B"]
    assert initial_excel_source_columns({"input": "source", "sheet_name": "Links"}, columns) == (columns, columns)
    assert initial_excel_source_columns({}, columns) == (columns, columns)


def test_excel_sheet_with_explicit_empty_choice_does_not_restore_all_columns():
    assert initial_excel_source_columns({"selected_columns": [], "selected_columns_order": ["A", "B"]}, ["A", "B"]) == ([], ["A", "B"])


def test_excel_sheet_retains_independent_per_source_choices():
    a = {"selected_columns": ["B"], "selected_columns_order": ["B", "A"]}
    b = {"selected_columns": ["E", "missing"], "selected_columns_order": ["C", "E", "missing"]}
    assert initial_excel_source_columns(a, ["A", "B"]) == (["B"], ["B", "A"])
    assert initial_excel_source_columns(b, ["C", "D", "E"]) == (["E"], ["C", "E"])


def test_excel_sheet_does_not_erase_old_configuration_when_schema_unknown():
    old = {"selected_columns": ["A"], "selected_columns_order": ["B", "A"]}
    assert initial_excel_source_columns(old, []) == (["A"], ["B", "A"])
