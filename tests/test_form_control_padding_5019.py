from pathlib import Path

from app.branding import APP_RELEASE_DATE, APP_VERSION


ROOT = Path(__file__).resolve().parents[1]
MAIN = (ROOT / "main.py").read_text(encoding="utf-8")
DIALOGS = (ROOT / "app" / "ui" / "dialogs.py").read_text(encoding="utf-8")


def test_release_identity_5019():
    assert APP_VERSION == "7.5.1.2"
    assert APP_RELEASE_DATE == "28.11.2026"


def test_line_edits_and_combos_share_task_name_inner_padding():
    expected_line = (
        "QLineEdit { padding-top: 0px; padding-right: 8px; "
        "padding-bottom: 0px; padding-left: 8px; }"
    )
    expected_combo = (
        "QComboBox { padding-top: 0px; padding-right: 8px; "
        "padding-bottom: 0px; padding-left: 8px; }"
    )
    assert expected_line in MAIN
    assert expected_combo in MAIN


def test_spinboxes_use_inner_line_edit_padding_without_outer_padding():
    # QSpinBox/QDoubleSpinBox содержат QLineEdit; глобальное правило для QLineEdit задаёт
    # тексту те же боковые отступы 8 px, не затрагивая штатную область стрелок.
    assert "QSpinBox { padding" not in MAIN
    assert "QDoubleSpinBox { padding" not in MAIN
    assert "QSpinBox, QDoubleSpinBox" not in MAIN
    assert "if isinstance(parent, (QComboBox, QSpinBox, QDoubleSpinBox))" in DIALOGS


def test_task_name_height_and_padding_reference_remain_compatible():
    assert "FORM_CONTROL_HEIGHT = 36" in DIALOGS
    assert "configure_line_edit(self.name_edit)" in DIALOGS
