from pathlib import Path

from app.branding import APP_VERSION, APP_RELEASE_DATE
from app.task_catalog import STEP_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
JOIN_RUNTIME = (ROOT / "app" / "tasks" / "join_runtime.py").read_text(encoding="utf-8")


def test_release_version():
    assert APP_VERSION == "7.5.1.2"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_mdb_table_name_metadata_is_enabled_by_default_and_structure_is_automatic():
    assert STEP_TEMPLATES["mdb_load"]["add_source_table_column"] is True
    start = DIALOGS.index("    def _build_mdb_load(self) -> None:")
    end = DIALOGS.index("    def _build_csv_merge(self) -> None:", start)
    block = DIALOGS[start:end]
    assert 'QPushButton("Struktur lesen")' not in block
    assert "picker.pathCommitted.connect" in block
    assert "self._queue_csv_structure()" in block
    assert "inspect_mdb(" not in block


def test_manual_structure_buttons_are_removed_and_auto_refresh_is_shared():
    assert 'add_action_button("Struktur lesen"' not in DIALOGS
    assert 'add_action_button("Struktur und Vorschau lesen"' not in DIALOGS
    assert 'add_action_button("XML-Struktur lesen"' not in DIALOGS
    assert "def _refresh_structure_automatically" in DIALOGS
    start = DIALOGS.index("    def _refresh_structure_automatically")
    end = DIALOGS.index("    def _structure_parameter_changed", start)
    assert "self.step_type in self.STRUCTURE_REQUIRED_TYPES" in DIALOGS[start:end]
    assert "self._queue_csv_structure()" in DIALOGS[start:end]


# CSV discovery limits and read/scan ordering are covered by the behavioral
# tests in test_csv_structure_streaming_gui_7313.py.

def test_calculation_operator_dropdown_has_action_names_but_table_keeps_symbols():
    for text in ("+ (Addition)", "- (Subtraktion)", "× (Multiplikation)", "÷ (Division)"):
        assert text in DIALOGS
    assert 'OPERATION_SYMBOLS = {"add": "+", "sub": "-", "mul": "×", "div": "÷"}' in DIALOGS


def test_text_buttons_have_one_height_and_font_standard_without_touching_task_cards():
    assert "TEXT_BUTTON_HEIGHT = FORM_CONTROL_HEIGHT" in DIALOGS
    assert "def configure_text_button(button: QPushButton)" in DIALOGS
    assert 'button.setFixedHeight(TEXT_BUTTON_HEIGHT)' in DIALOGS
    assert 'button.setFont(app.font())' in DIALOGS
    assert 'self.setProperty("reportflowLargeTextButton", True)' in DIALOGS


def test_join_minimum_match_threshold_is_removed_everywhere_runtime_relevant():
    start = DIALOGS.index("    def _build_data_join(self) -> None:")
    end = DIALOGS.index("    def _build_multi_source_consolidate(self) -> None:", start)
    block = DIALOGS[start:end]
    assert 'self._form_group("Nicht zugeordnete Zeilen")' in block
    assert "Mindestübereinstimmung" not in block
    assert "minimum_match_percent" not in STEP_TEMPLATES["data_join"]
    assert "unter dem zulässigen Wert" not in JOIN_RUNTIME
    assert 'result.pop("minimum_match_percent", None)' not in DIALOGS
