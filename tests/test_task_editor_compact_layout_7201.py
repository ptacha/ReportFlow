"""Regressions for compact settings fields and source-dependent PDF path selectors."""
from __future__ import annotations

import ast
import copy
import os
from pathlib import Path

import pytest

from app.task_catalog import STEP_TEMPLATES
from app.version_history import VERSION_HISTORY_ROWS


ROOT = Path(__file__).resolve().parents[1]
DIALOGS = (ROOT / "app/ui/dialogs.py").read_text(encoding="utf-8")


def _source(class_name: str, method_name: str) -> str:
    tree = ast.parse(DIALOGS)
    klass = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in klass.body if isinstance(node, ast.FunctionDef) and node.name == method_name)
    return ast.get_source_segment(DIALOGS, method) or ""


def test_concat_header_and_compact_field_order():
    code = _source("SettingsPage", "_build_concat_column_values")
    assert 'self._form_group("Spalten in Reihenfolge Zusammenführen")' in code
    assert 'form.addRow(table)' in code
    assert 'form.addRow("Spalten in Reihenfolge:", table)' not in code
    assert 'target_label = QLabel("Zielspalte:", target_row)' in code
    assert 'target_layout.addWidget(target_label' in code
    assert 'target_layout.addWidget(target' in code
    assert 'separator_label = QLabel("Trennzeichen:", separator_row)' in code
    assert 'custom_label = QLabel("Benutzerdefiniert:", separator_row)' in code
    expected_order = (
        'separator_layout.addWidget(separator_label',
        'separator_layout.addWidget(separator,',
        'separator_layout.addWidget(custom_label',
        'separator_layout.addWidget(custom,',
    )
    positions = [code.index(part) for part in expected_order]
    assert positions == sorted(positions)
    assert 'separator_form.addRow(separator_row)' in code
    assert 'separator_form.addRow("Eigenes Trennzeichen:", custom)' not in code
    assert 'separator_form.addRow("Trennzeichen:", separator)' not in code
    assert 'separator.currentIndexChanged.connect(' in code


def test_pdf_path_belongs_to_previous_file_list_input():
    path = _source("SettingsPage", "_build_path_column")
    assert '"pdfPathColumnRow"' in path
    assert 'layout = QHBoxLayout(row)' in path
    assert 'label = QLabel("Pfadspalte:", row)' in path
    assert 'layout.addWidget(label' in path and 'layout.addWidget(selector' in path
    assert 'self.widgets["path_column"] = selector' in path
    assert 'self._form_group(' not in path

    page = _source("StepDialog", "_build_settings_page")
    activate = _source("StepDialog", "_activate_settings")
    assert 'self._source_input_layout = input_layout' in page
    assert 'input_layout.addWidget(self._create_input_stack(input_host))' in page
    assert 'self._source_input_layout.addWidget(path_row)' in activate
    for method in ('_build_pdf_page_count', '_build_pdf_barcode_scan'):
        assert 'self._build_path_column()' in _source("SettingsPage", method)


def test_standard_barcode_types_share_one_horizontal_layout():
    code = _source("SettingsPage", "_build_pdf_barcode_scan")
    assert 'barcode_layout = QHBoxLayout(barcode_row)' in code
    assert 'barcode_form.addRow(barcode_row)' in code
    assert 'barcode_layout.addWidget(self._check(key, label, True)' in code
    assert all(label in code for label in ('Code 39 (3 of 9)', 'Code 128', 'QR Code'))


def test_exact_short_copyright_entries_keep_their_release_order():
    versions = [version for version, _description in VERSION_HISTORY_ROWS]
    first = versions.index('7.2.0.1')
    assert VERSION_HISTORY_ROWS[first:first + 3] == (
        (
            '7.2.0.1',
            'Расширение обработки PDF внутри ZIP-архивов, введение задачи объединения значений колонок',
        ),
        (
            '**7.2.0.2 Core**',
            'Увеличение скорости обработки по правилу 3-6-9 с динамическим контролем RAM (оперативной памяти) и CPU (процессора)',
        ),
        (
            '7.3.0.1',
            'Добавление новой задачи по экспорту записей в CSV для создания мета-данных в формате CSV',
        ),
    )
    assert versions.index('7.3.1.4') > first + 2


