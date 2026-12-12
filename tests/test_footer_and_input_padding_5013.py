from pathlib import Path

from app.branding import APP_COPYRIGHT, APP_VERSION


ROOT = Path(__file__).resolve().parents[1]


def test_footer_identity_and_version():
    assert APP_VERSION == "7.5.1.1"
    assert APP_COPYRIGHT == "Copyright © 2025-2026 Andrey Shpak | ReportFlow 7.5.1.1 OCR | Open Source"
    assert "Freeware" not in APP_COPYRIGHT
    assert "Alle Rechte vorbehalten" not in APP_COPYRIGHT
    source = (ROOT / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert "APP_SUPPORT_EMAIL" not in source
    assert "APP_WEBSITE" not in source
    assert "footer_layout.addWidget(copyright_label)" in source
    assert "copyright_label.linkActivated.connect(self._open_copyright_dialog)" in source
    assert "copyright_label.setOpenExternalLinks(False)" in source


def test_global_input_controls_have_horizontal_padding():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    for selector in ("QLineEdit", "QComboBox"):
        assert selector in source
    assert source.count("padding-top: 0px") >= 2
    assert source.count("padding-right: 8px") >= 2
    assert source.count("padding-bottom: 0px") >= 2
    assert source.count("padding-left: 8px") >= 2
    assert "QSpinBox, QDoubleSpinBox" not in source
