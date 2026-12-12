from app.branding import APP_COPYRIGHT, APP_OFFLINE_NOTICE, APP_VERSION


def test_copyright_has_one_short_line_with_details_in_separate_sections() -> None:
    from app.branding import APP_COPYRIGHT_SECTIONS, APP_THIRD_PARTY_NOTICE, APP_ORIGINAL_AUTHORSHIP
    assert APP_VERSION == "7.5.1.1"
    assert APP_COPYRIGHT == "Copyright © 2025-2026 Andrey Shpak | ReportFlow 7.5.1.1 OCR | Open Source"
    assert "\n" not in APP_COPYRIGHT
    sections = dict(APP_COPYRIGHT_SECTIONS)
    assert APP_ORIGINAL_AUTHORSHIP in sections["Programm und ursprünglicher Autor"]
    assert APP_THIRD_PARTY_NOTICE == sections["Drittanbieter-Komponenten"]
    assert "Lizenz und Weitergabe" in sections
    assert APP_OFFLINE_NOTICE in sections["Lokale Datenverarbeitung"]
