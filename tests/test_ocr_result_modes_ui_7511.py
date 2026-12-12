from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from app.core.filter_metadata import declared_filter_metadata
from app.dependencies import preview_dependency_steps, step_outputs
from app.document_outputs import document_outputs
from app.models import new_step
from app.ocr_text_margin import OCR_TEXT_MARGIN_COLUMNS
from app.ocr_text_orientation import OCR_TEXT_ORIENTATION_COLUMNS, RECOMMENDED_ROTATION
from app.ocr_text_search import ANZAHL_TREFFER, OCR_SEARCH_COLUMNS, SUCHBEGRIFF, TREFFER_NR
from app.schema import infer_step_schema, output_schemas_for_step
from app.system_columns import VOLLSTAENDIGER_PFAD


def test_ocr_result_mode_round_trips_in_task_editor_and_matches_inferred_schema(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from app.ui.dialogs import StepDialog

    app = QApplication.instance() or QApplication(["ReportFlow OCR test"])
    step = new_step("ocr_text_search", {
        "source_directory": str(tmp_path), "ocr_search_terms": "Rechnung",
    })
    editor = StepDialog(step)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        mode = settings.widgets["ocr_result_mode"]
        assert mode.currentData() == "page"
        assert editor.value()["schema"] == list(OCR_SEARCH_COLUMNS)

        mode.setCurrentIndex(1)
        changed = editor.value()
        assert changed["settings"]["ocr_result_mode"] == "occurrence"
        assert changed["schema"] == infer_step_schema(changed, {})
        assert changed["schema"].index(TREFFER_NR) == changed["schema"].index(ANZAHL_TREFFER) + 1
        metadata = declared_filter_metadata([changed])[changed["output"]]
        assert metadata["logical_types"][TREFFER_NR] == "integer"
        reopened = StepDialog(changed)
        try:
            assert reopened._settings_pages["ocr_text_search"].widgets["ocr_result_mode"].currentData() == "occurrence"
        finally:
            reopened.close()
            reopened.deleteLater()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_ocr_hit_context_defaults_for_legacy_steps_and_round_trips_asymmetric_values(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel

    from app.ui.dialogs import FORM_CONTROL_HEIGHT, StepDialog

    app = QApplication.instance() or QApplication(["ReportFlow OCR context test"])
    step = new_step("ocr_text_search", {
        "source_directory": str(tmp_path), "ocr_search_terms": "Rechnung",
    })
    keys = ("ocr_context_before", "ocr_context_after")
    for key in keys:
        step["settings"].pop(key, None)
    editor = StepDialog(step)
    try:
        fields = editor._settings_pages["ocr_text_search"].widgets
        before, after = (fields[key] for key in keys)
        row = before.parentWidget()
        assert row is after.parentWidget() and row.objectName() == "ocrHitContextRow"
        for index, (spin, title) in enumerate((
            (before, "Zeichen vor dem Treffer:"),
            (after, "Zeichen nach dem Treffer:"),
        )):
            label = row.layout().itemAt(index * 2).widget()
            assert isinstance(label, QLabel) and label.buddy() is spin
            assert label.text() == title
            assert row.layout().itemAt(index * 2 + 1).widget() is spin
            assert (spin.minimum(), spin.maximum(), spin.value(), spin.height()) == (0, 500, 50, FORM_CONTROL_HEIGHT)

        before.setValue(0)
        after.setValue(500)
        changed = editor.value()
        assert [changed["settings"][key] for key in keys] == [0, 500]
        reopened = StepDialog(changed)
        try:
            reopened_fields = reopened._settings_pages["ocr_text_search"].widgets
            assert [reopened_fields[key].value() for key in keys] == [0, 500]
        finally:
            reopened.close()
            reopened.deleteLater()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_ocr_size_resolution_and_text_output_round_trip(ocr_app, tmp_path):
    from PySide6.QtWidgets import QLabel

    from app.ui.dialogs import StepDialog

    step = new_step("ocr_text_search", {
        "source_directory": str(tmp_path), "ocr_search_terms": "Rechnung", "ocr_include_page_text": True,
    })
    editor = StepDialog(step)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        controls = settings.widgets
        sections = dict(settings.sections)
        assert list(sections).index("Seitengröße für OCR") == list(sections).index("Seiten") + 1
        size = controls["ocr_page_size"]
        short, long = (controls[name] for name in ("ocr_page_short_mm", "ocr_page_long_mm"))
        limits = short.parentWidget()
        assert limits is long.parentWidget()
        assert limits.isHidden()
        assert (short.value(), long.value()) == (210, 297)
        assert size.currentData() == "all"
        assert size.findData("a4") >= 0
        size.setCurrentIndex(size.findData("a3"))
        assert size.currentText() == "Bis DIN A3"
        assert limits.isHidden()
        assert editor.value()["settings"]["ocr_page_size"] == "a3"

        size.setCurrentIndex(size.findData("custom"))
        assert not limits.isHidden()
        custom_row = limits.parentWidget().layout()
        assert custom_row.itemAt(0).widget().text() == "Benutzerdefiniert"
        assert custom_row.itemAt(1).widget() is limits
        short_label, long_label = limits.layout().itemAt(0).widget(), limits.layout().itemAt(2).widget()
        assert isinstance(short_label, QLabel) and short_label.buddy() is short
        assert isinstance(long_label, QLabel) and long_label.buddy() is long
        short.setValue(320)
        long.setValue(450)

        dpi = controls["ocr_pdf_dpi"]
        assert dpi.currentData() == 300
        dpi.setCurrentIndex(dpi.findData(200))
        text = controls["ocr_page_text_mode"]
        assert text.currentData() == "table"
        assert text.currentText() == "Tabelle (ggf. Kürzung auf 32.767 Zeichen pro Seite)"
        assert editor.value()["settings"]["ocr_page_text_mode"] == "table"
        text.setCurrentIndex(text.findData("txt"))

        saved = editor.value()["settings"]
        assert "ocr_include_page_text" not in saved
        assert saved["ocr_page_text_mode"] == "txt"
        assert saved["ocr_pdf_dpi"] == 200
        assert (saved["ocr_page_size"], saved["ocr_page_short_mm"], saved["ocr_page_long_mm"]) == ("custom", 320, 450)
        reopened = StepDialog(editor.value())
        try:
            round_trip = reopened._settings_pages["ocr_text_search"].widgets
            assert round_trip["ocr_page_size"].currentData() == "custom"
            assert round_trip["ocr_pdf_dpi"].currentData() == 200
            assert round_trip["ocr_page_text_mode"].currentData() == "txt"
            assert (round_trip["ocr_page_short_mm"].value(), round_trip["ocr_page_long_mm"].value()) == (320, 450)
        finally:
            reopened.close()
            reopened.deleteLater()
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_margin_fields_and_extra_output_round_trip_without_search_terms(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

    from app.ui.dialogs import FORM_CONTROL_HEIGHT, StepDialog

    app = QApplication.instance() or QApplication(["ReportFlow OCR margin test"])
    step = new_step("ocr_text_search", {"source_directory": str(tmp_path)})
    editor = StepDialog(step)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(_args[-1]))
    try:
        fields = editor._settings_pages["ocr_text_search"].widgets
        enabled = fields["ocr_check_text_margins"]
        width = fields["ocr_text_margin_mm"]
        dpi = fields["ocr_margin_image_dpi"]
        row = width.parentWidget()
        assert row is dpi.parentWidget() and row.objectName() == "ocrMarginSettingsRow"
        labels_and_controls = [row.layout().itemAt(index).widget() for index in range(4)]
        width_label, width_control, dpi_label, dpi_control = labels_and_controls
        assert isinstance(width_label, QLabel) and width_label.buddy() is width_control is width
        assert isinstance(dpi_label, QLabel) and dpi_label.buddy() is dpi_control is dpi
        assert enabled.text() == "Prüfung auf Text am Seiten- und Bildrand"
        assert not enabled.isChecked()
        assert row.isHidden()
        assert width.value() == 1.0
        assert (width.minimum(), width.maximum(), width.singleStep()) == (0.1, 5.0, 0.1)
        assert (width.height(), dpi.height()) == (FORM_CONTROL_HEIGHT, FORM_CONTROL_HEIGHT)
        assert dpi.value() == 0 and dpi.specialValueText() == "Aus Metadaten"
        assert not document_outputs(editor.value())

        enabled.setChecked(True)
        assert not row.isHidden()
        width.setValue(2.5)
        dpi.setValue(300)
        changed = editor.value()
        assert changed["settings"]["ocr_check_text_margins"] is True
        assert changed["settings"]["ocr_text_margin_mm"] == 2.5
        assert changed["settings"]["ocr_margin_image_dpi"] == 300
        assert changed["settings"]["ocr_search_terms"] == ""
        assert editor._validate_all_settings(), warnings
        output = f"{changed['output']}__Textrand"
        assert document_outputs(changed) == [(output, list(OCR_TEXT_MARGIN_COLUMNS), "Textrand")]
        assert output in step_outputs(changed)
        assert output_schemas_for_step(changed, changed["schema"], {})[output] == list(OCR_TEXT_MARGIN_COLUMNS)

        reopened = StepDialog(changed)
        try:
            reopened_fields = reopened._settings_pages["ocr_text_search"].widgets
            assert reopened_fields["ocr_check_text_margins"].isChecked()
            assert reopened_fields["ocr_text_margin_mm"].value() == 2.5
            assert reopened_fields["ocr_margin_image_dpi"].value() == 300
        finally:
            reopened.close()
            reopened.deleteLater()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_ocr_orientation_output_round_trips_without_search_terms(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

    from app.ui.dialogs import StepDialog
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["ReportFlow OCR orientation test"])
    step = new_step("ocr_text_search", {"source_directory": str(tmp_path)})
    editor = StepDialog(step)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(_args[-1]))
    try:
        settings = editor._settings_pages["ocr_text_search"]
        enabled = settings.widgets["ocr_check_text_orientation"]
        assert not enabled.isChecked()
        assert enabled.text() == "Prüfung der Textausrichtung"
        orientation_section = dict(settings.sections)["Textausrichtung"]
        assert orientation_section.isAncestorOf(enabled)
        note = orientation_section.content.findChild(QLabel, "ocrOrientationRuntimeNote")
        assert note is not None and not note.isHidden()
        assert note.text() == "(zusätzliche OCR-Durchläufe können die Laufzeit erhöhen)"
        assert "font-weight: bold" in note.styleSheet()
        assert not document_outputs(editor.value())

        enabled.setChecked(True)
        changed = editor.value()
        assert changed["settings"]["ocr_check_text_orientation"] is True
        assert changed["settings"]["ocr_search_terms"] == ""
        assert editor._validate_all_settings(), warnings
        output = f"{changed['output']}__Textausrichtung"
        assert document_outputs(changed) == [(output, list(OCR_TEXT_ORIENTATION_COLUMNS), "Textausrichtung")]
        assert output in step_outputs(changed)
        assert output_schemas_for_step(changed, changed["schema"], {})[output] == list(OCR_TEXT_ORIENTATION_COLUMNS)

        export = new_step("csv_table_export")
        export["inputs"] = {"source": output}
        assert preview_dependency_steps([changed, export], export["id"]) == [changed, export]
        assert declared_filter_metadata([changed])[output]["logical_types"][RECOMMENDED_ROTATION] == "integer"

        settings.widgets["ocr_check_text_margins"].setChecked(True)
        both_checks = editor.value()
        context = SimpleNamespace(
            current_scenario={"id": "ocr-orientation", "steps": [both_checks, export]},
            repository=SimpleNamespace(latest_run=lambda _: None),
            _cached_preview_result=lambda *_: None,
        )
        options = {option["value"]: option for option in MainWindow._available_output_options_before(context, 1)}
        assert options[output]["output_kind"] == "ocr_text_orientation"
        assert options[output]["logical_types"][RECOMMENDED_ROTATION] == "integer"
        assert options[f"{changed['output']}__Textrand"]["output_kind"] == "ocr_text_margin"

        reopened = StepDialog(changed)
        try:
            assert reopened._settings_pages["ocr_text_search"].widgets["ocr_check_text_orientation"].isChecked()
        finally:
            reopened.close()
            reopened.deleteLater()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


@pytest.fixture
def ocr_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["ReportFlow OCR layout test"])
    yield app
    app.processEvents()


