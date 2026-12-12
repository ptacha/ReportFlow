"""Warning notes retain plain messages and follow the relevant task state."""
from __future__ import annotations

from copy import deepcopy
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMessageBox

from app.qt_callback_guard import capture_qt_callback_exceptions
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import PathPicker, SettingsPage
from app.ui.task_visuals import action_icon
from app.ui.warning_note import WarningNoteLabel
from structure_gui_wait import refresh_structure


DATE_NOTICE = (
    'Hinweis: Datumszellen aus Excel werden beim Import in Text umgewandelt, '
    'zum Beispiel "2026-01-10 00:00:00". Datumsangaben aus CSV und Excel-Textzellen '
    'bleiben unverändert. Bei Bedarf können Sie die Spalte vor der Prüfung mit der '
    'Aufgabe zur Typkonvertierung in ein Datum umwandeln und das gewünschte '
    'Anzeigeformat einstellen.'
)


def wait_for_csv(page, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QTest.qWait(10)
        controller = page._csv_structure_controller
        if (not page._csv_structure_token and not page._csv_structure_debounce.isActive()
                and not controller._jobs):
            return
    pytest.fail("CSV child did not finish: " + page.widgets["csv_structure_status"].text())


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication(["warning-notes-tests"])


@pytest.fixture(autouse=True)
def clean_gui(application, monkeypatch):
    originals = {id(widget) for widget in QApplication.topLevelWidgets()}

    def unexpected_modal(*args, **kwargs):
        pytest.fail(f"Unexpected modal warning: {args[1:]!r} {kwargs!r}")

    monkeypatch.setattr(QMessageBox, "warning", unexpected_modal)
    with capture_qt_callback_exceptions() as errors:
        yield
        for widget in QApplication.topLevelWidgets():
            if id(widget) not in originals:
                widget.close()
        application.processEvents()
    assert not errors


def make_audit(rules):
    page = SettingsPage("data_audit", {
        "result_column": "Prüfergebnis", "rules": rules,
    })
    page.set_available_columns(["ID", "Datum", "Dateiname"])
    page.resize(980, 650)
    page.show()
    QApplication.processEvents()
    return page


def select_condition(editor, row, condition):
    combo = editor.table.cellWidget(row, 1).findChild(QComboBox)
    index = combo.findData(condition)
    assert index >= 0
    combo.setCurrentIndex(index)
    QApplication.processEvents()


@pytest.mark.parametrize("rules,expected", [
    ([], False),
    ([{"column": "Datum", "condition": "not_empty", "value": ""}], False),
    ([{"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"}], True),
    ([{"column": "", "condition": "date_format", "value": "TT.MM.JJJJ"}], True),
])
def test_saved_date_rule_controls_note_even_before_column_is_selected(application, rules, expected):
    page = make_audit(rules)
    notice = page.widgets["date_format_notice"]
    assert isinstance(notice, WarningNoteLabel)
    assert notice.isVisible() is expected
    assert notice.warning_active()
    assert notice.text() == DATE_NOTICE
    assert "\n" not in notice.text()
    assert not notice.toolTip()
    if expected:
        editor = page.widgets["rules"]
        assert notice.mapTo(page, QPoint()).y() + notice.height() <= editor.mapTo(page, QPoint()).y()


def test_note_tracks_condition_switches_and_surviving_rows_after_deletion(application):
    page = make_audit([
        {"column": "Datum", "condition": "not_empty", "value": ""},
        {"column": "Datum", "condition": "not_empty", "value": ""},
    ])
    editor = page.widgets["rules"]
    notice = page.widgets["date_format_notice"]
    assert not notice.isVisible()
    select_condition(editor, 0, "date_format")
    assert notice.isVisible()
    select_condition(editor, 1, "date_format")
    editor._remove_row(0)
    application.processEvents()
    assert notice.isVisible(), "The remaining date-format rule still needs the note"
    select_condition(editor, 0, "not_empty")
    assert not notice.isVisible()
    select_condition(editor, 0, "date_format")
    assert notice.isVisible()
    editor._remove_row(0)
    application.processEvents()
    assert not notice.isVisible()


def test_hiding_last_date_rule_releases_the_note_height(application):
    page = make_audit([{"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"}])
    editor = page.widgets["rules"]
    notice = page.widgets["date_format_notice"]
    shown_top = editor.mapTo(page, QPoint()).y()
    note_height = notice.height()
    assert note_height > 0
    select_condition(editor, 0, "not_empty")
    hidden_top = editor.mapTo(page, QPoint()).y()
    assert shown_top - hidden_top >= note_height


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
def test_csv_parse_failure_has_triangle_and_success_clears_it(tmp_path, application, kind):
    PathPicker.default_directory = tmp_path
    source = tmp_path / "source.csv"
    source.write_bytes(b"")
    settings = deepcopy(STEP_TEMPLATES[kind])
    settings["file" if kind == "csv_load" else "source_directory"] = str(
        source if kind == "csv_load" else tmp_path)
    page = SettingsPage(kind, settings)
    notice = page.widgets["csv_structure_status"]
    assert isinstance(notice, WarningNoteLabel)
    assert not notice.warning_active()
    page._refresh_structure_automatically(show_messages=False)
    wait_for_csv(page)
    assert notice.warning_active()
    assert notice.property("csvStructureError") is True
    assert page._csv_structure_panel.state == "error"
    assert "keiner passenden CSV-Datei" in notice.text()
    assert notice.font().bold()
    assert not notice.toolTip()
    source.write_text('"ID";"Name"\n"001";"Berlin"\n', encoding="utf-8-sig")
    page._invalidate_structure()
    assert not notice.warning_active()
    page._refresh_structure_automatically(show_messages=False)
    wait_for_csv(page)
    assert page.structure_ready()
    assert notice.property("csvStructureError") is False
    assert not notice.warning_active()
    assert not notice.text()
    assert notice.isHidden()
    assert not notice.font().bold()


@pytest.mark.parametrize("failing_method", ["path_labels", "layout"])
def test_xml_structure_warning_clears_on_recovery_and_invalidation(tmp_path, application, monkeypatch, failing_method):
    source = tmp_path / "source.xml"
    source.write_text("<Root><Datum>10.01.2026</Datum></Root>", encoding="utf-8")
    settings = deepcopy(STEP_TEMPLATES["xml_read"])
    settings.update(source_directory=str(tmp_path), recursive=False)
    page = SettingsPage("xml_read", settings)
    refresh_structure(page)
    notice = page.widgets["xml_structure_status"]
    assert isinstance(notice, WarningNoteLabel)
    assert not notice.warning_active()
    structure = page._xml_structure

    def fail(**_kwargs):
        raise ValueError("Mehrdeutige XML-Spalten <Datum>")

    with monkeypatch.context() as patch:
        if failing_method == "layout":
            # Keep the first validation successful to exercise the later failure.
            labels = structure.path_labels()
            patch.setattr(structure, "path_labels", lambda **_kwargs: labels)
        patch.setattr(structure, failing_method, fail)
        assert not page._xml_preview_layout()
        assert notice.warning_active()
        assert notice.text() == "XML-Struktur nicht verfügbar: Mehrdeutige XML-Spalten <Datum>"
        assert notice.textFormat() == Qt.TextFormat.PlainText
        assert not notice.toolTip()
    assert page._xml_preview_layout()
    assert not notice.warning_active()
    assert not notice.text()
    assert notice.isHidden()
    with monkeypatch.context() as patch:
        patch.setattr(structure, "path_labels", fail)
        assert not page._xml_preview_layout()
        assert notice.warning_active()
    page._invalidate_structure()
    assert not notice.warning_active()
    assert notice.text() == "Quelle geändert. Spaltenstruktur wird erneut geprüft."


def test_genuine_xml_mode_error_restores_readiness_after_return_to_join(tmp_path, application):
    from PySide6.QtTest import QSignalSpy
    from app.xml_structure import MAX_XML_COLUMNS

    source = tmp_path / "many_barcodes.xml"
    source.write_text("<Root>" + "".join(
        f"<Barcode>BC{number:06d}</Barcode>" for number in range(MAX_XML_COLUMNS + 1)
    ) + "</Root>", encoding="utf-8")
    original_bytes = source.read_bytes()
    settings = deepcopy(STEP_TEMPLATES["xml_read"])
    settings.update(source_directory=str(tmp_path), recursive=False, multiple_mode="join",
                    add_source_file_column=False, add_source_path_column=False, add_archive_columns=False)
    page = SettingsPage("xml_read", settings)
    refresh_structure(page)
    notice = page.widgets["xml_structure_status"]
    choice = page.widgets["multiple_mode"]
    assert page.structure_ready() and page.configuration_ready()
    assert not notice.warning_active()
    assert page.value()["discovered_xml_paths"] == ["Root.Barcode"]
    changes = QSignalSpy(page.structureStateChanged)

    choice._buttons[choice.findData("separate")].click()
    application.processEvents()
    assert notice.warning_active()
    assert f"{MAX_XML_COLUMNS} Spalten" in notice.text()
    assert not page.structure_ready()
    assert changes.count() >= 1 and changes.at(changes.count() - 1) == [False]

    choice._buttons[choice.findData("join")].click()
    application.processEvents()
    assert not notice.warning_active()
    assert page.structure_ready()
    assert page.configuration_ready()
    assert changes.count() >= 2 and changes.at(changes.count() - 1) == [True]
    restored = page.value()
    assert restored["multiple_mode"] == "join"
    assert restored["discovered_xml_paths"] == ["Root.Barcode"]
    assert restored["xml_structure_checked"] is True
    assert isinstance(restored["xml_structure_contract"], dict)
    assert source.read_bytes() == original_bytes


def test_checked_empty_xml_diagnostic_output_remains_ready_after_mode_changes(tmp_path, application):
    source = tmp_path / "malformed.xml"
    source.write_text("<Root><Barcode></Root>", encoding="utf-8")
    settings = deepcopy(STEP_TEMPLATES["xml_read"])
    settings.update(source_directory=str(tmp_path), recursive=False)
    page = SettingsPage("xml_read", settings)
    refresh_structure(page)
    assert page.structure_ready()
    assert page.value()["xml_structure_checked"] is True
    assert page.value()["discovered_xml_paths"] == []
    assert page.value()["rejected_output"]

    choice = page.widgets["multiple_mode"]
    notice = page.widgets["xml_structure_status"]
    for mode in ("join", "separate"):
        choice._buttons[choice.findData(mode)].click()
        application.processEvents()
        assert page.structure_ready()
        assert page.configuration_ready()
        assert not notice.warning_active()
        assert page.value()["xml_structure_checked"] is True
        assert page.value()["discovered_xml_paths"] == []


def test_wrapped_warning_preserves_plain_message_and_grows_at_small_width(application):
    text = DATE_NOTICE + ' Dateiname: "A&B <Datum>.csv"'
    label = WarningNoteLabel(text)
    label.set_warning(True)
    label.setWordWrap(True)
    assert isinstance(label, QLabel)
    assert label.text() == text
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.hasHeightForWidth()
    wide = label.heightForWidth(960)
    narrow = label.heightForWidth(320)
    assert narrow > wide
    assert narrow >= label.fontMetrics().lineSpacing() * 3
    label.resize(320, narrow)
    label.show()
    application.processEvents()
    assert label.height() >= label.heightForWidth(label.width())
    label.set_warning(False)
    assert label.text() == text
    assert not label.warning_active()
    assert not label.toolTip()


def test_warning_icon_is_red_outline_triangle_instead_of_unknown_square(application):
    icon = action_icon("warning", 64, color="#C00000")
    image = icon.pixmap(64, 64).toImage()
    rows = []
    for y in range(image.height()):
        pixels = [x for x in range(image.width()) if image.pixelColor(x, y).alpha() > 80]
        if pixels:
            rows.append((y, max(pixels) - min(pixels) + 1))
            for x in pixels:
                color = image.pixelColor(x, y)
                assert color.red() > 150 and color.green() < 70 and color.blue() < 70
    assert rows
    first, last = rows[0][0], rows[-1][0]
    height = last - first + 1
    upper = [width for y, width in rows if first + height * .10 <= y <= first + height * .30]
    lower = [width for y, width in rows if first + height * .70 <= y <= first + height * .90]
    assert max(upper) < max(lower) * .75
    # The interior beside the exclamation mark remains transparent.
    assert image.pixelColor(int(image.width() * .38), int(image.height() * .60)).alpha() < 20


def test_description_counter_has_no_warning_at_the_actual_input_limit(application):
    from app.models import new_step
    from app.step_description import TASK_DESCRIPTION_MAX_LENGTH
    from app.texts_de import TASK_DESCRIPTION_COUNT
    from app.ui.dialogs import StepDialog

    dialog = StepDialog(new_step("csv_load", deepcopy(STEP_TEMPLATES["csv_load"])), [])
    counter = dialog.description_count_label
    assert isinstance(counter, WarningNoteLabel)
    assert not counter.warning_active()
    dialog.description_edit.setPlainText("ä" * (TASK_DESCRIPTION_MAX_LENGTH + 50))
    assert len(dialog.description_edit.toPlainText()) == TASK_DESCRIPTION_MAX_LENGTH
    assert counter.text() == TASK_DESCRIPTION_COUNT.format(
        count=TASK_DESCRIPTION_MAX_LENGTH, limit=TASK_DESCRIPTION_MAX_LENGTH)
    assert not counter.warning_active()
    assert not counter.toolTip()


def test_defensive_description_counter_warning_resets_without_altering_text(application, monkeypatch):
    from app.models import new_step
    from app.step_description import TASK_DESCRIPTION_MAX_LENGTH
    from app.texts_de import TASK_DESCRIPTION_COUNT
    from app.ui.dialogs import StepDialog

    dialog = StepDialog(new_step("csv_load", deepcopy(STEP_TEMPLATES["csv_load"])), [])
    counter = dialog.description_count_label
    # Normal editing already enforces the limit. Exercise the defensive display
    # for a caller supplying an over-limit value, without weakening that guard.
    with monkeypatch.context() as patch:
        patch.setattr(dialog.description_edit, "toPlainText", lambda: "x" * (TASK_DESCRIPTION_MAX_LENGTH + 1))
        dialog._update_description_count()
        assert counter.warning_active()
        assert counter.text() == TASK_DESCRIPTION_COUNT.format(
            count=TASK_DESCRIPTION_MAX_LENGTH + 1, limit=TASK_DESCRIPTION_MAX_LENGTH)
        assert not counter.font().bold()
    dialog.description_edit.setPlainText("Korrigiert")
    assert not counter.warning_active()
    assert counter.text() == TASK_DESCRIPTION_COUNT.format(
        count=len("Korrigiert"), limit=TASK_DESCRIPTION_MAX_LENGTH)
