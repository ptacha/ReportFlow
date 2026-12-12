from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
SOAK = ROOT / "tools" / "gui_soak_test.py"


def test_soak_script_adds_project_root_before_importing_app():
    """Guard against `ModuleNotFoundError: No module named 'app'` on Windows."""
    source = SOAK.read_text(encoding="utf-8")
    root_assignment = source.index("ROOT = Path(__file__).resolve().parents[1]")
    sys_path_insertion = source.index("sys.path.insert(0, str(ROOT))")
    app_import = source.index("from app.ui.step_chain import StepChainWidget")
    assert root_assignment < sys_path_insertion < app_import
    assert 'gc.enable()' in source
    assert 'gc.collect()' in source


def test_soak_bootstrap_resolves_app_from_unrelated_working_directory(tmp_path):
    """Exercise the file bootstrap without requiring Qt on the build host."""
    code = (
        "import runpy, sys; "
        "runpy.run_path(sys.argv[1], run_name='reportflow_bootstrap_probe'); "
        "from app.paths import AppPaths; "
        "print('APP_IMPORT_OK')"
    )
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    process = subprocess.run(
        [sys.executable, "-c", code, str(SOAK)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    assert "APP_IMPORT_OK" in process.stdout


def test_build_calls_standalone_soak_and_other_app_using_tools_are_bootstrapped():
    build = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    assert r'tools\gui_soak_test.py --cycles 120' in build
    for relative in (
        "tools/gui_dpi_smoke.py",
        "tools/migrate_data_paths.py",
        "tools/performance_check.py",
        "tools/run_release_tests.py",
        "tools/source_archive.py",
    ):
        script = (ROOT / relative).read_text(encoding="utf-8")
        assert "sys.path.insert(0, str(" in script, relative