@pytest.mark.parametrize(("step_type", "row_name"), [
    ("ocr_text_search", "ocrPageRangeControls"),
    ("pdf_barcode_scan", "barcodePageRangeControls"),
])
def test_document_page_range_stays_inline_with_range_option(ocr_app, tmp_path, step_type, row_name):
    from PySide6.QtWidgets import QLabel, QRadioButton, QWidget

    from app.ui.dialogs import StepDialog

    editor = StepDialog(new_step(step_type, {"source_directory": str(tmp_path)}))
    try:
        settings = editor._settings_pages[step_type]
        scope = settings.widgets["scan_scope"]
        row = scope.findChild(QWidget, row_name)
        assert row is not None and row.parentWidget() is scope
        position = scope.layout().indexOf(row)
        assert position > 0
        range_button = scope.layout().itemAt(position - 1).widget()
        assert isinstance(range_button, QRadioButton) and range_button.text() == "Bereich"
        assert row.isHidden()

        scope.setCurrentIndex(scope.findData("range"))
        assert not row.isHidden()
        controls = [row.layout().itemAt(index).widget() for index in range(4)]
        start_label, start, end_label, end = controls
        assert isinstance(start_label, QLabel) and start_label.text() == "Von:"
        assert isinstance(end_label, QLabel) and end_label.text() == "Bis:"
        assert start_label.buddy() is start is settings.widgets["page_start"]
        assert end_label.buddy() is end is settings.widgets["page_end"]
        start.setValue(4)
        end.setValue(6)
        assert end.minimum() == 4
        values = editor.value()["settings"]
        assert (values["scan_scope"], values["page_start"], values["page_end"]) == ("range", 4, 6)
        scope.setCurrentIndex(scope.findData("all"))
        assert row.isHidden()
    finally:
        editor.close()
        editor.deleteLater()


