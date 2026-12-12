from __future__ import annotations

import unittest
from pathlib import Path

from app.branding import APP_EXECUTABLE_NAME, APP_VERSION


ROOT = Path(__file__).resolve().parents[1]


class WindowsBuildTests(unittest.TestCase):
    def test_public_executable_name_is_versioned(self):
        self.assertEqual(APP_EXECUTABLE_NAME, f"ReportFlow_{APP_VERSION}")

    def test_build_uses_dedicated_environment_and_versioned_exe(self):
        content = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
        self.assertIn('set "BUILD_VENV=.venv_build"', content)
        self.assertIn('py -3.13', content)
        self.assertIn('for %%V in (3.13)', content)
        self.assertNotIn('for %%V in (3.13 3.14)', content)
        self.assertIn('sys.version_info[:2] == (3,13)', content)
        self.assertNotIn('3.12 3.11 3.10 3.14', content)
        self.assertIn('set "EXE_NAME=ReportFlow_%APP_VERSION%.exe"', content)
        self.assertIn('set "VERSION_FILE=%TEMP%\\reportflow_build_version_', content)
        self.assertIn('set /p "APP_VERSION=" < "%VERSION_FILE%"', content)
        self.assertNotIn('for /f "usebackq delims=" %%V in (`"%PYTHON%" -c "from app.branding import APP_VERSION', content)
        self.assertIn('--name "ReportFlow"', content)
        self.assertIn('ren "dist\\ReportFlow\\ReportFlow.exe" "%EXE_NAME%"', content)
        self.assertIn('dist\\ReportFlow\\%EXE_NAME%', content)
        self.assertNotIn('for %%F in (LICENSE README.md)', content)
        self.assertIn(r'tools\embed_third_party_licenses.py', content)
        self.assertIn('--hidden-import reportflow_embedded_third_party_licenses', content)
        self.assertNotIn(r'dist\ReportFlow\licenses', content)
        self.assertNotIn(r'dist\ReportFlow\LICENSE', content)
        self.assertNotIn(r'dist\ReportFlow\NOTICE', content)


if __name__ == "__main__":
    unittest.main()
