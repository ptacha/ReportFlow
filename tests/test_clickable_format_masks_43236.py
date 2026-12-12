from pathlib import Path


ROOT = Path(__file__).parents[1]


def _conversion_block() -> str:
    source = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    return source[source.index("def _build_convert_data_type"):source.index("def _build_filter_rows")]


def test_custom_format_is_plain_manually_editable_field():
    block = _conversion_block()
    assert "custom = QLineEdit(custom_value)" in block
    assert 'custom.setPlaceholderText("z. B. %d.%m.%Y")' in block
    assert "MaskChipEditor(custom_value" not in block
    assert "Baustein hinzufügen…" not in block


def test_single_reference_table_documents_expected_format_elements():
    block = _conversion_block()
    assert block.count('reference_table = QTableWidget') == 1
    assert block.count("\"Bausteinelement\"") >= 2
    assert block.count("\"Beschreibung\"") >= 2
    assert block.count("\"Beispiel\"") >= 2
    expected = {
        "%Y": "Jahr, vierstellig",
        "%y": "Jahr, zweistellig",
        "%m": "Monat, zweistellig",
        "%d": "Tag, zweistellig",
        "%H": "Stunde 00-23, mit führender Null",
        "%#H": "Stunde 0-23, ohne führende Null",
        "%M": "Minute, mit führender Null",
        "%#M": "Minute, ohne führende Null",
        "%S": "Sekunde, mit führender Null",
        "%#S": "Sekunde, ohne führende Null",
        "%f": "Mikrosekunden",
        "%I": "Stunde 01-12, mit führender Null",
        "%#I": "Stunde 1-12, ohne führende Null",
        "%p": "AM/PM-Kennung",
        "%%": "Prozentzeichen",
    }
    for token, description in expected.items():
        assert token in block
        assert description in block


def test_reference_table_columns_use_equal_stretch_widths():
    block = _conversion_block()
    assert "reference_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)" in block
    assert "ResizeToContents" not in block[block.index("reference_table = QTableWidget"):block.index('dates.addRow("Bausteine:", reference_table)')]


def test_separator_note_is_removed():
    block = _conversion_block()
    assert "Trennzeichen wie . - / : , und Leerzeichen können direkt" not in block
    assert "260602143139 → %y%m%d%H%M%S → 02.06.2026" not in block


def test_reference_table_displays_two_entries_per_visual_row():
    block = _conversion_block()
    assert "reference_row_count = (len(format_reference_rows) + 1) // 2" in block
    assert "reference_table = QTableWidget(reference_row_count, 6)" in block
    assert "column_offset = 0 if item_index < reference_row_count else 3" in block
    assert "reference_table.setFixedHeight(28 + reference_row_count * 25 + 2)" in block
