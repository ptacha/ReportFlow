"""Runtime and Windows launchers must consistently reject Python other than 3.13."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import main

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('minor', [10, 11, 12, 14, 15])
def test_main_rejects_unsupported_versions_before_any_dependency_install(monkeypatch, tmp_path, minor):
    messages = []
    logs = []
    monkeypatch.setattr(main, 'sys', SimpleNamespace(version_info=(3, minor, 0), version=f'3.{minor}.0'))
    monkeypatch.setattr(main, 'show_fatal_error', messages.append)
    monkeypatch.setattr(main, 'write_startup_error', lambda details: logs.append(details) or tmp_path / 'startup_error.log')
    with pytest.raises(SystemExit) as error:
        main.ensure_supported_python()
    assert error.value.code == 1
    assert logs and messages
    assert 'ausschließlich Python 3.13.x' in messages[0]
    assert f'3.{minor}.0' in messages[0]


@pytest.mark.parametrize('patch', [0, 5, 14, 99])
def test_main_accepts_every_python_313_patch_release(monkeypatch, patch):
    monkeypatch.setattr(main, 'sys', SimpleNamespace(version_info=(3, 13, patch), version=f'3.13.{patch}'))
    main.ensure_supported_python()


def test_version_validation_happens_before_dependencies_or_gui():
    source = (ROOT / 'main.py').read_text(encoding='utf-8')
    main_part = source[source.index('def main() -> int:'):]
    assert main_part.index('ensure_supported_python()') < main_part.index('ensure_source_dependencies()')
    assert main_part.index('ensure_supported_python()') < main_part.index('from PySide6.QtWidgets import QApplication')


@pytest.mark.parametrize('filename', ['build_windows.bat', 'run_source.bat', 'run_tests.bat',
                                      'run_performance_tests.bat', 'run_error_audit.bat'])
def test_bat_interpreters_are_all_checked_for_313(filename):
    contents = (ROOT / filename).read_text(encoding='utf-8')
    assert 'sys.version_info[:2] == (3,13)' in contents
    assert 'for %%V in (3.13)' in contents
    assert 'for %%V in (313)' in contents
    assert 'for %%V in (3.13 3.14)' not in contents
    assert 'for %%V in (3.13 3.12 3.11 3.10 3.14)' not in contents
    assert 'python3.14' not in contents


def test_no_long_typographic_dashes_in_project_application_code():
    for part in ('app', 'main.py', 'tools', 'tests'):
        p = ROOT / part
        files = p.rglob('*.py') if p.is_dir() else [p]
        for file in files:
            content = file.read_text(encoding='utf-8')
            assert '\u2014' not in content, file
            assert '\u2013' not in content, file
