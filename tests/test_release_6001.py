from __future__ import annotations

import tempfile
from pathlib import Path

from app.branding import APP_COPYRIGHT, APP_OFFLINE_NOTICE, APP_VERSION
from tools.collect_third_party_licenses import _requirement_names, _safe_filename
from tools.verify_windows_bundle import verify_bundle


ROOT = Path(__file__).resolve().parents[1]


def test_release_identity_and_open_source_notice():
    from app.branding import APP_LICENSE_ID
    assert APP_VERSION == "7.5.1.1"
    assert APP_COPYRIGHT == "Copyright © 2025-2026 Andrey Shpak | ReportFlow 7.5.1.1 OCR | Open Source"
    assert APP_LICENSE_ID == "AGPL-3.0-only"


def test_project_license_and_notice_are_present():
    for name in ("LICENSE", "NOTICE"):
        assert (ROOT / name).is_file()


def test_gui_dpi_smoke_adds_project_root_before_app_import():
    source = (ROOT / "tools" / "gui_dpi_smoke.py").read_text(encoding="utf-8")
    root_insert = 'ROOT = Path(__file__).resolve().parents[1]'
    app_import = 'from app.ui.theme import INTERACTION_STYLE'
    assert root_insert in source
    assert source.index(root_insert) < source.index(app_import)
    assert 'sys.path.insert(0, str(ROOT))' in source


def test_third_party_license_collector_reads_runtime_requirements():
    names = _requirement_names(ROOT / "requirements.txt")
    assert "PySide6" in names
    assert "pandas" in names
    assert "openpyxl" in names
    assert "PyMuPDF" in names
    assert _safe_filename("access-parser") == "access-parser"


def test_bundle_verifier_accepts_clean_exe_bundle_without_loose_licenses():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "ReportFlow_7.3.1.4.exe").write_bytes(b"MZ")
        internal = root / "_internal"
        internal.mkdir()
        (internal / "python313.dll").write_bytes(b"dll")
        (internal / "PySide6").mkdir()
        for relative in (
            "qpdf/bin/qpdf.exe", "qpdf/bin/qpdf30.dll",
            "qpdf/share/doc/qpdf/manual-html/license.html", "qpdf/LICENSE-APACHE-2.0.txt",
            "poppler/Library/bin/pdfinfo.exe", "poppler/Library/bin/pdffonts.exe",
            "poppler/Library/bin/pdfimages.exe", "poppler/share/poppler/COPYING.gpl2",
        ):
            expected = root / "Tools" / relative
            expected.parent.mkdir(parents=True, exist_ok=True)
            expected.write_bytes(b"test")
        assert verify_bundle(root, "ReportFlow_7.3.1.4.exe") == []


def test_bundle_verifier_rejects_every_extra_root_entry():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        exe = root / "ReportFlow_7.3.1.4.exe"
        exe.write_bytes(b"MZ")
        internal = root / "_internal"
        internal.mkdir()
        (internal / "python313.dll").write_bytes(b"dll")
        (internal / "PySide6").mkdir()
        (root / "unexpected.txt").write_text("x", encoding="utf-8")
        errors = verify_bundle(root, exe.name)
        assert any("unexpected.txt" in error for error in errors)
        (root / "unexpected.txt").unlink()
        (root / "unexpected-folder").mkdir()
        errors = verify_bundle(root, exe.name)
        assert any("unexpected-folder" in error for error in errors)


def test_build_rechecks_bundle_after_exe_self_test_and_protects_data():
    build = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert build.count("tools\\verify_windows_bundle.py") == 2
    self_test = build.index("--self-test")
    second_verify = build.rindex("tools\\verify_windows_bundle.py")
    assert second_verify > self_test
    assert 'if exist "dist\\ReportFlow\\data" (' in build


def test_exe_self_test_runs_before_persistent_crash_log_is_opened():
    main_source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert main_source.index('if "--self-test" in sys.argv:') < main_source.index('crash_path = startup_log_path()')
