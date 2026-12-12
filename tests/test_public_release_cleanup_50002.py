from pathlib import Path

from app.branding import APP_SUPPORT_EMAIL, APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_public_release_identity_and_legal_files():
    from app.branding import APP_COPYRIGHT, APP_LICENSE_ID
    assert APP_VERSION == "7.5.1.1"
    assert APP_SUPPORT_EMAIL == "shpak@outlook.com"
    assert APP_COPYRIGHT == "Copyright © 2025-2026 Andrey Shpak | ReportFlow 7.5.1.1 OCR | Open Source"
    assert APP_LICENSE_ID == "AGPL-3.0-only"
    assert (ROOT / "LICENSE").is_file()
    assert (ROOT / "NOTICE").is_file()
    for removed_name in (
        "SOURCE-MANIFEST-SHA256.txt",
        "requirements-lock-status.json", "requirements-direct-pins.txt",
        "generate_dependency_lock.bat",
    ):
        assert not (ROOT / removed_name).exists()
    assert not list(ROOT.glob("RELEASE_*.md"))


def test_public_namespace_is_used_for_local_fallback_paths():
    paths_source = (ROOT / "app/paths.py").read_text(encoding="utf-8")
    diagnostics_source = (ROOT / "app/core/diagnostics.py").read_text(encoding="utf-8")
    main_source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert 'Path(local_app_data) / "ReportFlow" / "data"' in paths_source
    assert 'application_log_directory() / "diagnostics.log"' in diagnostics_source
    assert 'return application_dir() / "logs" / "startup_error.log"' in main_source
    assert 'Path(local_app_data) / "ReportFlow" / "logs"' not in main_source
    assert "shpak@outlook.com" in (ROOT / "run_source.bat").read_text(encoding="utf-8")


def test_redundant_editor_labels_are_removed():
    source = (ROOT / "app/ui/dialogs.py").read_text(encoding="utf-8")
    for marker in (
        'mapping_form.addRow("Felder:", mappings)',
        'form.addRow("Ersetzungen:", table)',
        'form.addRow("Konvertierungen:", table)',
        'form.addRow("Sortierung:", table)',
        'values_form.addRow("Wertekonflikte:", conflict)',
        'duplicates.addRow("Doppelte Schlüssel:", duplicate_action)',
        'existing.addRow("Vorhandene Datei:", existing_mode)',
        'Benutzerdefinierte Datums-/Zeitmaske manuell eingeben.',
    ):
        assert marker not in source
    assert '_form_group("SysInfo")' in source
    assert '_check("include_run_info", "SysInfo-Blatt erstellen", True)' in source
