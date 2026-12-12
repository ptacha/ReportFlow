from __future__ import annotations

from pathlib import Path

from app.branding import APP_VERSION
from tools import run_release_tests as runner


ROOT = Path(__file__).resolve().parents[1]


def test_release_version_6302():
    assert APP_VERSION == "7.5.1.2"


def test_release_test_controller_isolates_gui_files_in_fresh_processes(tmp_path, monkeypatch):
    # Check actual controller behavior instead of requiring a specific subprocess
    # API (subprocess.run vs. subprocess.Popen). Both can launch fresh workers.
    source = (ROOT / "tools" / "run_release_tests.py").read_text(encoding="utf-8")
    assert "_WORKER_NON_GUI" in source
    assert "_WORKER_GUI" in source
    assert "_gui_test_files()" in source
    assert '"PySide6"' in source
    assert '"from app.ui"' in source
    assert "1 non-GUI-Prozess" in source
    assert "getrennte GUI-Dateiprozesse" in source

    gui_files = [ROOT / "tests" / "test_example_gui_1.py",
                 ROOT / "tests" / "test_example_gui_2.py"]
    calls = []

    def capture_worker(arguments, *, label):
        calls.append((list(arguments), label))
        return 0

    monkeypatch.setattr(runner, "_gui_test_files", lambda: gui_files)
    monkeypatch.setattr(runner, "_run_child", capture_worker)
    monkeypatch.setattr(runner, "DIAGNOSTICS_DIR", tmp_path / "logs")
    assert runner._controller(["-q"]) == 0

    assert len(calls) == 3
    non_gui_args, non_gui_label = calls[0]
    assert non_gui_label == "non-GUI-Tests"
    assert non_gui_args[0] == runner._WORKER_NON_GUI
    assert "--ignore=tests/test_example_gui_1.py" in non_gui_args
    assert "--ignore=tests/test_example_gui_2.py" in non_gui_args
    assert calls[1] == ([runner._WORKER_GUI, "tests/test_example_gui_1.py", "-q"],
                        "tests/test_example_gui_1.py")
    assert calls[2] == ([runner._WORKER_GUI, "tests/test_example_gui_2.py", "-q"],
                        "tests/test_example_gui_2.py")


def test_gui_release_worker_disables_cyclic_gc_before_pytest_and_qt_collection():
    source = (ROOT / "tools" / "run_release_tests.py").read_text(encoding="utf-8")
    preload = source.index("openpyxl = _preload_excel()")
    gc_disable = source.index("gc.disable()", preload)
    pytest_import = source.index("    import pytest", gc_disable)
    pytest_run = source.index("pytest.main(args)", pytest_import)
    assert preload < gc_disable < pytest_import < pytest_run
    assert 'gc.collect = lambda *args, **kwargs: 0' in source
    assert 'os.environ["REPORTFLOW_GUI_TEST_WORKER"] = "1"' in source


def test_gui_workers_clean_deferred_qt_widgets_after_each_test():
    source = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert '@pytest.fixture(autouse=True)' in source
    assert 'widget.deleteLater()' in source
    assert 'QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)' in source
    assert 'app.processEvents()' in source


def test_first_openpyxl_import_is_serialized_and_cannot_start_cyclic_gc():
    source = (ROOT / "app" / "excel_compat.py").read_text(encoding="utf-8")
    assert "_IMPORT_LOCK = threading.RLock()" in source
    assert "with _IMPORT_LOCK:" in source
    assert 'loaded = sys.modules.get("openpyxl")' in source
    assert "gc_was_enabled = gc.isenabled()" in source
    assert "gc.disable()" in source
    assert "finally:" in source
    assert "gc.enable()" in source


def test_windows_python_313_and_newer_use_pure_python_xml_for_excel():
    source = (ROOT / "app" / "excel_compat.py").read_text(encoding="utf-8")
    assert 'sys.platform.startswith("win") and sys.version_info >= (3, 13)' in source
    assert 'os.environ["OPENPYXL_LXML"] = "False"' in source


def test_release_build_pins_stable_pytest_and_openpyxl_versions():
    pins = (ROOT / "requirements-build-pins.txt").read_text(encoding="utf-8")
    assert "pytest==8.4.2" in pins
    assert "openpyxl==3.1.5" in pins
    assert "pytest==9.0.2" not in pins


def test_windows_build_has_dedicated_excel_import_stage_before_isolated_gui_tests():
    source = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    excel_stage = source.index('set "BUILD_STAGE=Excel-Import-Pruefung"')
    gui_stage = source.index('set "BUILD_STAGE=Testlauf inklusive GUI"')
    runner = source.index(r'tools\run_release_tests.py -q')
    assert excel_stage < gui_stage < runner
