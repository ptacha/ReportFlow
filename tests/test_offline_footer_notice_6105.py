from app.branding import APP_COPYRIGHT, APP_OFFLINE_NOTICE


def test_offline_notice_is_scoped_to_data_processing() -> None:
    from app.branding import APP_SOURCE_SETUP_NOTICE
    assert APP_OFFLINE_NOTICE == (
        "Für die Datenverarbeitung ist keine Internetverbindung erforderlich. "
        "Die Verarbeitung erfolgt auf dem lokalen Computer. Dateien können auch aus dem "
        "internen Netzwerk gelesen und dort gespeichert werden"
    )
    assert "Internetverbindung erfordern" in APP_SOURCE_SETUP_NOTICE


def test_offline_notice_is_in_copyright_dialog_not_short_footer() -> None:
    from app.branding import APP_COPYRIGHT_SECTIONS
    assert APP_OFFLINE_NOTICE not in APP_COPYRIGHT
    sections = dict(APP_COPYRIGHT_SECTIONS)
    assert sections["Lokale Datenverarbeitung"].startswith(APP_OFFLINE_NOTICE)
    assert sum(text.count(APP_OFFLINE_NOTICE) for _, text in APP_COPYRIGHT_SECTIONS) == 1


def test_footer_keeps_sentence_separator_but_no_terminal_periods() -> None:
    from app.branding import APP_COPYRIGHT_SECTIONS
    assert "erforderlich. Die Verarbeitung" in APP_OFFLINE_NOTICE
    assert not APP_COPYRIGHT.endswith(".")
    for _, text in APP_COPYRIGHT_SECTIONS:
        assert all(not p.rstrip().endswith(".") for p in text.splitlines() if p)
