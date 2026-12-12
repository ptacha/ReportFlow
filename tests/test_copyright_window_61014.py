from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from zipfile import ZipFile

import pytest

from app import branding
from app import license_documents as legal
from app.embedded_project_licenses import PROJECT_LICENSES

ROOT = Path(__file__).resolve().parents[1]
LICENSE_SHA256 = "5132c7f0475b02c8107a2e0f0363e70423c62d2664ab927e76193226e5e05905"


def test_short_footer_and_explicit_license_identity():
    assert branding.APP_COPYRIGHT == "Copyright © 2025-2026 Andrey Shpak | ReportFlow 7.5.1.1 OCR | Open Source"
    assert branding.APP_LICENSE_ID == "AGPL-3.0-only"
    assert branding.APP_RELEASE_DATE == "28.11.2026"
    assert "Freeware" not in branding.APP_COPYRIGHT
    assert "Alle Rechte vorbehalten" not in branding.APP_COPYRIGHT


def test_summary_retains_original_author_and_all_agreed_sections():
    sections = dict(branding.APP_COPYRIGHT_SECTIONS)
    assert len(sections) == 12
    assert "Windows OCR" in sections["Texterkennung"]
    assert branding.APP_REPOSITORY_URL in sections["Quellcode und Projektseite"]
    assert "Ursprüngliche Idee, Konzeption und Umsetzung: Andrey Shpak (shpak@outlook.com)" in sections["Programm und ursprünglicher Autor"]
    assert sections["Originalveröffentlichungen und digitale Signatur"] == branding.APP_SIGNATURE_NOTICE
    assert sections["Entwicklungshinweis"] == branding.APP_DEVELOPMENT_NOTICE
    assert sections["Programmsymbol"] == branding.APP_ICON_NOTICE
    assert "Anwendungs- und Testhinweis" not in sections
    license_text = sections["Lizenz und Weitergabe"]
    assert "AGPL-3.0-only" in license_text
    assert "private und kommerzielle Zwecke" in license_text
    assert "ursprünglichen Urheber- und Lizenzhinweise" in license_text
    assert "Quellcode" in license_text
    assert "Abschnitts 13" in license_text
    assert "Laufzeitabhängigkeiten" in sections["Drittanbieter-Komponenten"]
    assert "internen Netzwerk" in sections["Lokale Datenverarbeitung"]
    assert "soweit gesetzlich zulässig" in sections["Gewährleistung und Haftung"]
    assert all(not text.rstrip().endswith(".") for text in sections.values())
    for obsolete in ("Lizenz", "Nutzung und Weiterentwicklung", "Urheberschaft und Änderungen", "Quellcode und Weitergabe"):
        assert obsolete not in sections


def test_agpl_text_is_complete_unmodified_and_embedded():
    raw = (ROOT / "LICENSE").read_bytes()
    assert len(raw) == 34273
    assert hashlib.sha256(raw).hexdigest() == LICENSE_SHA256
    embedded = PROJECT_LICENSES["ReportFlow - AGPLv3"]
    assert embedded.encode("utf-8") == raw
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in embedded
    assert "END OF TERMS AND CONDITIONS" in embedded
    assert "Andrey Shpak" not in embedded


def test_notice_is_static_attribution_and_not_a_separate_embedded_document():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert set(PROJECT_LICENSES) == {"ReportFlow - AGPLv3"}
    for text in (
        "Copyright © 2025-2026 Andrey Shpak",
        "Ursprüngliche Idee, Konzeption und Umsetzung",
        "AGPL-3.0-only",
        "Copyright-Hinweise für ihre eigenen Beiträge",
        "Drittanbieter-Komponenten",
    ):
        assert text in notice
    assert "Änderungen dieses Releases" not in notice
    assert "Stand dieses Releases" not in notice
    assert "Release-Historie" not in notice
    assert "ReportFlow - Urheber- und Änderungshinweise" not in PROJECT_LICENSES


def test_copyright_html_has_internal_contents_links_and_embedded_texts():
    text = legal.copyright_html()
    folded = text.casefold()
    assert branding.APP_VERSION in text
    assert "Copyright ©" in text
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in text
    assert "Drittanbieter-Lizenzen" in text
    assert "Entwicklungshinweis" in text
    assert branding.APP_DEVELOPMENT_NOTICE in text
    assert "Anwendungs- und Testhinweis" not in text
    assert "synthetischen bzw. frei erfundenen Testdaten" not in text
    assert 'href="#entwicklungshinweis"' not in text
    assert 'href="#anwendungs-und-testhinweis"' not in text
    assert "ReportFlow - Urheber- und Änderungshinweise" not in text
    assert 'href="#overview"' in text
    assert 'href="#reportflow-agplv3"' in text
    assert "<script" not in folded
    assert "src=" not in folded
    assert folded.count('href="https://') == 1
    assert f'href="{branding.APP_REPOSITORY_URL.casefold()}"' in folded
    assert '<a href="https://github.com/qpdf/qpdf"' not in folded


