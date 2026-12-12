from pathlib import Path

SOURCE = Path("app/ui/dialogs.py").read_text(encoding="utf-8")


def block(start: str, end: str) -> str:
    i = SOURCE.index(start)
    j = SOURCE.index(end, i)
    return SOURCE[i:j]


def test_task_tables_use_compact_standard_row_number_header():
    assert "TABLE_ROW_NUMBER_WIDTH = 38" in SOURCE
    assert "def configure_task_table_row_numbers" in SOURCE
    for start, end in (
        ("class StringListEditor(QWidget):", "def normalize_extension_text"),
        ("class ExtensionFilterEditor(QWidget):", "class CheckableColumnEditor(QWidget):"),
        ("class CheckableColumnEditor(QWidget):", "class MultiSourceKeyEditor(QWidget):"),
        ("class MultiSourceKeyEditor(QWidget):", "class MultiFileEditor(QWidget):"),
        ("class SimpleTableEditor(QWidget):", "class JoinKeyTableEditor(InlineChoiceTableEditor):"),
        ("class CalculationRowsEditor(QWidget):", "class CalculatedColumnsEditor(SimpleTableEditor):"),
        ("class MultiSourceInputsEditor(QWidget):", "class ExportInputsEditor(QWidget):"),
        ("class ExportInputsEditor(QWidget):", "class StepDialog(QWidget):"),
    ):
        part = block(start, end)
        assert "configure_task_table_row_numbers(self.table" in part


def test_deduplication_editor_has_no_extra_outer_margins():
    part = block("class DeduplicationEditor(QWidget):", "class SettingsPage(QWidget):")
    assert "layout.setContentsMargins(0, 0, 0, 0)" in part
    assert "layout.setSpacing(10)" in part


def test_consolidation_key_treatment_has_checkbox_grid_and_case_radios():
    part = block("    def _build_multi_source_consolidate(self) -> None:", "    def _build_append_tables(self) -> None:")
    assert 'self._form_group("Schlüsselvergleich")' in part
    assert "ConsolidationKeyTransformEditor(self.original, self)" in part
    editor = block("class ConsolidationKeyTransformEditor(QWidget):", "class SectionTitleDivider(QWidget):")
    assert "check_grid = QGridLayout()" in editor
    assert "checkbox = QCheckBox(label, self)" in editor
    assert "self._case_choice = WrappedRadioChoice(" in editor
    assert 'QLabel("Groß-/Kleinschreibung:", self)' in editor
