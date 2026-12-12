from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")
MAIN_WINDOW = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")


def test_release_identity_5018():
    assert APP_VERSION == "7.5.1.1"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_all_standard_form_control_types_share_task_name_height():
    assert "FORM_CONTROL_HEIGHT = 36" in DIALOGS
    assert "def configure_line_edit(edit: QLineEdit)" in DIALOGS
    assert "def configure_combo_box(combo: QComboBox)" in DIALOGS
    assert "def configure_spin_box(spin: QSpinBox | QDoubleSpinBox)" in DIALOGS
    assert DIALOGS.count("setFixedHeight(FORM_CONTROL_HEIGHT)") >= 5


def test_auxiliary_dialogs_receive_shared_form_control_normalization():
    assert "def exec_fixed_dialog(dialog: QDialog) -> int:\n    standardize_form_controls(dialog)" in DIALOGS
    assert "for combo in root.findChildren(QComboBox):" in DIALOGS
    assert "for spin in root.findChildren(QSpinBox):" in DIALOGS
    assert "for spin in root.findChildren(QDoubleSpinBox):" in DIALOGS
    assert "for edit in root.findChildren(QLineEdit):" in DIALOGS
    assert "if not _has_control_container_parent(edit):" in DIALOGS


def test_excel_export_inline_controls_match_standard_height():
    start = DIALOGS.index("class ExportInputsEditor(QWidget):")
    end = DIALOGS.index("\ndef set_combo(", start)
    block = DIALOGS[start:end]
    assert "combo.setFixedHeight(FORM_CONTROL_HEIGHT)" in block
    assert "editor = configure_line_edit(QLineEdit(" in block
    assert "TABLE_CONTROL_VERTICAL_MARGIN" in block


def test_settings_spin_boxes_no_longer_start_at_28_pixels():
    assert "spin.setMinimumHeight(28)" not in DIALOGS
    assert "spin = configure_spin_box(QSpinBox())" in DIALOGS
    assert "spin = configure_spin_box(QDoubleSpinBox())" in DIALOGS


def test_scenario_search_uses_same_control_height():
    assert "from .dialogs import FORM_CONTROL_HEIGHT, NameDialog, StepDialog" in MAIN_WINDOW
    assert "self.scenario_search.setFixedHeight(FORM_CONTROL_HEIGHT)" in MAIN_WINDOW
    assert "self.scenario_search.setMinimumHeight(32)" not in MAIN_WINDOW
