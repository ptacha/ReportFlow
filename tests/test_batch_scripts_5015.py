from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_all_batch_files_use_windows_crlf_and_have_valid_local_targets():
    bat_files = sorted(ROOT.glob("*.bat"))
    assert bat_files
    label_re = re.compile(r"^:([A-Za-z0-9_]+)\s*$", re.MULTILINE)
    target_re = re.compile(r"\b(?:goto|call)\s+:([A-Za-z0-9_]+)\b", re.IGNORECASE)
    for path in bat_files:
        raw = path.read_bytes()
        assert raw.count(b"\n") == raw.count(b"\r\n"), path.name
        assert not {byte for byte in raw if byte < 32 and byte not in {9, 10, 13}}, path.name
        text = raw.decode("utf-8")
        assert 'cd /d "%~dp0"' in text.lower(), path.name
        assert "setlocal" in text.lower(), path.name
        labels = {match.group(1).lower() for match in label_re.finditer(text)}
        for target in target_re.findall(text):
            if target.lower() != "eof":
                assert target.lower() in labels, (path.name, target)


def test_source_batch_uses_dedicated_venv_and_requirements():
    text = (ROOT / "run_source.bat").read_text(encoding="utf-8")
    assert 'set "SOURCE_VENV=.venv"' in text
    assert '-m venv "%SOURCE_VENV%"' in text
    assert '-r requirements.txt' in text
    assert 'for %%V in (3.13)' in text
    assert 'sys.version_info[:2] == (3,13)' in text
    assert r'set "REQ_STAMP=%SOURCE_VENV%\.reportflow_requirements_%APP_VERSION%.ok"' in text


def test_build_runs_batch_audit_before_packaging():
    text = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert r'tools\audit_batch_files.py' in text
    assert text.index(r'tools\audit_batch_files.py') < text.index('-m PyInstaller')


def test_run_tests_uses_full_pytest_suite_instead_of_unittest_discovery():
    source = (ROOT / "run_tests.bat").read_text(encoding="utf-8")
    assert '"%PYTHON%" tools\\run_release_tests.py -q' in source
    assert '"%PYTHON%" -m pytest -q' not in source
    assert "unittest discover" not in source
    assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD" in source


def test_source_batch_preserves_dependency_install_exit_code_outside_parenthesized_block():
    text = (ROOT / "run_source.bat").read_text(encoding="utf-8")
    assert 'fc /b "%REQ_STAMP%" "requirements.txt" >nul 2>nul\nif not errorlevel 1 goto :dependencies_ready' in text
    assert 'copy /y "requirements.txt" "%REQ_STAMP%" >nul' in text
    assert 'if errorlevel 1 goto :dependency_error' in text
    assert ':dependency_error\nset "DEPENDENCY_ERROR=%ERRORLEVEL%"' in text
    dependency_install = text.index('"%PYTHON%" -m pip install --disable-pip-version-check --only-binary=zxing-cpp -r requirements.txt')
    dependency_label = text.index(':dependency_error')
    assert dependency_install < dependency_label


def test_build_recreates_build_venv_for_each_release():
    text = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    marker = 'if exist "%BUILD_VENV%" ('
    removal = 'rmdir /s /q "%BUILD_VENV%"'
    creation = '-m venv "%BUILD_VENV%"'
    assert marker in text
    assert removal in text
    assert text.index(marker) < text.index(removal) < text.index(creation)
