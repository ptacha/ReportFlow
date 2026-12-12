import json
import os
from pathlib import Path
import subprocess

import pytest

from app import ocr_backends
from app.ocr_backends import OcrImage


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell is required")


def test_windows_ocr_language_candidates_prefer_german_then_english():
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = """
        $ErrorActionPreference = 'Stop'
        $helper = (Get-Item -LiteralPath 'native_ocr.ps1').FullName
        $ast = [System.Management.Automation.Language.Parser]::ParseFile($helper, [ref]$null, [ref]$null)
        $selector = $ast.Find({param($node)
            $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq 'Get-OcrLanguageCandidates'
        }, $false)
        . ([scriptblock]::Create($selector.Extent.Text))
        $profiles = 'en-GB', 'fr-FR', 'de-AT', 'en-US', 'de-DE', 'ru-RU', 'de-CH' | ForEach-Object {
            [pscustomobject]@{ LanguageTag = $_ }
        }
        Get-OcrLanguageCandidates $profiles | ForEach-Object { $_.LanguageTag }
    """
    result = subprocess.run(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        cwd=ocr_backends._WINDOWS_HELPER.parent, capture_output=True, check=True, text=True, timeout=15,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    assert result.stdout.splitlines() == ["de-DE", "de-AT", "de-CH", "en-US", "en-GB"]


def test_windows_ocr_reports_the_language_selected_for_the_batch(tmp_path, monkeypatch):
    requests = []
    packets = iter((
        {"ok": True, "language": "de-DE", "maxSide": 2600, "pages": []},
        {"ok": True, "language": "en-GB", "maxSide": 2600, "pages": [
            {"lines": [{"text": "Invoice", "box": [1, 2, 3, 4]}], "textAngle": 0},
            {"error": "unreadable image"},
        ]},
    ))

    def run(args, _seconds, _check):
        requests.append(json.loads(Path(args[-1]).read_text(encoding="utf-8")))
        return json.dumps(next(packets)).encode()

    monkeypatch.setattr(ocr_backends, "_run_ocr", run)
    backend = ocr_backends._WindowsOcr(tmp_path, lambda: None, word_positions=False)
    images = [OcrImage(tmp_path / name, 150) for name in ("page.png", "unreadable.png")]
    recognized, unreadable = backend.recognize(images, orientation=True)

    assert all("language" not in request for request in requests)
    assert requests[1]["wordPositions"] is True and requests[1]["textAngle"] is True
    assert recognized.language == unreadable.language == "en-GB"
    assert recognized.lines[0].text == "Invoice" and recognized.text_angle == 0
    assert unreadable.status == "Fehler"
