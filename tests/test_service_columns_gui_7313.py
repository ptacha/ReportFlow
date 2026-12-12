"""Service names are visible and preserve business-column selections in editors."""
from __future__ import annotations

import copy

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from app.core.data_audit import AUDIT_RESULT_COLUMN_DEFAULT
from app.models import new_step
from app.schema import infer_step_schema
from app.system_columns import (
    ARCHIVPFAD, DATEINAME, FILE_LIST_SCHEMA, PFAD_IM_ARCHIV,
    QUELLBLATT, QUELLDATEI, QUELLPFAD, QUELLTABELLE, VOLLSTAENDIGER_PFAD,
    service_column_name,
)
from app.task_catalog import STEP_TEMPLATES
from app.ui.dialogs import SettingsPage, StepDialog


@pytest.fixture
def gui():
    app = QApplication.instance() or QApplication(['service-column-editors'])
    widgets = []

    def keep(widget):
        widgets.append(widget)
        return widget

    yield app, keep
    for widget in reversed(widgets):
        widget.close()
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize('task_type', ['csv_load', 'csv_merge', 'excel_load', 'mdb_load', 'xml_read'])
def test_metadata_checkbox_labels_show_actual_service_names(gui, task_type):
    page = gui[1](SettingsPage(task_type, copy.deepcopy(STEP_TEMPLATES[task_type])))
    expected = {'add_source_file_column': QUELLDATEI, 'add_source_path_column': QUELLPFAD}
    if task_type == 'excel_load':
        expected['add_source_sheet_column'] = QUELLBLATT
    if task_type == 'mdb_load':
        expected['add_source_table_column'] = QUELLTABELLE
    if task_type == 'xml_read':
        expected['add_archive_columns'] = f'{ARCHIVPFAD} / {PFAD_IM_ARCHIV}'
    for key, label in expected.items():
        assert page.widgets[key].text() == f'Zusatzspalte {label}'
        assert '_Service.' in label


@pytest.mark.parametrize('task_type', ['pdf_page_count', 'pdf_barcode_scan'])
def test_pdf_automatic_path_hint_uses_service_column(gui, task_type):
    page = gui[1](SettingsPage(task_type, copy.deepcopy(STEP_TEMPLATES[task_type])))
    selector = page.widgets['path_column']
    assert selector.itemText(0) == f'Automatisch ({VOLLSTAENDIGER_PFAD})'
    page.set_available_columns(list(FILE_LIST_SCHEMA))
    assert selector.itemText(0) == f'Automatisch ({VOLLSTAENDIGER_PFAD})'
    assert selector.findData(VOLLSTAENDIGER_PFAD) >= 0


@pytest.mark.parametrize('task_type', ['csv_load', 'excel_load', 'mdb_load', 'csv_merge'])
def test_predicted_metadata_schema_reserves_unselected_business_headers(gui, task_type):
    dialog = gui[1](StepDialog(new_step('file_list'), []))
    settings = {
        'discovered_columns': ['ID', 'Quelldatei', QUELLDATEI, '_service.quellpfad'],
        'selected_columns': ['ID', 'Quelldatei'],
        'add_source_file_column': True, 'add_source_path_column': True,
    }
    expected = ['ID', 'Quelldatei', f'{QUELLDATEI}_2', f'{QUELLPFAD}_2']
    assert dialog._compute_schema(task_type, settings, {}) == expected
    assert infer_step_schema({'type': task_type, 'settings': settings}, {}) == expected


@pytest.mark.parametrize('task_type', ['csv_load', 'csv_merge', 'excel_load', 'mdb_load', 'xml_read'])
def test_metadata_labels_refresh_collision_aliases_and_preserve_business_headers(gui, task_type):
    raw = ['ID', 'Quelldatei', QUELLDATEI, '_service.quellpfad', ARCHIVPFAD]
    settings = copy.deepcopy(STEP_TEMPLATES[task_type])
    settings['discovered_columns'] = raw
    if task_type == 'xml_read':
        settings['discovered_xml_paths'] = raw
    page = gui[1](SettingsPage(task_type, settings))
    assert page.widgets['add_source_file_column'].text() == f'Zusatzspalte {QUELLDATEI}_2'
    assert page.widgets['add_source_path_column'].text() == f'Zusatzspalte {QUELLPFAD}_2'
    if task_type == 'xml_read':
        assert page.widgets['add_archive_columns'].text() == f'Zusatzspalte {ARCHIVPFAD}_2 / {PFAD_IM_ARCHIV}'
        assert page.value()['discovered_xml_paths'] == raw
    else:
        assert page.value()['discovered_columns'] == raw
    # The structure can change while its ready state remains unchanged.
    page._discovered_columns = raw + [f'{QUELLDATEI}_2']
    if task_type == 'xml_read':
        page.original['discovered_xml_paths'] = list(page._discovered_columns)
    page._set_structure_ready(page.structure_ready())
    assert page.widgets['add_source_file_column'].text() == f'Zusatzspalte {QUELLDATEI}_3'


