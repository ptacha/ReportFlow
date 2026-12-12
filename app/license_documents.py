# Copyright © 2025-2026 Andrey Shpak
# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

from html import escape

from .branding import APP_COPYRIGHT_SECTIONS, APP_NAME, APP_RELEASE_DATE, APP_REPOSITORY_URL, APP_VERSION
from .embedded_project_licenses import PROJECT_LICENSES
from .version_history import VERSION_HISTORY_ROWS, VERSION_HISTORY_TITLE

try:
    from reportflow_embedded_third_party_licenses import THIRD_PARTY_LICENSES
except ImportError:
    THIRD_PARTY_LICENSES: dict[str, str] = {}


def _anchor(value: str) -> str:
    result = []
    for char in value.lower():
        if char.isalnum():
            result.append(char)
        elif not result or result[-1] != "-":
            result.append("-")
    return "".join(result).strip("-") or "section"


def _pre(text: str) -> str:
    return '<pre style="white-space: pre-wrap; font-family: monospace">' + escape(text) + "</pre>"


def _version_cell_html(value: str) -> str:
    """Render only literal text and author-supplied **bold** markers."""
    fragments = value.split("**")
    return "".join(
        f"<b>{escape(fragment)}</b>" if index % 2 else escape(fragment)
        for index, fragment in enumerate(fragments)
    )


def _version_history_html() -> str:
    cells = []
    for version, description in VERSION_HISTORY_ROWS:
        cells.append(
            "<tr>"
            f'<td valign="top" width="22%">{_version_cell_html(version)}</td>'
            f'<td valign="top">{_version_cell_html(description)}</td>'
            "</tr>"
        )
    return (
        '<hr><a name="versionshinweise"></a>'
        f'<h2>{escape(VERSION_HISTORY_TITLE)}</h2>'
        '<p><a href="#top">Zurück zum Inhalt</a></p>'
        '<p style="margin: 0">&nbsp;</p>'
        '<table border="0" cellspacing="0" cellpadding="5" width="100%">'
        + "".join(cells)
        + '</table>'
    )


def copyright_html() -> str:
    """Build one self-contained legal document with internal navigation only."""
    project_items = list(PROJECT_LICENSES.items())
    third_party_items = sorted(THIRD_PARTY_LICENSES.items(), key=lambda item: item[0].casefold())

    toc = [
        '<p><b>Inhalt</b></p>',
        '<ul>',
        '<li><a href="#overview">Copyright und Hinweise</a></li>',
        '<li><a href="#versionshinweise">Versionshinweise</a></li>',
    ]
    for label, _ in project_items:
        toc.append(f'<li><a href="#{_anchor(label)}">{escape(label)}</a></li>')
    toc.append('<li><a href="#third-party">Drittanbieter-Lizenzen</a></li>')
    toc.append('</ul>')

    sections = ['<a name="overview"></a>']
    for title, text in APP_COPYRIGHT_SECTIONS:
        body = "<br>".join(escape(line) for line in text.split("\n"))
        if title == "Quellcode und Projektseite":
            # Nur der fest hinterlegte Projektlink darf HTML-Navigation auslösen.
            address = escape(APP_REPOSITORY_URL, quote=True)
            body = f'<a href="{address}">{address}</a>'
        sections.append(f"<h3>{escape(title)}</h3><p>{body}</p>")

    project_html = []
    for label, text in project_items:
        anchor = _anchor(label)
        project_html.extend((
            f'<hr><a name="{anchor}"></a><h2>{escape(label)}</h2>',
            '<p><a href="#top">Zurück zum Inhalt</a></p>',
            _pre(text),
        ))

    third_party_html = ['<hr><a name="third-party"></a><h2>Drittanbieter-Lizenzen</h2>']
    if third_party_items:
        third_party_html.append('<p><a href="#top">Zurück zum Inhalt</a></p><ul>')
        for label, _ in third_party_items:
            third_party_html.append(f'<li><a href="#{_anchor("third-" + label)}">{escape(label)}</a></li>')
        third_party_html.append('</ul>')
        for label, text in third_party_items:
            anchor = _anchor("third-" + label)
            third_party_html.extend((
                f'<hr><a name="{anchor}"></a><h3>{escape(label)}</h3>',
                '<p><a href="#third-party">Zurück zu den Drittanbieter-Lizenzen</a></p>',
                _pre(text),
            ))
    else:
        third_party_html.append(
            '<p>Beim Start aus dem Quellcode sind die Drittanbieter-Lizenztexte nicht in '
            'dieses Entwicklungsartefakt eingebettet. Die Windows-Release-Buildroutine '
            'bettet die Lizenztexte der tatsächlich ausgelieferten Laufzeitabhängigkeiten '
            'direkt in die Anwendung ein</p>'
        )

    version = escape(f"Version {APP_VERSION} vom {APP_RELEASE_DATE}")
    return (
        '<html><head><meta charset="utf-8"></head>'
        '<body style="margin: 0">'
        '<a name="top"></a>'
        f'<h2>{escape(APP_NAME)}</h2><p>{version}</p>'
        + "".join(toc)
        + "".join(sections)
        + _version_history_html()
        + "".join(project_html)
        + "".join(third_party_html)
        + '</body></html>'
    )