@pytest.fixture
def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="PySide6 needed for native layout tests")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["reportflow-compact-layout-test"])
    yield app
    app.processEvents()


def test_real_concat_layout_is_compact_and_values_are_preserved(qt_app):
    from PySide6.QtWidgets import QLabel, QWidget, QCheckBox
    from app.ui.dialogs import SettingsPage

    settings = copy.deepcopy(STEP_TEMPLATES["concat_column_values"])
    settings.update({"columns": ["Ordner", "Dateiname"], "target_column": "Pfad",
                     "separator_mode": "custom", "custom_separator": ";"})
    page = SettingsPage("concat_column_values", settings)
    try:
        assert page.sections[0][0] == "Spalten in Reihenfolge Zusammenführen"
        target = page.findChild(QWidget, "concatTargetColumnRow")
        separator = page.findChild(QWidget, "concatSeparatorRow")
        assert target is not None and separator is not None
        assert [c.text() for c in target.findChildren(QLabel)] == ["Zielspalte:"]
        assert [c.text() for c in separator.findChildren(QLabel)] == ["Trennzeichen:", "Benutzerdefiniert:"]
        assert page.widgets["custom_separator"].isEnabled()
        assert page.widgets["target_column"].text() == "Pfad"
        assert page.widgets["custom_separator"].text() == ";"
        assert page.value()["target_column"] == "Pfad"
        assert page.value()["separator_mode"] == "custom"
        page.widgets["separator_mode"].setCurrentIndex(page.widgets["separator_mode"].findData("slash"))
        assert not page.widgets["custom_separator"].isEnabled()
        assert not target.findChildren(QCheckBox)
    finally:
        page.close()


def test_real_barcode_types_share_single_row(qt_app):
    from PySide6.QtWidgets import QWidget, QCheckBox
    from app.ui.dialogs import SettingsPage
    page = SettingsPage("pdf_barcode_scan", copy.deepcopy(STEP_TEMPLATES["pdf_barcode_scan"]))
    try:
        row = page.findChild(QWidget, "pdfBarcodeTypesRow")
        assert row is not None
        assert [c.text() for c in row.findChildren(QCheckBox)] == [
            "Code 39 (3 of 9)", "Code 128", "QR Code",
        ]
        assert row.layout().count() == 4  # three checkboxes and a stretch
        damaged = page.widgets["barcode_damaged_code128"]
        assert not row.isAncestorOf(damaged)
        assert damaged.text() == "Suche nach beschädigten Code-128-Barcodes (Code 39 ohne Start- und Stoppzeichen)"
    finally:
        page.close()


@pytest.mark.parametrize("step_type", ["pdf_barcode_scan", "pdf_page_count"])
def test_pdf_path_row_follows_previous_file_list_and_source_selection(qt_app, step_type):
    from PySide6.QtWidgets import QWidget, QLabel
    from app.models import new_step
    from app.ui.dialogs import StepDialog

    settings = copy.deepcopy(STEP_TEMPLATES[step_type])
    settings["path_column"] = "Dateipfad PDF"
    step = new_step(step_type, settings)
    step["inputs"] = {"source": "files"}
    options = [{"value": "files", "label": "Dateiliste", "schema": ["Vollständiger Pfad", "Dateipfad PDF"]}]
    editor = StepDialog(step, options)
    try:
        page = editor._settings_pages[step_type]
        row = page._path_column_row
        assert row.parent() is editor._source_input_host
        assert editor._source_input_layout.indexOf(row) == 1
        assert [l.text() for l in row.findChildren(QLabel)] == ["Pfadspalte:"]
        # All FlowSection titles use SectionTitleDivider, which intentionally
        # renders its visible label in uppercase. Check the displayed text.
        assert editor._input_group.title_divider.label.text() == "VORHERIGE DATEILISTE (OPTIONAL)"
        assert not row.isHidden()
        assert page.widgets["path_column"].currentData() == "Dateipfad PDF"
        editor.source_combo.setCurrentIndex(0)
        qt_app.processEvents()
        assert row.isHidden()
        assert not row.isEnabled()
        editor.source_combo.setCurrentIndex(editor.source_combo.findData("files"))
        qt_app.processEvents()
        assert not row.isHidden()
        assert row.isEnabled()
        assert page.value()["path_column"] == "Dateipfad PDF"
    finally:
        editor.close()


