"""The codec selected in both CSV editors reaches preview and saved scenarios."""
from __future__ import annotations

import codecs
import copy
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QScrollArea, QVBoxLayout, QWidget

from app.qt_callback_guard import capture_qt_callback_exceptions
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import CSV_IMPORT_ENCODING_ITEMS, ENCODING_ITEMS, SettingsGridLayout, SettingsPage, WrappedRadioChoice


TEXT = 'ID;Name;Text\r\n0001;Grüße;Москва 中😀\r\n0002;Köln;Ende\r\n'
CODECS = ("utf-16", "utf-16-le", "utf-16-be")
COMPACT_ENCODING_LABELS = [
    "UTF-8 BOM", "UTF-8", "CP1252", "CP1251", "Latin-1", "UTF-16 BOM", "UTF-16 LE", "UTF-16 BE",
]


def wait_for_csv(page, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QTest.qWait(10)
        if (not page._csv_structure_token and not page._csv_structure_debounce.isActive()
                and not page._csv_structure_controller._jobs):
            return
    pytest.fail("CSV child did not finish: " + page.widgets["csv_structure_status"].text())


def encoded(text, endian):
    bom = codecs.BOM_UTF16_LE if endian == "le" else codecs.BOM_UTF16_BE
    return bom + text.encode("utf-16-" + endian)


@pytest.fixture(scope="module")
def application():
    app = QApplication.instance() or QApplication(["csv-utf16-editors"])
    font_id = -1
    # The default face can still resolve after an earlier test removes another
    # application font. That says nothing about the Segoe UI face measured here.
    # Register the actual Windows UI font for this module's complete lifetime.
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/segoeui.ttf"
    if os.name == "nt":
        assert font_path.is_file(), "Windows layout checks require the installed Segoe UI font"
    if font_path.is_file():
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        assert font_id >= 0, "Qt could not register the actual Windows UI font"
    try:
        if font_id >= 0:
            assert "Segoe UI" in QFontDatabase.applicationFontFamilies(font_id)
            font = QFont("Segoe UI", 10)
            assert QFontInfo(font).family() == "Segoe UI"
            metrics = QFontMetrics(font)
            assert metrics.inFontUcs4(ord("W")) and metrics.inFontUcs4(ord("i"))
            assert metrics.horizontalAdvance("WWW") > metrics.horizontalAdvance("iii")
        yield app
    finally:
        if font_id >= 0:
            QFontDatabase.removeApplicationFont(font_id)


@pytest.fixture
def pages(application):
    app = application
    created = []
    with capture_qt_callback_exceptions() as errors:
        def make(kind, **overrides):
            settings = copy.deepcopy(STEP_TEMPLATES[kind])
            settings.update(overrides)
            page = SettingsPage(kind, settings)
            created.append(page)
            return page
        yield app, make
        for page in created:
            page.close()
            page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
    assert not errors


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
@pytest.mark.parametrize("endian", ["le", "be"])
@pytest.mark.parametrize("generic", [True, False])
def test_utf16_choice_survives_preview_save_and_reopen(pages, tmp_path, kind, endian, generic):
    app, make = pages
    codec = "utf-16" if generic else "utf-16-" + endian
    source = tmp_path / "unicode.csv"
    source.write_bytes(encoded(TEXT, endian))
    page = make(kind, csv_format_mode="manual", encoding=codec)
    choice = page.widgets["encoding"]
    assert all(choice.findData(value) >= 0 for value in CODECS)
    assert choice.isEnabled()
    key = "file" if kind == "csv_load" else "source_directory"
    page.widgets[key].setText(str(source if kind == "csv_load" else tmp_path))
    page._refresh_structure_automatically()
    wait_for_csv(page)
    assert page._csv_structure_panel.state == "ok", page.widgets["csv_structure_status"].text()
    assert page.structure_ready()
    assert page._discovered_columns == ["ID", "Name", "Text"]
    columns, _effective, delimiter, frame = page._read_csv_preview_columns(source)
    assert columns == ["ID", "Name", "Text"]
    assert delimiter == ";"
    assert frame["ID"].tolist() == ["0001", "0002"]
    assert frame["Name"].tolist() == ["Grüße", "Köln"]
    assert frame["Text"].iloc[0] == "Москва 中😀"
    assert "\ufeff" not in frame.to_string()
    saved = page.value()
    assert saved["encoding"] == codec
    reopened = make(kind, **saved)
    assert reopened.widgets["encoding"].currentData() == codec
    assert reopened._read_csv_preview_columns(source)[3].equals(frame)
    app.processEvents()


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_ambiguous_utf16_auto_can_be_resolved_with_manual_bom_choice(pages, tmp_path, kind):
    app, make = pages
    source = tmp_path / "text_headers.csv"
    source.write_bytes(encoded("RegionA;RegionB\nBerlin;Bonn\nKöln;Bremen\n", "le"))
    page = make(kind)
    key = "file" if kind == "csv_load" else "source_directory"
    page.widgets[key].setText(str(source if kind == "csv_load" else tmp_path))
    page._refresh_structure_automatically()
    wait_for_csv(page)
    assert not page.structure_ready()
    assert page._csv_structure_panel.state == "error"
    assert "Kopfzeile" in page.widgets["csv_structure_status"].text()
    page.widgets["csv_format_mode"].setCurrentIndex(1)
    choice = page.widgets["encoding"]
    choice._buttons[choice.findData("utf-16")].click()
    wait_for_csv(page)
    assert page.structure_ready(), page.widgets["csv_structure_status"].text()
    assert page._discovered_columns == ["RegionA", "RegionB"]
    assert page.value()["encoding"] == "utf-16"


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_wrong_utf8_choice_explains_detected_bom_and_encoding_change_reloads(pages, tmp_path, kind):
    _app, make = pages
    source = tmp_path / "little_endian.csv"
    source.write_bytes(encoded(TEXT, "le"))
    page = make(kind, csv_format_mode="manual", encoding="utf-8-sig")
    with pytest.raises(UnicodeDecodeError, match="BOM-Konflikt:.*UTF-16 LE mit BOM"):
        page._decode_csv_preview(source)
    choice = page.widgets["encoding"]
    choice.setCurrentIndex(choice.findData("utf-16-le"))
    assert page._decode_csv_preview(source)[0] == TEXT


@pytest.mark.parametrize("alias,expected", [("UTF_16_LE_BOM", "utf-16-le"), ("utf16-be", "utf-16-be")])
@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_saved_unicode_alias_does_not_fall_back_to_utf8(pages, kind, alias, expected):
    _app, make = pages
    page = make(kind, csv_format_mode="manual", encoding=alias)
    assert page.widgets["encoding"].currentData() == expected
    assert page.value()["encoding"] == expected


@pytest.mark.parametrize("endian", ["le", "be"])
def test_preview_sample_defers_utf16_surrogate_only_at_bounded_tail(pages, tmp_path, endian):
    _app, make = pages
    source = tmp_path / "large_unicode.csv"
    limit = 2 * 1024 * 1024
    prefix = "ID;Text\n1;"
    fill = (limit - 2) // 2 - len(prefix) - 1
    source.write_bytes(encoded(prefix + "A" * fill + "😀\n", endian))
    with pytest.raises(UnicodeDecodeError):
        source.read_bytes()[:limit].decode("utf-16")
    page = make("csv_load", csv_format_mode="manual", encoding="utf-16-" + endian)
    text, effective, detected = page._decode_csv_preview(source)
    assert effective == "utf-16"
    assert detected is None
    assert text == prefix + "A" * fill


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
@pytest.mark.parametrize("font_size", [9, 10, 12])
def test_all_encoding_radios_fit_a_960_pixel_editor(pages, kind, font_size):
    app, make = pages
    original_font = app.font()
    app.setFont(QFont("Segoe UI", font_size))
    dialog = QDialog()
    dialog.resize(960, 720)
    layout = QVBoxLayout(dialog)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    layout.addWidget(scroll)
    page = make(kind, csv_format_mode="manual")
    scroll.setWidget(page)
    try:
        dialog.show()
        QTest.qWait(30)
        app.processEvents()
        choice = page.widgets["encoding"]
        assert isinstance(choice, WrappedRadioChoice)
        assert choice.count() == len(CSV_IMPORT_ENCODING_ITEMS) == len(ENCODING_ITEMS) == 8
        assert [button.text() for button in choice._buttons] == COMPACT_ENCODING_LABELS
        assert [data for _label, data in CSV_IMPORT_ENCODING_ITEMS] == [data for _label, data in ENCODING_ITEMS]
        for button in choice._buttons:
            assert QFontInfo(button.font()).family()
            assert button.font().pointSize() == font_size
            assert button.isVisible()
            assert button.isEnabled()
            assert button.toolTip() == ""
            assert button.width() >= button.sizeHint().width()
            assert choice.rect().contains(button.geometry())
            left = button.mapTo(scroll.viewport(), button.rect().topLeft()).x()
            right = button.mapTo(scroll.viewport(), button.rect().topRight()).x()
            assert left >= 0 and right < scroll.viewport().width()
        assert len({button.y() for button in choice._buttons}) == 1
    finally:
        scroll.takeWidget()
        dialog.close()
        dialog.deleteLater()
        app.setFont(original_font)


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
@pytest.mark.parametrize("font_size", [9, 10, 12])
def test_encoding_radios_wrap_in_narrow_form_and_restore_without_clipping(pages, kind, font_size):
    app, make = pages
    original_font = app.font()
    app.setFont(QFont("Segoe UI", font_size))
    page = make(kind, csv_format_mode="manual")
    choice = page.widgets["encoding"]
    dialog = QDialog()
    dialog.resize(960, 480)
    layout = QVBoxLayout(dialog)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    layout.addWidget(scroll)
    host = QWidget()
    form = SettingsGridLayout(host)
    form.setAlignment(Qt.AlignmentFlag.AlignTop)
    # Isolate the real encoding field from unrelated controls' minimum widths.
    # Keep the production form wrapper and fixed vertical policy to catch
    # wrapped radio rows being clipped or overlapping the next setting.
    form.addRow("Kodierung:", choice)
    following = QLineEdit()
    form.addRow("Folgefeld:", following)
    scroll.setWidget(host)
    changes = []
    choice.currentIndexChanged.connect(changes.append)
    try:
        dialog.show()
        for width in (960, 520, 320, 200, 960):
            dialog.resize(width, 480)
            QTest.qWait(30)
            app.processEvents()
            row_count = len({button.y() for button in choice._buttons})
            assert row_count == 1 if width == 960 else row_count > 1
            assert scroll.horizontalScrollBar().maximum() == 0
            for button in choice._buttons:
                assert button.isVisible()
                assert button.isEnabled()
                assert button.toolTip() == ""
                assert button.width() >= button.sizeHint().width()
                assert choice.rect().contains(button.geometry())
                rect = button.rect().translated(button.mapTo(scroll.viewport(), button.rect().topLeft()))
                assert scroll.viewport().rect().contains(rect)
            bottom = choice.mapTo(host, choice.rect().bottomLeft()).y()
            assert following.mapTo(host, following.rect().topLeft()).y() > bottom
            index = 7 if choice.currentIndex() != 7 else 0
            before = len(changes)
            QTest.mouseClick(choice._buttons[index], Qt.MouseButton.LeftButton)
            assert changes[before:] == [index]
            assert page.value()["encoding"] == CSV_IMPORT_ENCODING_ITEMS[index][1]
    finally:
        scroll.takeWidget()
        host.close()
        host.deleteLater()
        dialog.close()
        dialog.deleteLater()
        app.setFont(original_font)


def test_adaptive_encoding_rows_recalculate_after_font_change(application):
    app = application
    original_font = app.font()
    app.setFont(QFont("Segoe UI", 9))
    host = QWidget()
    host.resize(420, 320)
    form = SettingsGridLayout(host)
    form.setAlignment(Qt.AlignmentFlag.AlignTop)
    choice = WrappedRadioChoice(CSV_IMPORT_ENCODING_ITEMS, "utf-16-le", adaptive=True)
    form.addRow("Kodierung:", choice)
    try:
        host.show()
        heights = []
        for font_size in (9, 12, 9):
            app.setFont(QFont("Segoe UI", font_size))
            QTest.qWait(30)
            app.processEvents()
            assert choice.currentData() == "utf-16-le"
            assert all(button.font().pointSize() == font_size for button in choice._buttons)
            assert all(choice.rect().contains(button.geometry()) for button in choice._buttons)
            heights.append(choice.height())
        assert heights[1] > heights[0]
        assert heights[2] == heights[0]
    finally:
        host.close()
        host.deleteLater()
        app.setFont(original_font)