@pytest.mark.parametrize('all_sheets', [True, False])
@pytest.mark.parametrize('explicit', [None, True, False])
def test_excel_sheet_metadata_default_matches_runtime(gui, all_sheets, explicit):
    settings = {'all_sheets': all_sheets, 'discovered_columns': ['ID', QUELLBLATT]}
    if explicit is not None:
        settings['add_source_sheet_column'] = explicit
    expected_enabled = all_sheets if explicit is None else explicit
    expected_schema = ['ID', QUELLBLATT] + ([f'{QUELLBLATT}_2'] if expected_enabled else [])
    page = gui[1](SettingsPage('excel_load', settings))
    checkbox = page.widgets['add_source_sheet_column']
    assert checkbox.isChecked() is expected_enabled
    assert checkbox.text() == f'Zusatzspalte {QUELLBLATT}_2'
    assert page.value()['add_source_sheet_column'] is expected_enabled
    dialog = gui[1](StepDialog(new_step('file_list'), []))
    assert dialog._compute_schema('excel_load', settings, {}) == expected_schema
    assert infer_step_schema({'type': 'excel_load', 'settings': settings}, {}) == expected_schema


def test_append_and_consolidation_service_names_match_runtime_schema(gui):
    dialog = gui[1](StepDialog(new_step('file_list'), []))
    schemas = {'first': ['ID', QUELLTABELLE, '_service.datenquellen'], 'second': ['ID', 'B']}
    dialog._schema_by_output = schemas
    inputs = {'source_1': 'first', 'source_2': 'second'}
    cases = [
        ('append_tables', {'add_source_table_column': True}, f'{QUELLTABELLE}_2'),
        ('multi_source_consolidate', {'add_source_proof_column': True}, '_Service.Datenquellen_2'),
    ]
    for task_type, settings, added in cases:
        computed = dialog._compute_schema(task_type, settings, inputs)
        assert computed[-1] == added
        assert computed == infer_step_schema({'type': task_type, 'inputs': inputs, 'settings': settings}, schemas)
        assert QUELLTABELLE in computed and '_service.datenquellen' in computed


def test_service_file_name_survives_downstream_sort_editor(gui):
    settings = copy.deepcopy(STEP_TEMPLATES['sort_rows'])
    settings['columns'] = [{'column': DATEINAME, 'ascending': True}]
    step = {'id': 'sort_service', 'name': 'Sort', 'type': 'sort_rows',
            'inputs': {'source': 'files'}, 'output': 'sorted', 'settings': settings}
    dialog = gui[1](StepDialog(step, [{'label': 'Files', 'value': 'files', 'schema': list(FILE_LIST_SCHEMA)}]))
    saved = dialog.value()
    assert saved['settings']['columns'] == [{'column': DATEINAME, 'ascending': True}]
    assert saved['schema'] == list(FILE_LIST_SCHEMA)


@pytest.mark.parametrize('name', ['BusinessAudit', 'Auditprobleme'])
def test_custom_audit_result_name_is_not_prefixed(gui, name):
    page = gui[1](SettingsPage('data_audit', {'result_column': name}))
    assert page.widgets['result_column'].text() == name
    assert page.value()['result_column'] == name
    assert service_column_name('Quelldatei') == QUELLDATEI


def test_new_audit_result_defaults_to_service_name_and_is_offered_downstream(gui):
    page = gui[1](SettingsPage('data_audit', {}))
    assert AUDIT_RESULT_COLUMN_DEFAULT == '_Service.Auditprobleme'
    assert page.widgets['result_column'].text() == AUDIT_RESULT_COLUMN_DEFAULT
    assert page.value()['result_column'] == AUDIT_RESULT_COLUMN_DEFAULT
    dialog = gui[1](StepDialog(new_step('file_list'), []))
    dialog._schema_by_output = {'source': ['ID']}
    settings = page.value()
    assert dialog._compute_schema('data_audit', settings, {'source': 'source'}) == ['ID', AUDIT_RESULT_COLUMN_DEFAULT]
    assert infer_step_schema({'type': 'data_audit', 'settings': settings, 'inputs': {'source': 'source'}},
                             {'source': ['ID']}) == ['ID', AUDIT_RESULT_COLUMN_DEFAULT]