def test_pdf_path_row_rebinds_with_default_path_when_switching_tasks(qt_app):
    from app.models import new_step
    from app.ui.dialogs import StepDialog
    settings = copy.deepcopy(STEP_TEMPLATES["pdf_page_count"])
    step = new_step("pdf_page_count", settings)
    step["inputs"] = {"source": "files"}
    options = [{"value": "files", "label": "Dateiliste", "schema": ["Vollständiger Pfad", "Anderer Pfad"]}]
    editor = StepDialog(step, options)
    try:
        page = editor._settings_pages["pdf_page_count"]
        page.widgets["path_column"].setCurrentIndex(page.widgets["path_column"].findData("Anderer Pfad"))
        editor.back_button.click()
        editor._type_buttons["pdf_barcode_scan"].click()
        editor.next_button.click()
        barcode_row = editor._settings_pages["pdf_barcode_scan"]._path_column_row
        assert editor._source_input_layout.indexOf(barcode_row) == 1
        assert barcode_row.isHidden()  # no previous file list selected
        editor.source_combo.setCurrentIndex(editor.source_combo.findData("files"))
        qt_app.processEvents()
        assert not barcode_row.isHidden()

        editor.back_button.click()
        editor._type_buttons["pdf_page_count"].click()
        editor.next_button.click()
        page = editor._settings_pages["pdf_page_count"]
        row = page._path_column_row
        assert editor._source_input_layout.indexOf(row) == 1
        assert row.isHidden()  # input selection resets on task-type change
        editor.source_combo.setCurrentIndex(editor.source_combo.findData("files"))
        qt_app.processEvents()
        assert not row.isHidden()
        assert page.widgets["path_column"].currentData() == ""
    finally:
        editor.close()


def test_zip_archive_paths_can_use_a_custom_column_without_a_folder(qt_app, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.models import new_step
    from app.texts_de import MSG_ZIP_PATH_COLUMN_REQUIRED
    from app.ui.dialogs import StepDialog

    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, message: warnings.append(message))
    available = [{"value": "imported", "label": "Aufgabe 1: Excel", "schema": ["ZIP-Datei", "Kommentar"]}]
    editor = StepDialog(new_step("zip_content"), available)
    try:
        page = editor._settings_pages["zip_content"]
        row = page._path_column_row
        selector = page.widgets["path_column"]
        assert editor._input_group.title_divider.label.text() == "VORHERIGE ERGEBNISTABELLE (OPTIONAL)"
        assert editor._source_input_layout.indexOf(row) == 1
        assert row.isHidden()
        assert page._zip_folder_group.isEnabled()

        editor.source_combo.setCurrentIndex(editor.source_combo.findData("imported"))
        assert not row.isHidden()
        assert not page._zip_folder_group.isEnabled()
        assert page.widgets["excluded_paths"].isEnabled()
        assert not editor._validate_all_settings()
        assert warnings == [MSG_ZIP_PATH_COLUMN_REQUIRED]

        selector.setCurrentIndex(selector.findData("ZIP-Datei"))
        assert editor._validate_all_settings()
        saved = editor.value()
        assert saved["inputs"] == {"source": "imported"}
        assert saved["settings"]["path_column"] == "ZIP-Datei"
        assert saved["settings"]["source_directory"] == ""

        reopened = StepDialog(saved, available)
        try:
            assert reopened._settings_pages["zip_content"].widgets["path_column"].currentData() == "ZIP-Datei"
        finally:
            reopened.close()

        editor.source_combo.setCurrentIndex(0)
        assert row.isHidden()
        assert page._zip_folder_group.isEnabled()
    finally:
        editor.close()
