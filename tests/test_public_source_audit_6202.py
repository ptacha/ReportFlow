from __future__ import annotations

from pathlib import Path

from tools.audit_public_source import audit

ROOT = Path(__file__).resolve().parents[1]


def test_public_source_contains_no_forbidden_markers_or_versioned_release_comments():
    assert audit(ROOT) == []


def test_public_source_audit_detects_forbidden_marker_and_version_comment(tmp_path):
    marker = "".join(chr(value) for value in (99, 104, 97, 116, 32, 103, 112, 116))
    (tmp_path / "sample.py").write_text(f'# old release 1.2.3.4\nVALUE = "{marker}"\n', encoding="utf-8")
    issues = audit(tmp_path)
    assert len(issues) == 2


def test_public_source_audit_ignores_saved_test_fixtures_but_checks_application(tmp_path):
    marker = "".join(chr(value) for value in (99, 104, 97, 116, 32, 103, 112, 116))
    content = f'# old release 1.2.3.4\nVALUE = "{marker}"\n'
    fixture = tmp_path / ".test-artifacts" / "pytest-default" / "sample.py"
    fixture.parent.mkdir(parents=True)
    fixture.write_text(content, encoding="utf-8")
    application = tmp_path / "app" / "sample.py"
    application.parent.mkdir()
    application.write_text(content, encoding="utf-8")

    issues = audit(tmp_path)

    assert len(issues) == 2
    assert all(issue.startswith(str(application.relative_to(tmp_path)) + ":") for issue in issues)


def test_public_source_audit_allows_agreed_generic_development_notice(tmp_path):
    from app.branding import APP_DEVELOPMENT_NOTICE
    (tmp_path / "sample.py").write_text(
        f'TEXT = {APP_DEVELOPMENT_NOTICE!r}\n',
        encoding="utf-8",
    )
    assert audit(tmp_path) == []


def test_public_source_audit_allows_real_repository_address(tmp_path):
    from app.branding import APP_REPOSITORY_URL

    (tmp_path / "README.md").write_text(
        f"Projekt: {APP_REPOSITORY_URL}\n", encoding="utf-8"
    )
    assert audit(tmp_path) == []
