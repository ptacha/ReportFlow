"""Repository URL is visible in the program and external navigation is explicit."""
from __future__ import annotations

from pathlib import Path

from app.branding import APP_LICENSE_ID, APP_REPOSITORY_URL, APP_VERSION
from app.license_documents import copyright_html


def test_source_link_is_in_copyright_html_without_automatic_navigation():
    assert APP_VERSION == "7.5.1.2"
    assert APP_LICENSE_ID == "AGPL-3.0-only"
    assert APP_REPOSITORY_URL == "https://github.com/ptacha/ReportFlow"
    html = copyright_html()
    assert f'<a href="{APP_REPOSITORY_URL}">{APP_REPOSITORY_URL}</a>' in html
    dialog_source = Path("app/ui/copyright_dialog.py").read_text(encoding="utf-8")
    assert "QDesktopServices.openUrl(url)" in dialog_source
    assert "url.toString() == APP_REPOSITORY_URL" in dialog_source
    assert "setOpenExternalLinks(False)" in dialog_source


def test_repository_license_and_contribution_documents_exist():
    for relative in ("LICENSE", "NOTICE", "README.md"):
        assert Path(relative).is_file(), relative
    # The downloadable source archive contains README, but not repository-only
    # GitHub metadata. A full checkout keeps its complete contribution files.
    if Path(".github").is_dir():
        for relative in ("README.md", "SECURITY.md", "CONTRIBUTING.md", ".gitignore", ".github/workflows/source-checks.yml"):
            assert Path(relative).is_file(), relative


def test_readme_has_github_markdown_links_and_exact_development_notice():
    from app.branding import APP_DEVELOPMENT_NOTICE

    if Path("README.md").exists():
        readme = Path("README.md").read_text(encoding="utf-8")
        assert "[Alle Versionen und ZIP-Dateien](https://github.com/ptacha/ReportFlow/releases)" in readme
        assert "[GNU AGPLv3](LICENSE)" in readme
        assert APP_DEVELOPMENT_NOTICE in readme
    else:
        # The notice remains embedded in the app even without a README.
        assert APP_DEVELOPMENT_NOTICE in copyright_html()
