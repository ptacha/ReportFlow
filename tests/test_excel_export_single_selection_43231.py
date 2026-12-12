from pathlib import Path


def test_excel_export_does_not_expand_related_output_group():
    source = (Path(__file__).parents[1] / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    start = source.index("    def _group_values(self, reference: str) -> list[str]:")
    end = source.index("\n    def _suggested_sheet_name", start)
    implementation = source[start:end]

    assert 'return [selected] if selected else []' in implementation
    assert 'output_group' not in implementation
    assert 'for candidate in self.available_output_items' not in implementation