def test_barcode_format_tolerance_is_next_to_its_label(ocr_app, tmp_path):
    from PySide6.QtWidgets import QLabel

    from app.ui.dialogs import StepDialog

    editor = StepDialog(new_step("pdf_barcode_scan", {"source_directory": str(tmp_path)}))
    try:
        settings = editor._settings_pages["pdf_barcode_scan"]
        tolerance = settings.widgets["pdf_page_format_tolerance_cm"]
        row = tolerance.parentWidget()
        assert row.objectName() == "barcodeFormatToleranceRow"
        assert dict(settings.sections)["Zusätzliche Spalten"].isAncestorOf(row)
        label = row.layout().itemAt(0).widget()
        assert isinstance(label, QLabel) and label.text().startswith("Toleranz für das Seitenformat")
        assert label.buddy() is row.layout().itemAt(1).widget() is tolerance
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_search_table_selection_disables_manual_terms_and_keeps_file_input_separate(ocr_app, tmp_path):
    from PySide6.QtWidgets import QLabel

    from app.ui.dialogs import StepDialog

    outputs = [("Dateiliste", "files", [VOLLSTAENDIGER_PFAD]), ("Suchwörter", "rules", [SUCHBEGRIFF])]
    step = new_step("ocr_text_search", {"source_directory": str(tmp_path), "ocr_search_terms": "Rechnung"})
    step["settings"]["ocr_language"] = "deu+eng"
    editor = StepDialog(step, available_outputs=outputs)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        terms = settings.widgets["ocr_search_terms"]
        rules = editor.ocr_rules_combo
        search = dict(settings.sections)["Suchbegriffe"]
        mode = settings.widgets["ocr_search_mode"]
        label = next(label for label in search.findChildren(QLabel) if label.buddy() is mode)
        assert search.isAncestorOf(rules)
        assert editor._input_group.isAncestorOf(editor.source_combo)
        assert not editor._input_group.isAncestorOf(rules)
        assert editor._input_group.title_divider.label.text() == "VORHERIGE DATEILISTE (OPTIONAL)"
        assert editor.source_combo.findData("files") >= 0 and editor.source_combo.findData("rules") < 0
        assert terms.isEnabled()
        assert label.text().rstrip(":") == "Suchart"

        assert "ocr_language" not in settings.widgets
        assert "ocr_engine" not in settings.widgets
        rules.setCurrentIndex(rules.findData("rules"))
        assert not terms.isEnabled()
        assert label.text().rstrip(":") == "Standard-Suchart"
        values = editor.value()
        assert values["inputs"] == {"rules": "rules"}
        assert values["settings"]["ocr_search_terms"] == ""
        assert values["settings"]["ocr_engine"] == "windows"

        rules.setCurrentIndex(rules.findData(""))
        assert terms.isEnabled()
        assert label.text().rstrip(":") == "Suchart"
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_mode_slider_reuses_pdf_stops_and_round_trips_profiles(ocr_app, tmp_path, monkeypatch):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QCheckBox, QLabel, QRadioButton

    from app import ocr_hardware
    from app.ui.dialogs import PdfDepthSlider, StepDialog

    monkeypatch.setattr(ocr_hardware, "raster_ocr_available", lambda: True)
    step = new_step("ocr_text_search", {"source_directory": str(tmp_path), "ocr_search_terms": "Rechnung"})
    editor = StepDialog(step)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        controls = settings.widgets
        slider = controls["ocr_text_mode"]
        recognition = dict(settings.sections)["Texterkennung"]
        assert isinstance(slider, PdfDepthSlider)
        assert slider.objectName() == "ocrModeSlider"
        assert slider.orientation() == Qt.Orientation.Horizontal
        assert (slider.minimum(), slider.maximum(), slider.value()) == (1, 4, 2)
        assert slider.isEnabled()
        assert settings.findChild(QCheckBox, "ocrLegacyNativeOnly") is None
        assert len(recognition.findChildren(QRadioButton)) == 2
        field_labels = {label.text() for label in recognition.content.findChildren(QLabel)}
        assert "Textquelle:" not in field_labels and "OCR-Auflösung für PDF:" in field_labels

        labels = [settings.findChild(QLabel, f"ocrModeLabel{level}") for level in range(1, 5)]
        assert [label.text() for label in labels] == [
            "Digitale PDFs", "Gemischter Bestand", "Archivscans", "Vollständige OCR",
        ]
        assert [label.font().bold() for label in labels] == [False, True, False, False]
        summary = settings.findChild(QLabel, "ocrModeDescription")
        assert summary.wordWrap()
        assert summary.text() == "OCR bei Bedarf auch bei einzelnen fehlerhaften Zeichen in Wörtern"
        editor.resize(1060, 840)
        editor.show()
        ocr_app.processEvents()
        labels_host = labels[0].parentWidget()
        assert labels_host.width() == slider.width()
        for level, label in enumerate(labels, 1):
            point = slider.mapToGlobal(QPoint(slider._tick_x(level), 0))
            assert abs(label.geometry().center().x() - labels_host.mapFromGlobal(point).x()) <= 2
            assert label.sizeHint().width() <= label.width()

        QTest.keyClick(slider, Qt.Key.Key_Right)
        assert slider.value() == 3
        assert labels[2].font().bold() and not labels[1].font().bold()
        descriptions = set()
        for level, expected in enumerate((("auto", "digital"), ("auto", "mixed"),
                                          ("auto", "archive"), ("always", None)), 1):
            QTest.mouseClick(slider, Qt.MouseButton.LeftButton,
                             pos=QPoint(slider._tick_x(level), slider.height() // 2))
            assert slider.value() == level
            assert labels[level - 1].font().bold()
            assert slider.accessibleDescription() == f"{labels[level - 1].text()}. {summary.text()}"
            descriptions.add(summary.text())
            config = editor.value()
            saved = config["settings"]
            assert (saved["ocr_text_mode"], saved.get("ocr_document_profile")) == expected
            if level == 4:
                assert "ocr_document_profile" not in saved
            reopened = StepDialog(config)
            try:
                reopened_settings = reopened._settings_pages["ocr_text_search"]
                assert reopened_settings.widgets["ocr_text_mode"].value() == level
            finally:
                reopened.close()
                reopened.deleteLater()
        assert len(descriptions) == 4 and "" not in descriptions
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_existing_pdf_text_only_stays_available_separately_from_slider(ocr_app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QCheckBox, QLabel

    from app import ocr_hardware
    from app.ui.dialogs import StepDialog

    monkeypatch.setattr(ocr_hardware, "raster_ocr_available", lambda: True)
    step = new_step("ocr_text_search", {
        "source_directory": str(tmp_path), "ocr_search_terms": "Rechnung", "ocr_text_mode": "native",
    })
    editor = StepDialog(step)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        controls = settings.widgets
        slider = controls["ocr_text_mode"]
        native_only = settings.findChild(QCheckBox, "ocrLegacyNativeOnly")
        assert native_only.text() == "Nur PDF-Textschicht" and native_only.isChecked()
        assert not slider.isEnabled()
        saved = editor.value()["settings"]
        assert saved["ocr_text_mode"] == "native" and "ocr_document_profile" not in saved

        dpi = controls["ocr_pdf_dpi"]
        size = controls["ocr_page_size"]
        orientation = controls["ocr_check_text_orientation"]
        margin = controls["ocr_check_text_margins"]
        orientation_note = settings.findChild(QLabel, "ocrOrientationRuntimeNote")
        margin_note = settings.findChild(QLabel, "ocrMarginTextLayerNote")
        assert not dpi.isEnabled() and not size.isEnabled()
        native_message = "PDF-Textschicht ggf. ungenau. OCR empfohlen, längere Laufzeit möglich"
        for check, note in ((orientation, orientation_note), (margin, margin_note)):
            assert check.isEnabled() and not note.isHidden()
            assert check.parentWidget() is note.parentWidget()
            assert note.text() == f"({native_message})" and note.wordWrap()
            assert check.accessibleDescription() == native_message
            check.setChecked(True)

        native_only.setChecked(False)
        assert slider.isEnabled()
        slider.setValue(4)
        assert dpi.isEnabled() and size.isEnabled() and not orientation_note.isHidden()
        assert "zusätzliche OCR-Durchläufe" in orientation_note.text()
        assert margin_note.isHidden()
        assert orientation.isChecked() and margin.isChecked()
        assert editor.value()["settings"]["ocr_text_mode"] == "always"

        native_only.setChecked(True)
        assert not slider.isEnabled()
        assert editor.value()["settings"]["ocr_text_mode"] == "native"
    finally:
        editor.close()
        editor.deleteLater()


@pytest.mark.parametrize("saved_mode", ["auto", "always"])
def test_ocr_editor_offers_only_pdf_text_on_unsupported_hardware(ocr_app, tmp_path, monkeypatch, saved_mode):
    from PySide6.QtWidgets import QLabel, QSlider

    from app import ocr_hardware
    from app.ui.dialogs import StepDialog

    monkeypatch.setattr(ocr_hardware, "raster_ocr_available", lambda: False)
    step = new_step("ocr_text_search", {
        "source_directory": str(tmp_path),
        "ocr_search_terms": "Rechnung",
        "ocr_text_mode": saved_mode,
        "ocr_pdf_dpi": 200,
        "ocr_page_size": "a3",
        "ocr_check_text_orientation": True,
        "ocr_check_text_margins": True,
    })
    step["settings"]["ocr_engine"] = "tesseract"
    editor = StepDialog(step)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        controls = settings.widgets
        text_mode = controls["ocr_text_mode"]
        assert isinstance(text_mode, QSlider) and not text_mode.isEnabled()
        native_only = settings.findChild(QLabel, "ocrNativeOnlyLabel")
        assert native_only.text() == "Nur PDF-Textschicht"

        note = settings.findChild(QLabel, "ocrHardwareNote")
        assert note is not None and note.wordWrap()
        assert note.text() == ocr_hardware.RASTER_OCR_REQUIREMENTS
        assert text_mode.accessibleDescription() == note.text()
        assert "ocr_engine" not in controls
        for key in ("ocr_pdf_dpi", "ocr_page_size"):
            assert not controls[key].isEnabled()
        for key in ("ocr_check_text_orientation", "ocr_check_text_margins"):
            assert controls[key].isEnabled() and controls[key].isChecked()
            assert "OCR empfohlen" not in controls[key].accessibleDescription()

        assert step["settings"]["ocr_text_mode"] == saved_mode
        edited_settings = editor.value()["settings"]
        assert edited_settings["ocr_text_mode"] == "native"
        assert "ocr_document_profile" not in edited_settings
        assert (edited_settings["ocr_engine"], edited_settings["ocr_pdf_dpi"],
                edited_settings["ocr_page_size"]) == ("windows", 200, "a3")
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_saved_scenario_keeps_existing_manual_terms_with_the_same_rules_table(ocr_app, tmp_path):
    from app.ui.dialogs import StepDialog

    outputs = [("Suchwörter", "rules", [SUCHBEGRIFF]), ("Andere Suchwörter", "other", [SUCHBEGRIFF])]
    step = new_step("ocr_text_search", {"source_directory": str(tmp_path), "ocr_search_terms": "Rechnung"})
    step["inputs"] = {"rules": "rules"}
    editor = StepDialog(step, available_outputs=outputs)
    try:
        saved = editor.value()
        assert saved["inputs"]["rules"] == "rules"
        assert saved["settings"]["ocr_search_terms"] == "Rechnung"

        editor.ocr_rules_combo.setCurrentIndex(editor.ocr_rules_combo.findData("other"))
        changed = editor.value()
        assert changed["inputs"]["rules"] == "other"
        assert changed["settings"]["ocr_search_terms"] == ""
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_regex_mode_explains_inline_input_and_displays_working_examples(ocr_app, tmp_path):
    from PySide6.QtWidgets import QAbstractItemView, QTableWidget

    from app.ocr_text_search import OCR_PHRASE_LABEL, OCR_REGEX_LABEL, SearchableText, make_rule
    from app.ui.dialogs import StepDialog

    step = new_step("ocr_text_search", {"source_directory": str(tmp_path)})
    editor = StepDialog(step)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        mode = settings.widgets["ocr_search_mode"]
        terms = settings.widgets["ocr_search_terms"]
        examples = settings.findChild(QTableWidget, "ocrRegexReference")
        assert examples is not None
        assert examples.parentWidget().isHidden()
        assert terms.placeholderText() == "Ein Suchbegriff pro Zeile"

        mode.setCurrentIndex(mode.findData("regex"))
        assert mode.currentText() == OCR_REGEX_LABEL == "Regulärer Ausdruck (nach Python-Regeln)"
        assert editor.value()["settings"]["ocr_search_mode"] == "regex"
        assert not examples.parentWidget().isHidden()
        assert terms.placeholderText() == "Regulären Ausdruck eingeben, ein Muster pro Zeile"
        assert examples.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
        for row in range(examples.rowCount()):
            rule = make_rule(examples.item(row, 0).text(), "regex")
            assert SearchableText(examples.item(row, 2).text()).match(rule, lambda: None)[0] == 1

        mode.setCurrentIndex(mode.findData("phrase"))
        assert mode.currentText() == OCR_PHRASE_LABEL
        assert examples.parentWidget().isHidden()
        assert terms.placeholderText() == "Ein Suchbegriff pro Zeile"
    finally:
        editor.close()
        editor.deleteLater()


def test_ocr_search_mode_labels_fit_at_compact_settings_widths(ocr_app, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtWidgets import QLabel, QRadioButton

    from app.ocr_text_search import OCR_PHRASE_LABEL, OCR_REGEX_LABEL
    from app.ui.dialogs import StepDialog

    outputs = [("Suchwörter", "rules", [SUCHBEGRIFF])]
    step = new_step("ocr_text_search", {"source_directory": str(tmp_path), "ocr_search_mode": "regex"})
    step["inputs"] = {"rules": "rules"}
    editor = StepDialog(step, available_outputs=outputs)
    editor.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    try:
        settings = editor._settings_pages["ocr_text_search"]
        mode = settings.widgets["ocr_search_mode"]
        label = next(label for label in mode.parentWidget().findChildren(QLabel) if label.buddy() is mode)
        assert label.text() == "Standard-Suchart:"
        buttons = mode.findChildren(QRadioButton)
        assert [button.text() for button in buttons] == [
            "Ganzes Wort", "Teilzeichenfolge", OCR_PHRASE_LABEL, OCR_REGEX_LABEL,
        ]

        native_windows = ocr_app.platformName() == "windows"
        viewport = editor._settings_scroll.viewport()
        for width in (760, 820, 1200):
            editor.resize(width, 720)
            editor.show()
            ocr_app.processEvents()
            ocr_app.processEvents()
            assert editor.width() == width
            for button in buttons:
                assert mode.rect().contains(button.geometry())
                if native_windows:
                    left = button.mapTo(viewport, QPoint(0, 0)).x()
                    assert 0 <= left and left + button.width() <= viewport.width()
            if width == 1200 and native_windows:
                assert len({button.geometry().center().y() for button in buttons}) == 1
    finally:
        editor.close()
        editor.deleteLater()
