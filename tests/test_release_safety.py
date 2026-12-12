from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.diagnostics import diagnostic_log_path, log_ignored_exception


ROOT = Path(__file__).resolve().parents[1]


class ReleaseSafetyTests(unittest.TestCase):
    def test_135_application_has_no_silent_broad_exception_pass(self):
        found: list[str] = []
        for path in (ROOT / "app").rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ExceptHandler):
                    continue
                type_name = node.type.id if isinstance(node.type, ast.Name) else ""
                if type_name in {"Exception", "OSError", "IOError", "PermissionError"} and len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    found.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(found, [])

    def test_136_nonfatal_exception_is_written_to_diagnostic_log(self):
        with tempfile.TemporaryDirectory() as temp, patch(
            "app.core.diagnostics.application_log_directory", return_value=Path(temp) / "logs"
        ):
            log_ignored_exception("Release-Test", RuntimeError("diagnostic"))
            content = diagnostic_log_path().read_text(encoding="utf-8")
            self.assertIn("Release-Test", content)
            self.assertIn("RuntimeError: diagnostic", content)

    def test_137_windows_build_runs_tests_audit_and_exe_selftest(self):
        content = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
        self.assertIn('"%PYTHON%" tools\\run_release_tests.py -q', content)
        self.assertNotIn('"%PYTHON%" -m pytest -q', content)
        self.assertIn('set "BUILD_STAGE=Excel-Import-Pruefung"', content)
        self.assertIn('preload_openpyxl', content)
        self.assertNotIn("unittest discover", content)
        self.assertIn("tools\\audit_exceptions.py", content)
        self.assertIn("REPORTFLOW_REQUIRE_GUI_TESTS=1", content)
        self.assertIn("QT_QPA_PLATFORM=offscreen", content)
        self.assertIn('set "TEST_ERROR=%ERRORLEVEL%"', content)
        self.assertIn('if "%TEST_ERROR%"=="0" goto :tests_passed', content)
        self.assertIn('set "BUILD_ERROR=%TEST_ERROR%"', content)
        self.assertIn('if defined BUILD_ERROR goto :error_saved', content)
        self.assertIn("--self-test", content)
        self.assertIn("Build, Tests, DPI-Pruefung, Bundle-Pruefung und EXE-Self-Test abgeschlossen", content)
        self.assertIn(r'tools\gui_dpi_smoke.py', content)
        self.assertIn(r'tools\verify_windows_bundle.py "dist\ReportFlow" --exe "%EXE_NAME%"', content)

    def test_138_performance_check_has_bounded_default_workload(self):
        content = (ROOT / "tools" / "performance_check.py").read_text(encoding="utf-8")
        self.assertIn('REPORTFLOW_PERF_FILES", "100"', content)
        self.assertIn('REPORTFLOW_PERF_ROWS", "100000"', content)
        self.assertIn('REPORTFLOW_PERF_COLUMNS", "50"', content)
        self.assertIn("_process_peak_mib", content)

    def test_152_startup_screen_is_not_part_of_normal_startup(self):
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("StartupCheckDialog", main)
        self.assertNotIn("startup_dialog.run_checks()", main)
        self.assertNotIn("if not startup_summary.success", main)

    def test_153_startup_screen_module_is_removed(self):
        self.assertFalse((ROOT / "app" / "ui" / "startup_screen.py").exists())


if __name__ == "__main__":
    unittest.main()
