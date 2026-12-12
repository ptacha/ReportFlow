from pathlib import Path


DIALOGS = Path(__file__).resolve().parents[1] / "app" / "ui" / "dialogs.py"


def _conversion_block() -> str:
    source = DIALOGS.read_text(encoding="utf-8")
    return source[source.index("def _build_convert_data_type"):source.index("def _build_filter_rows")]


def test_format_row_contains_selector_and_custom_field_on_same_line():
    block = _conversion_block()
    combo_pos = block.index("row_layout.addWidget(combo, 1)")
    custom_pos = block.index("row_layout.addWidget(custom, 0)")
    assert combo_pos < custom_pos
    assert "dates.addRow(format_rows)" in block
    assert 'paired_layout.addWidget(source, row_index, 2)' in block
    assert 'paired_layout.addWidget(target, row_index, 5)' in block
    assert 'arrow = QLabel("→")' in block
    assert "row_layout.addWidget(parts_combo" not in block


def test_custom_mask_field_is_manually_editable_line_edit():
    block = _conversion_block()
    assert "custom = QLineEdit(custom_value)" in block
    assert "edit.setEnabled" in block
    assert "MaskChipEditor(custom_value" not in block


def test_reference_table_is_added_once_after_all_format_rows():
    block = _conversion_block()
    last_format = block.index('dates.addRow(format_rows)')
    table = block.index("reference_table = QTableWidget")
    assert last_format < table
    assert block.count('dates.addRow("Bausteine:", reference_table)') == 1


def test_task_pages_use_non_expanding_bottom_spacer():
    source = DIALOGS.read_text(encoding="utf-8")
    assert "self._settings_bottom_spacer = QSpacerItem" in source
    assert 'if step_type == "convert_data_type":' not in source
    creation = source[source.index("self._settings_bottom_spacer = QSpacerItem"):source.index("scroll.setWidget(content)", source.index("self._settings_bottom_spacer = QSpacerItem"))]
    assert "QSizePolicy.Policy.Fixed" in creation
    assert "QSizePolicy.Policy.Expanding" not in creation
