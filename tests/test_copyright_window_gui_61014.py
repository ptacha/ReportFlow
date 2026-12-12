from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def qt_app():
    pytest.importorskip("PySide6", reason="PySide6 is required for actual copyright-window widget tests")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-copyright-test"])
    yield app
    for window in app.topLevelWidgets():
        window.close()
    app.processEvents()


def _dialog(root):
    from app.ui.copyright_dialog import CopyrightDialog
    return CopyrightDialog(root)


def test_copyright_window_is_modal_fixed_selectable_and_padded(qt_app):
    from PySide6.QtCore import Qt
    from app.branding import APP_VERSION
    dlg = _dialog(ROOT)
    dlg.show()
    qt_app.processEvents()
    assert dlg.windowTitle() == "Copyright und Lizenzen"
    assert dlg.isModal()
    assert dlg.minimumSize() == dlg.maximumSize()
    assert not dlg.isSizeGripEnabled()
    assert dlg.overview.isReadOnly()
    assert not dlg.overview.openLinks()
    assert not dlg.overview.openExternalLinks()
    assert dlg.overview.document().documentMargin() == 18.0
    assert dlg.overview.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard
    plain = dlg.overview.toPlainText()
    assert APP_VERSION in plain
    assert "Andrey Shpak" in plain
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in plain


def test_dialog_has_no_close_button_and_uses_window_cross(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialogButtonBox

    dlg = _dialog(ROOT)
    assert not hasattr(dlg, "close_button")
    assert dlg.findChild(QDialogButtonBox) is None
    assert dlg.windowFlags() & Qt.WindowType.WindowCloseButtonHint
    assert not hasattr(dlg, "license_button")
    assert not hasattr(dlg, "third_party_button")
    dlg.show()
    qt_app.processEvents()
    dlg.close()
    assert not dlg.isVisible()


def test_copyright_browser_has_neutral_border_on_every_side_in_focus(qt_app):
    dlg = _dialog(ROOT)
    css = dlg.overview.styleSheet()
    assert 'QTextBrowser#copyrightOverview:focus' in css
    assert 'border: 1px solid palette(mid)' in css
    assert 'outline: 0' in css


def test_internal_anchor_navigation_does_not_open_external_url(qt_app):
    from PySide6.QtCore import QUrl
    dlg = _dialog(ROOT)
    dlg.show()
    qt_app.processEvents()
    dlg._follow_internal_link(QUrl("#reportflow-agplv3"))
    dlg._follow_internal_link(QUrl("https://example.invalid/#x"))
    assert dlg.isVisible()


def test_escape_closes_without_destroying_reusable_dialog(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    dlg = _dialog(ROOT)
    dlg.show()
    qt_app.processEvents()
    QTest.keyClick(dlg, Qt.Key.Key_Escape)
    assert not dlg.isVisible()
    dlg.show()
    qt_app.processEvents()
    assert dlg.isVisible()


def test_versionshinweise_is_visible_as_russian_entries_in_copyright_browser(qt_app):
    dlg = _dialog(ROOT)
    plain = dlg.overview.toPlainText()
    assert "Versionshinweise" in plain
    assert "Beschreibung der Änderungen" not in plain
    assert "Середина 2025 года. Внутренняя разработка." in plain
    assert "Переименование FileFlow в IM ReportFlow." in plain
    assert "Переименование IM ReportFlow в ReportFlow." in plain
    assert "Первый официальный выпуск ReportFlow." in plain
    assert "Завершение основного этапа разработки ReportFlow." in plain
    # Проверяем актуальный список версий, а не устаревающий диапазон.
    from app.version_history import VERSION_HISTORY_ROWS
    for version, _description in VERSION_HISTORY_ROWS:
        assert version.replace("**", "") in plain
    assert "7.1.0.2-7.1.0.6" in plain
    assert "7.2.0.2 Core" in plain
    assert "7.3.1.3 Signatur" in plain
    assert "7.3.1.4" in plain
    assert "7.2.0.1 - по актуальную версию" not in plain
    assert "Введение задачи аудита данных с проверкой значений колонок по настраиваемым условиям" in plain
    assert "7.1.0.2 - по актуальную версию" not in plain
