from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

from app.branding import (
    APP_COPYRIGHT_NOTICE,
    APP_DEVELOPER,
    APP_EXECUTABLE_NAME,
    APP_NAME,
    APP_TAGLINE,
    APP_VERSION,
    APP_RELEASE_STAGE,
    APP_WINDOW_TITLE,
)
from tools import windows_version_info as version_info


ROOT = Path(__file__).resolve().parents[1]


def test_release_description_is_exactly_the_existing_app_heading() -> None:
    assert APP_VERSION == "7.5.1.1"
    assert APP_RELEASE_STAGE == "OCR"
    assert APP_WINDOW_TITLE == f"{APP_NAME}: {APP_TAGLINE} [Version {APP_VERSION} OCR]"
    properties = version_info.expected_properties()
    assert properties == {
        "CompanyName": APP_DEVELOPER,
        "FileDescription": APP_TAGLINE,
        "FileVersion": APP_VERSION,
        "InternalName": APP_NAME,
        "LegalCopyright": APP_COPYRIGHT_NOTICE,
        "OriginalFilename": f"{APP_EXECUTABLE_NAME}.exe",
        "ProductName": APP_NAME,
        "ProductVersion": APP_VERSION,
        "Comments": "OCR",
    }


def test_windows_version_resource_is_valid_python_expression_and_uses_german_unicode(tmp_path: Path) -> None:
    path = version_info.generate(tmp_path / "reportflow_version_info.txt")
    source = path.read_text(encoding="utf-8")
    assert source == version_info.version_info_source()
    ast.parse(source, mode="eval")
    assert "VSVersionInfo(" in source
    assert "FixedFileInfo(" in source
    assert f"filevers={version_info.version_parts()}" in source
    assert f"prodvers={version_info.version_parts()}" in source
    assert "StringTable(" in source
    assert repr(version_info.STRING_TABLE_ID) in source
    assert "VarStruct('Translation', [1031, 1200])" in source
    for key, value in version_info.expected_properties().items():
        assert f"StringStruct({key!r}, {value!r})" in source


def test_windows_build_generates_embeds_and_verifies_resource_before_exe_smoke() -> None:
    build = (ROOT / "build_windows.bat").read_text(encoding="utf-8")
    generation = 'tools\\windows_version_info.py generate "_license_embed\\reportflow_version_info.txt"'
    argument = '--version-file "_license_embed\\reportflow_version_info.txt"'
    verification = 'tools\\windows_version_info.py verify "dist\\ReportFlow\\%EXE_NAME%"'
    assert generation in build
    assert argument in build
    assert verification in build
    assert build.index('set "BUILD_STAGE=Lizenz-Einbettung"') < build.index(generation)
    assert build.index(generation) < build.index(argument)
    assert build.index(argument) < build.index('ren "dist\\ReportFlow\\ReportFlow.exe" "%EXE_NAME%"')
    assert build.index('ren "dist\\ReportFlow\\ReportFlow.exe" "%EXE_NAME%"') < build.index(verification)
    assert build.index(verification) < build.index('set "BUILD_STAGE=EXE-Self-Test"')
    assert '"%PYTHON%" tools\\verify_windows_bundle.py' in build
    assert not (ROOT / "tools" / "windows_version_info.txt").exists()


def test_version_check_rejects_wrong_resource_fields() -> None:
    properties = version_info.expected_properties()
    with patch.object(version_info, "read_windows_properties", return_value=(version_info.version_parts(), dict(properties))):
        assert version_info.verify("arbitrary.exe") == []

    invalid = dict(properties)
    invalid["FileDescription"] = "Other description"
    with patch.object(version_info, "read_windows_properties", return_value=((7, 0, 0, 7), invalid)):
        issues = version_info.verify("arbitrary.exe")
    assert any("Numerische EXE-Version" in issue for issue in issues)
    assert any("FileDescription" in issue for issue in issues)


def test_windows_version_components_are_restricted_to_four_16_bit_numbers() -> None:
    assert version_info.version_parts() == tuple(int(part) for part in APP_VERSION.split("."))
    with patch.object(version_info, "APP_VERSION", "7.0.0"):
        try:
            version_info.version_parts()
        except ValueError:
            pass
        else:
            raise AssertionError("Unvollstaendige Windows-Dateiversion akzeptiert")
    with patch.object(version_info, "APP_VERSION", "7.0.0.65536"):
        try:
            version_info.version_parts()
        except ValueError:
            pass
        else:
            raise AssertionError("Zu grosse Windows-Dateiversion akzeptiert")
