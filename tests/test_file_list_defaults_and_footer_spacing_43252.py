from pathlib import Path

from app.task_catalog import STEP_TEMPLATES
from app.tasks.file_runtime import FileTaskRuntimeMixin


def test_file_list_default_extensions_are_pdf_zip_csv():
    assert STEP_TEMPLATES["file_list"]["include_extensions"] == [".pdf", ".zip", ".csv"]


def test_extension_normalization_accepts_missing_dot_and_wildcard():
    assert FileTaskRuntimeMixin._normalize_extensions(["pdf", ".ZIP", "*.csv"]) == {".pdf", ".zip", ".csv"}
    source = (Path(__file__).parents[1] / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    assert 'if text.startswith("*."):' in source
    assert 'if text and not text.startswith("."):' in source


def test_task_settings_reuse_fixed_task_selection_footer():
    source = (Path(__file__).parents[1] / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    assert "self.settings_back_button = self.back_button" in source
    assert "self.settings_save_button = self.primary_button" in source
    assert "self.settings_cancel_button = self.cancel_button" in source
    assert "self._navigation_widget.setVisible(True)" in source
    assert "final_actions = QWidget(content)" not in source
