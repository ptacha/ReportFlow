from __future__ import annotations

from app.branding import APP_COPYRIGHT, APP_OFFLINE_NOTICE, APP_VERSION
from app import texts_de


def test_release_version_and_copyright_final_sentence_has_no_period() -> None:
    from app.branding import APP_THIRD_PARTY_NOTICE, APP_COPYRIGHT_SECTIONS
    assert APP_VERSION == "7.5.1.2"
    assert "eingebettet" in APP_THIRD_PARTY_NOTICE
    assert APP_THIRD_PARTY_NOTICE.endswith("im ausgelieferten Ordner Tools")
    assert APP_OFFLINE_NOTICE in dict(APP_COPYRIGHT_SECTIONS)["Lokale Datenverarbeitung"]
    assert not APP_COPYRIGHT.rstrip().endswith(".")


def test_central_validation_messages_do_not_end_with_period() -> None:
    messages = [
        value
        for name, value in vars(texts_de).items()
        if name.startswith("MSG_") and isinstance(value, str)
    ]
    assert messages
    assert all(not value.rstrip().endswith(".") for value in messages)


def test_known_user_facing_terminal_sentences_have_no_period() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    forbidden = {
        "Eine Szenarioprüfung läuft bereits. Abschluss der aktuellen Prüfung abwarten.",
        "Die laufende Szenarioprüfung zuerst abschließen lassen.",
        "Die Excel-Arbeitsmappe enthält kein Arbeitsblatt.",
        "Szenario muss ein Objekt sein.",
        "Szenario-ID fehlt.",
    }
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [root / "main.py", *sorted((root / "app").rglob("*.py"))]
    )
    for text in forbidden:
        assert text not in source
