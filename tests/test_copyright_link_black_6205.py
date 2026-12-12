from pathlib import Path


def test_copyright_link_is_explicitly_black():
    source = (Path(__file__).resolve().parents[1] / "app" / "ui" / "main_window.py").read_text(encoding="utf-8")
    assert 'href="reportflow-copyright"' in source
    assert 'color: #000000' in source
    assert 'text-decoration: underline' in source
