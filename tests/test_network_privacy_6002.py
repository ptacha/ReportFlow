from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.mdb_reader import (
    MDBAlternativeReaderUnavailable,
    MICROSOFT_ACCESS_RUNTIME_SUPPORT_URL,
    _access_odbc_driver,
)


ROOT = Path(__file__).resolve().parents[1]
NETWORK_MODULE_ROOTS = {
    "aiohttp",
    "ftplib",
    "http",
    "paramiko",
    "requests",
    "smtplib",
    "socket",
    "urllib",
    "webbrowser",
    "websocket",
}


def _runtime_python_files() -> list[Path]:
    return [ROOT / "main.py", *(ROOT / "app").rglob("*.py")]


def test_removed_mdb_downloader_stays_removed():
    old_module = "mdb_" + "startup"
    old_host = "officeapps" + ".live.com"
    old_product = "Access" + "RuntimeRetail"
    assert not (ROOT / "app" / f"{old_module}.py").exists()
    paths = [ROOT / "main.py", *ROOT.glob("*.bat"), *(ROOT / "app").rglob("*")]
    for path in paths:
        if not path.is_file() or path.suffix.lower() not in {".py", ".bat", ".ps1", ".txt"}:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        assert old_module not in content
        assert old_host not in content
        assert old_product not in content


def test_runtime_has_no_direct_internet_client_imports():
    found: list[str] = []
    for path in _runtime_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    if root in NETWORK_MODULE_ROOTS:
                        found.append(f"{path.relative_to(ROOT)}:{node.lineno}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                if root in NETWORK_MODULE_ROOTS:
                    found.append(f"{path.relative_to(ROOT)}:{node.lineno}:{node.module}")
    assert found == []


def test_runtime_has_no_telemetry_or_forbidden_service_markers():
    marker_codes = (
        (99, 104, 97, 116, 32, 103, 112, 116),
        (111, 112, 101, 110, 97, 105),
        (97, 110, 116, 104, 114, 111, 112, 105, 99),
        (99, 114, 97, 115, 104, 108, 121, 116, 105, 99, 115),
        (115, 101, 110, 116, 114, 121, 95, 115, 100, 107),
        (116, 101, 108, 101, 109, 101, 116, 114, 121),
    )
    markers = tuple("".join(chr(value) for value in codes) for codes in marker_codes)
    found: list[str] = []
    for path in _runtime_python_files():
        content = path.read_text(encoding="utf-8", errors="ignore").casefold()
        for marker in markers:
            if marker in content:
                found.append(f"{path.relative_to(ROOT)}:{marker}")
    assert found == []


def test_missing_access_driver_points_to_official_microsoft_runtime_without_auto_download():
    class FakePyodbc:
        @staticmethod
        def drivers():
            return []

    with pytest.raises(MDBAlternativeReaderUnavailable) as captured:
        _access_odbc_driver(FakePyodbc())

    message = str(captured.value)
    assert "Microsoft 365 Access Runtime" in message
    assert MICROSOFT_ACCESS_RUNTIME_SUPPORT_URL in message
    assert "ReportFlow lädt oder installiert diese Komponente nicht selbst" in message
    assert MICROSOFT_ACCESS_RUNTIME_SUPPORT_URL.startswith("https://support.microsoft.com/")


def test_runtime_contains_no_network_download_command_markers():
    markers = (
        "invoke-webrequest",
        "start-bitstransfer",
        "bitsadmin",
        "curl.exe",
        "wget.exe",
        "urlopen(",
        "urlretrieve(",
        "qnetworkaccessmanager",
        "winhttp",
    )
    allowed_url = MICROSOFT_ACCESS_RUNTIME_SUPPORT_URL.casefold()
    found: list[str] = []
    for path in [ROOT / "main.py", *(ROOT / "app").rglob("*")]:
        if not path.is_file() or path.suffix.lower() not in {".py", ".ps1", ".bat"}:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore").casefold()
        scrubbed = content.replace(allowed_url, "")
        for marker in markers:
            if marker in scrubbed:
                found.append(f"{path.relative_to(ROOT)}:{marker}")
    assert found == []
