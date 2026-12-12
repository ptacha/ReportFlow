# Copyright © 2025-2026 Andrey Shpak
# SPDX-License-Identifier: AGPL-3.0-only
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QTextBrowser, QVBoxLayout, QWidget

from app.license_documents import copyright_html
from app.branding import APP_REPOSITORY_URL


class CopyrightDialog(QDialog):
    """Modal fixed-size copyright and license window with embedded legal texts."""

    def __init__(self, app_dir: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app_dir = Path(app_dir)
        self.setObjectName("copyrightDialog")
        self.setWindowTitle("Copyright und Lizenzen")
        self.setModal(True)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setSizeGripEnabled(False)
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, True)

        width, height = 820, 660
        screen = self.screen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(width, max(480, available.width() - 40))
            height = min(height, max(360, available.height() - 40))
        self.setFixedSize(width, height)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(10)

        self.overview = QTextBrowser(self)
        self.overview.setObjectName("copyrightOverview")
        # Один и тот же нейтральный цвет на всех четырех сторонах, в том
        # числе при получении полем фокуса (без системной цветной рамки).
        self.overview.setStyleSheet(
            "QTextBrowser#copyrightOverview, QTextBrowser#copyrightOverview:focus { "
            "border: 1px solid palette(mid); outline: 0; }"
        )
        self.overview.setReadOnly(True)
        self.overview.setOpenExternalLinks(False)
        self.overview.setOpenLinks(False)
        self.overview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
            | Qt.TextInteractionFlag.LinksAccessibleByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        self.overview.document().setDocumentMargin(18.0)
        self.overview.setHtml(copyright_html())
        self.overview.anchorClicked.connect(self._follow_internal_link)
        layout.addWidget(self.overview, 1)

    def _follow_internal_link(self, url: QUrl) -> None:
        # Ein externer Link wird ausschließlich durch einen bewussten Klick
        # geöffnet; ReportFlow selbst stellt keine Netzwerkverbindung her.
        if url.toString() == APP_REPOSITORY_URL:
            QDesktopServices.openUrl(url)
            return
        if url.scheme() or not url.fragment():
            return
        self.overview.scrollToAnchor(url.fragment())
