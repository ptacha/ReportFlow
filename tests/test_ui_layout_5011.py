from pathlib import Path

SOURCE = Path("app/ui/dialogs.py").read_text(encoding="utf-8")


def block(start_marker: str, end_marker: str) -> str:
    start = SOURCE.index(start_marker)
    end = SOURCE.index(end_marker, start)
    return SOURCE[start:end]


def test_csv_load_offers_four_supported_delimiters_without_custom_field():
    part = block("    def _build_csv_load(self) -> None:", "    def _build_excel_load(self) -> None:")
    selector = block("    def _csv_delimiter_selector(", "    def _csv_common(")
    assert 'self._csv_delimiter_selector(format_form)' in part
    assert 'format_form.addRow("Trennzeichen:", choice)' in selector
    assert '"delimiter_custom"' not in part
    assert '__custom__' not in selector
    assert '"Benutzerdefiniert", "__custom__"' not in SOURCE.split('DELIMITER_ITEMS = ', 1)[1].split('\n', 1)[0]


def test_excel_sheet_choice_is_inline_and_source_reading_is_deferred():
    part = block("    def _build_excel_load(self) -> None:", "    def _build_mdb_load(self) -> None:")
    assert "sheet_edit = DeferredPopupComboBox(360)" in part
    assert "sheet_mode.insert_inline_widget_after(0, sheet_edit)" in part
    assert "self._set_excel_sheet_options(" in part
    assert "self._refresh_structure_automatically()" in part
    assert "open_excel_snapshot(" not in part
    assert 'structure.addRow("Tabellenblatt:", sheet_edit)' not in part


def test_deduplicate_and_excel_column_lists_show_row_numbers():
    dedup = block("class DeduplicationEditor(QWidget):", "class SettingsPage(QWidget):")
    assert "show_row_numbers=True" in dedup
    export = block("    def _build_excel_export(self) -> None:", "    def _sync_excel_rename_options(self) -> None:")
    assert "CheckableColumnEditor(show_row_numbers=True)" in export
    editor = block("class CheckableColumnEditor(QWidget):", "class MultiSourceKeyEditor(QWidget):")
    assert "configure_task_table_row_numbers(self.table, visible=bool(show_row_numbers))" in editor


def test_join_input_combos_are_horizontal_and_standard_height():
    part = block("        join = QWidget()", "        consolidate = QWidget()")
    assert "row_layout = QHBoxLayout(row)" in part
    assert "combo.setFixedHeight(FORM_CONTROL_HEIGHT)" in part
    assert "block_layout = QVBoxLayout(block)" not in part


def test_join_suffix_is_inline_with_suffix_radio():
    part = block("    def _build_data_join(self) -> None:", "    def _build_multi_source_consolidate(self) -> None:")
    assert 'conflict_action.insert_inline_widget_after(conflict_action.findData("suffix"), right_suffix)' in part
    assert 'suffix_label = QLabel("Suffix:")' not in part


def test_consolidation_key_treatment_shows_checkbox_grid_and_exclusive_case():
    part = block("    def _build_multi_source_consolidate(self) -> None:", "    def _build_append_tables(self) -> None:")
    assert 'self._form_group("Schlüsselvergleich")' in part
    assert "ConsolidationKeyTransformEditor(self.original, self)" in part
    editor = block("class ConsolidationKeyTransformEditor(QWidget):", "class SectionTitleDivider(QWidget):")
    assert '"Entfernung von Rand-Leerzeichen"' in editor
    assert '"Entfernung führender Nullen"' in editor
    assert '"Nur Ziffern"' in editor
    assert '"In Kleinbuchstaben umwandeln"' in editor
    assert '"In Großbuchstaben umwandeln"' in editor
    assert "check_grid.addWidget(checkbox, 0, index)" in editor


def test_consolidation_key_table_uses_standard_row_numbers():
    part = block("class MultiSourceKeyEditor(QWidget):", "class MultiFileEditor(QWidget):")
    assert "configure_task_table_row_numbers(self.table)" in part
    assert "setVerticalHeaderLabels" not in part
