"""CSV task is wired into the existing German Ausgabe editor and version history."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.branding import APP_VERSION
from app.task_catalog import CREATABLE_TASK_TYPES, SINGLE_INPUT_TYPES, STEP_TEMPLATES
from app.texts_de import TYPE_CATEGORIES, TYPE_LABELS
from app.version_history import VERSION_HISTORY_ROWS
from app.core.schema_state import find_schema_reference_issues


def test_task_catalog_and_english_free_ui_title():
    assert APP_VERSION == "7.5.1.2"
    assert 'csv_row_export' in CREATABLE_TASK_TYPES
    assert 'csv_row_export' in SINGLE_INPUT_TYPES
    assert TYPE_CATEGORIES['csv_row_export'] == 'Ausgabe'
    assert TYPE_LABELS['csv_row_export'] == 'Export von Zeilen nach CSV (zeilenweise)'
    assert STEP_TEMPLATES['csv_row_export']['delimiter_mode'] == 'semicolon'
    assert STEP_TEMPLATES['csv_row_export']['quote_character'] == '"'
    assert dict(VERSION_HISTORY_ROWS)['7.3.0.1'] == (
        'Добавление новой задачи по экспорту записей в CSV для создания мета-данных в формате CSV'
    )


def test_schema_checks_filename_and_chosen_output_columns():
    issues = find_schema_reference_issues(
        'csv_row_export', {'selected_columns':['Aktenbarcode','Nicht da'],
                           'filename_column':'Unbekannt'}, {'source':'src'},
        {'src':['Aktenbarcode','Dateiname']},
    )
    assert {item.column for item in issues}=={'Unbekannt','Nicht da'}
    assert find_schema_reference_issues(
        'csv_row_export', {'selected_columns':['Dateiname'],'filename_column':'Aktenbarcode'},
        {'source':'src'}, {'src':['Aktenbarcode','Dateiname']})==[]


def test_ui_has_expected_compact_fields_without_extra_overwrite_checkbox():
    src = Path('app/ui/dialogs.py').read_text(encoding='utf-8')
    content = src.split('    def _build_csv_row_export(', 1)[1].split('    def _build_excel_export(', 1)[0]
    for text in ('Ausgabeverzeichnis', 'Unterordner:', 'Dateiname aus Spalte:',
                 'Doppelte Namen:', 'Zu exportierende Spalten', 'Kodierung:',
                 'Trennzeichen:', 'Anführungszeichen:', 'Kopfzeile:'):
        assert text in content
    for removed in ('Zielverzeichnis im Szenario:', 'csvRowFormatRow', 'csvFixedResultsDirectory',
                    'PathPicker("directory")', 'Benutzerdefiniert', 'custom.setEnabled('):
        assert removed not in content
    order = ['fmt.addRow("Kodierung:", encoding)', 'fmt.addRow("Trennzeichen:", delimiter)',
             'fmt.addRow("Anführungszeichen:", quote)', 'fmt.addRow("Kopfzeile:", header)']
    assert [content.index(item) for item in order] == sorted(content.index(item) for item in order)
    assert 'encoding = InlineRadioChoice(ENCODING_ITEMS[:1], "utf-8-sig")' in content
    assert 'header = InlineRadioChoice(SINGLE_HEADER_ITEMS[:1], "first_row")' in content
    assert 'encoding.setEnabled(False)' in content
    assert 'header.setEnabled(False)' in content
    assert 'delimiter = InlineRadioChoice(CSV_ROW_EXPORT_DELIMITER_ITEMS, previous_mode)' in content
    assert 'quote = InlineRadioChoice(CSV_QUOTE_ITEMS,' in content
    assert 'conflict = InlineRadioChoice([' in content


def test_actual_csv_export_settings_editor_offscreen():
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QLabel, QWidget
    from app.ui.dialogs import InlineRadioChoice, SettingsPage
    app=QApplication.instance() or QApplication(['reportflow-csv-export-test'])
    page=SettingsPage('csv_row_export', STEP_TEMPLATES['csv_row_export'])
    try:
        page.set_available_columns(['Aktenbarcode','Kartonbarcode','Dateiname'])
        selector=page.widgets['filename_column']
        assert isinstance(selector, QComboBox)
        assert selector.count() == 4
        selector.setCurrentIndex(selector.findData('Aktenbarcode'))
        result=page.value()
        assert result['filename_column']=='Aktenbarcode'
        assert result['selected_columns']==['Aktenbarcode','Kartonbarcode','Dateiname']
        assert result['selected_columns_order']==['Aktenbarcode','Kartonbarcode','Dateiname']
        assert result['quote_character']=='"'
        assert result['duplicate_names']=='number'
        names = page.widgets['duplicate_names']
        assert isinstance(names, InlineRadioChoice)
        assert names.count() == 3
        assert [names._buttons[i].text() for i in range(3)] == [
            'Automatisch nummerieren', 'Vorhandene Datei überschreiben',
            'Bei Namenskonflikt abbrechen',
        ]
        assert names.layout().count() == 4  # 3 radio buttons + horizontal stretch
        assert [names.findData(code) for code in ('number', 'overwrite', 'abort')] == [0, 1, 2]
        for choice in ('overwrite', 'abort', 'number'):
            names.setCurrentIndex(names.findData(choice))
            assert page.value()['duplicate_names'] == choice
        assert result['delimiter_mode']=='semicolon'
        # No custom delimiter editor is offered, but standard choices remain.
        assert 'custom_delimiter' not in page.widgets
        combo=page.widgets['delimiter_mode']
        assert combo.findData('custom') == -1
        assert combo.count() == 4
        combo.setCurrentIndex(combo.findData('pipe'))
        assert page.value()['delimiter_mode'] == 'pipe'
        encoding = page.widgets['encoding']
        header = page.widgets['header_mode']
        assert isinstance(encoding, InlineRadioChoice) and encoding.count() == 1
        assert encoding.currentText() == 'UTF-8 mit BOM'
        assert not encoding.isEnabled()
        assert isinstance(header, InlineRadioChoice) and header.count() == 1
        assert header.currentText() == 'Vorhanden' and not header.isEnabled()
        assert page.value()['encoding'] == 'utf-8-sig'
        assert page.value()['header_mode'] == 'first_row'
        assert isinstance(combo, InlineRadioChoice) and combo.isEnabled()
        assert isinstance(page.widgets['quote_character'], InlineRadioChoice)
        assert page.widgets['quote_character'].isEnabled()
        combo.setCurrentIndex(combo.findData('semicolon'))
        assert page.value()['delimiter_mode'] == 'semicolon'
        assert 'custom_delimiter' not in page.value()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_csv_export_is_terminal_sink_not_a_red_unconsumed_result():
    from app.core.scenario_analysis import unused_result_refs
    scenario = {"steps": [
        {"id": "import", "type": "csv_load", "output": "src", "inputs": {}},
        {"id": "csv", "type": "csv_row_export", "output": "exported",
         "inputs": {"source": "src"}},
    ]}
    assert unused_result_refs(scenario) == []
    step_chain = Path("app/ui/step_chain.py").read_text(encoding="utf-8")
    assert 'if step_type in {"excel_export", "csv_row_export", "csv_table_export"}:' in step_chain
    assert 'if step_type_key in {"excel_export", "csv_row_export", "csv_table_export"}:' in step_chain
