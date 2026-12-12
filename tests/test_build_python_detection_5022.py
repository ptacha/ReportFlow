from __future__ import annotations

from pathlib import Path

from app.branding import APP_VERSION


ROOT = Path(__file__).resolve().parents[1]


def test_release_version_5022():
    assert APP_VERSION == "7.5.1.1"


def test_windows_build_accepts_only_python_313_from_launcher_path_and_custom_location():
    source = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert "for %%V in (3.13)" in source
    assert "for %%V in (3.13 3.14)" not in source
    assert "where python 2^>nul" in source
    assert "for %%N in (python3.13)" in source
    assert "python3.14" not in source
    assert "REPORTFLOW_BUILD_PYTHON" in source
    assert "REPORTFLOW_PYTHON313" in source
    assert "%SystemDrive%\\Python%%V\\python.exe" in source
    assert "sys.version_info[:2] == (3,13)" in source
    assert source.index("for %%V in (3.13)") < source.index("where python 2^>nul")


def test_windows_build_does_not_require_a_specific_patch_release():
    source = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert "3.13.14" not in source
    assert "3.14.0" not in source
    assert "sys.version_info[:2] == (3,13)" in source


def test_windows_build_reports_the_failing_stage():
    source = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert 'set "BUILD_STAGE=PyInstaller"' in source
    assert 'echo Schritt: %BUILD_STAGE%' in source
    assert 'if "%TEST_ERROR%"=="0" goto :tests_passed' in source
    assert 'set "BUILD_ERROR=%TEST_ERROR%"' in source
    assert 'if defined BUILD_ERROR goto :error_saved' in source
    assert 'if not "%TEST_ERROR%"=="0" exit /b %TEST_ERROR%' not in source


def test_batch_audit_rejects_duplicate_labels():
    source = (ROOT / "tools" / "audit_batch_files.py").read_text(encoding="utf-8")
    assert "duplicate_labels" in source
    assert "ist mehrfach definiert" in source
