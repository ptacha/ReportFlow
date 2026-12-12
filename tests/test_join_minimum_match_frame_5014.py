from pathlib import Path

from app.branding import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_compound_spinboxes_do_not_receive_global_padding():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert APP_VERSION == "7.5.1.1"
    assert "QLineEdit { padding-top: 0px; padding-right: 8px; padding-bottom: 0px; padding-left: 8px; }" in source
    assert "QSpinBox, QDoubleSpinBox" not in source
    assert "QDateEdit, QTimeEdit, QDateTimeEdit" not in source


def test_footer_does_not_show_public_contact_fields():
    source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert 'details_label = QLabel(f"Version {APP_VERSION} vom {APP_RELEASE_DATE}")' not in source
    assert "APP_SUPPORT_EMAIL" not in source
    assert "APP_WEBSITE" not in source