def test_copyright_html_escapes_summary_text(monkeypatch):
    monkeypatch.setattr(legal, "APP_NAME", '<img src="x">')
    monkeypatch.setattr(legal, "APP_COPYRIGHT_SECTIONS", (("<Title>", "A & B\n<image>"),))
    text = legal.copyright_html()
    assert "&lt;img" in text
    assert '<img src="x">' not in text
    assert "&lt;Title&gt;" in text
    assert "A &amp; B<br>&lt;image&gt;" in text


def test_source_archive_ships_license_notice_and_embedded_project_license(tmp_path):
    from tools.source_archive import build_archive
    output = build_archive(tmp_path / "source.zip")
    with ZipFile(output) as archive:
        assert archive.read("LICENSE") == (ROOT / "LICENSE").read_bytes()
        assert archive.read("NOTICE") == (ROOT / "NOTICE").read_bytes()
        assert "app/embedded_project_licenses.py" in archive.namelist()
        assert "app/ui/copyright_dialog.py" in archive.namelist()
        assert not any(name.startswith("data/") or "__pycache__" in name for name in archive.namelist())


@pytest.mark.parametrize("missing", ["LICENSE", "NOTICE"])
def test_source_packaging_fails_when_mandatory_legal_file_is_missing(tmp_path, monkeypatch, missing):
    from tools import source_archive
    for name in ("LICENSE", "NOTICE"):
        if name != missing:
            (tmp_path / name).write_text(name)
    monkeypatch.setattr(source_archive, "ROOT", tmp_path)
    with pytest.raises(FileNotFoundError, match=missing):
        source_archive.build_archive(tmp_path / "out.zip")


def test_windows_build_embeds_licenses_and_does_not_copy_loose_license_files():
    source = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert "embed_third_party_licenses.py" in source
    assert "--hidden-import reportflow_embedded_third_party_licenses" in source
    assert 'copy /y "LICENSE" "dist\\ReportFlow\\LICENSE"' not in source
    assert 'copy /y "NOTICE" "dist\\ReportFlow\\NOTICE"' not in source
    assert "collect_third_party_licenses.py \"dist\\ReportFlow\\licenses\"" not in source


def test_windows_verifier_rejects_loose_legal_material(tmp_path):
    from tools.verify_windows_bundle import verify_bundle
    (tmp_path / "LICENSE").write_text("x")
    (tmp_path / "NOTICE").write_text("x")
    (tmp_path / "licenses").mkdir()
    errors = verify_bundle(tmp_path)
    assert any("LICENSE" in error and "eingebettet" in error for error in errors)
    assert any("NOTICE" in error and "eingebettet" in error for error in errors)
    assert any("licenses" in error and "eingebettet" in error for error in errors)


def test_footer_has_keyboard_link_and_never_opens_external_url():
    source = (ROOT / "app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'text-decoration: underline' in source
    assert 'copyright_label.setOpenExternalLinks(False)' in source
    assert 'Qt.TextInteractionFlag.LinksAccessibleByKeyboard' in source
    assert 'copyright_label.linkActivated.connect(self._open_copyright_dialog)' in source
    tree = ast.parse(source)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    node = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "_open_copyright_dialog")
    method = ast.get_source_segment(source, node)
    assert 'if self._copyright_dialog is None' in method
    assert 'if link != "reportflow-copyright"' in method
    assert 'dialog.exec()' in method
    assert 'dialog.show()' not in method


def test_license_dialog_is_modal_fixed_embedded_and_has_inner_margin():
    source = (ROOT / "app/ui/copyright_dialog.py").read_text(encoding="utf-8")
    assert 'self.setModal(True)' in source
    assert 'Qt.WindowModality.ApplicationModal' in source
    assert 'self.setFixedSize(width, height)' in source
    assert 'self.setSizeGripEnabled(False)' in source
    assert 'WindowMinimizeButtonHint, False' in source
    assert 'WindowMaximizeButtonHint, False' in source
    assert 'self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)' in source
    assert 'self.overview.setOpenExternalLinks(False)' in source
    assert 'self.overview.setOpenLinks(False)' in source
    assert 'self.overview.document().setDocumentMargin(18.0)' in source
    assert 'self.overview.anchorClicked.connect(self._follow_internal_link)' in source
    assert 'url.toString() == APP_REPOSITORY_URL' in source
    assert 'QDesktopServices.openUrl(url)' in source
    assert 'subprocess' not in source
    assert 'QComboBox' not in source
    assert 'Lizenz anzeigen' not in source
    assert 'Drittanbieter-Lizenzen anzeigen' not in source
