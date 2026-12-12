"""Behavioral XML editor regressions: saved values and complete schemas."""
from __future__ import annotations

import copy

import pytest
from structure_gui_wait import refresh_structure, wait_for_structure


@pytest.fixture
def xml_page():
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication(['xml-roundtrip-test'])
    pages = []

    def create(settings=None, **values):
        configured = copy.deepcopy(STEP_TEMPLATES['xml_read'] if settings is None else settings)
        configured.update(values)
        page = SettingsPage('xml_read', configured)
        pages.append(page)
        return page

    yield create
    for page in pages:
        page.close()
        page.deleteLater()
    app.processEvents()


def test_xml_custom_separator_and_missing_value_preserve_spaces_on_save(xml_page):
    page = xml_page(multiple_mode='join', separator_mode='custom', missing_value_mode='custom')
    page.widgets['separator_custom'].setText(' | ')
    page.widgets['missing_value_custom'].setText(' fehlt ')
    saved = page.value()
    assert saved['separator_custom'] == ' | '
    assert saved['missing_value_custom'] == saved['missing_value'] == ' fehlt '

    reopened = xml_page(saved)
    assert reopened.widgets['separator_custom'].text() == ' | '
    assert reopened.widgets['missing_value_custom'].text() == ' fehlt '
    assert reopened.value()['separator_custom'] == ' | '
    assert reopened.value()['missing_value'] == ' fehlt '


def test_xml_reopen_keeps_qualified_column_roles_when_element_order_changes(tmp_path, xml_page):
    from xml.etree import ElementTree as ET
    from app.xml_structure import XmlStructure, flatten_xml, flattened_row

    source = tmp_path / 'a.xml'
    source.write_text('<Root xmlns:a="urn:a" xmlns:b="urn:b">'
                      '<a:Code>A</a:Code><b:Code>B</b:Code></Root>', encoding='utf-8')
    page = xml_page(source_directory=str(tmp_path), recursive=False, prefix_to_remove='Root')
    refresh_structure(page)
    saved = page.value()
    current = '<Root xmlns:a="urn:a" xmlns:b="urn:b"><b:Code>B2</b:Code><a:Code>A2</a:Code></Root>'
    source.write_text(current, encoding='utf-8')
    reopened = xml_page(saved)
    refresh_structure(reopened)
    actual = reopened.value()
    structure = XmlStructure.from_contract(actual['xml_structure_contract'])
    values, _ = flatten_xml(ET.fromstring(current))
    row = flattened_row(values, structure, prefix=actual['prefix_to_remove'])
    assert row['Code'] == 'A2'
    assert row['Code_2'] == 'B2'


def test_xml_reopen_preserves_known_schema_when_current_batch_is_malformed(tmp_path, xml_page):
    source = tmp_path / 'a.xml'
    source.write_text('<Home><Order><Id>001</Id></Order></Home>', encoding='utf-8')
    page = xml_page(source_directory=str(tmp_path), recursive=False, prefix_to_remove='Home.Order')
    refresh_structure(page)
    saved = page.value()
    source.write_text('<Home><Order></Home>', encoding='utf-8')
    reopened = xml_page(saved)
    refresh_structure(reopened)
    actual = reopened.value()
    assert actual['discovered_xml_paths'] == saved['discovered_xml_paths']
    assert actual['xml_structure_contract'] == saved['xml_structure_contract']
    assert actual['prefix_to_remove'] == 'Home.Order'
    assert actual['xml_structure_checked'] is True


def test_xml_new_tag_cannot_take_over_saved_source_filename_column(tmp_path, xml_page):
    from app.schema import infer_step_schema

    source = tmp_path / 'a.xml'
    source.write_text('<Root><Id>001</Id></Root>', encoding='utf-8')
    page = xml_page(source_directory=str(tmp_path), recursive=False, prefix_to_remove='Root')
    refresh_structure(page)
    saved = page.value()
    source.write_text('<Root><Id>001</Id><Quelldatei>XML data</Quelldatei></Root>', encoding='utf-8')
    reopened = xml_page(saved)
    refresh_structure(reopened)
    actual = reopened.value()
    assert actual['discovered_xml_paths'] == ['Id', 'Quelldatei']
    schema = infer_step_schema({'type': 'xml_read', 'settings': actual}, {})
    assert 'Quelldatei' in schema
    assert '_Service.Quelldatei' in schema
    reopened.widgets['include_attributes'].setChecked(True)
    wait_for_structure(reopened)
    changed = reopened.value()
    assert changed['prefix_to_remove'] == 'Root'
    assert changed['discovered_xml_paths'] == ['Id', 'Quelldatei']
    changed_schema = infer_step_schema({'type': 'xml_read', 'settings': changed}, {})
    assert 'Quelldatei' in changed_schema and '_Service.Quelldatei' in changed_schema


def test_xml_switching_attributes_off_removes_attribute_columns(tmp_path, xml_page):
    (tmp_path / 'a.xml').write_text('<Root><Id value="attribute">001</Id></Root>', encoding='utf-8')
    page = xml_page(source_directory=str(tmp_path), recursive=False, include_attributes=True,
                    prefix_to_remove='Root')
    refresh_structure(page)
    assert any('@value' in name for name in page.value()['discovered_xml_paths'])
    page.widgets['include_attributes'].setChecked(False)
    wait_for_structure(page)
    assert not any('@value' in name for name in page.value()['discovered_xml_paths'])
    assert page.value()['prefix_to_remove'] == 'Root'
    assert page.value()['discovered_xml_paths'] == ['Id']
    page.widgets['include_attributes'].setChecked(True)
    wait_for_structure(page)
    assert page.value()['prefix_to_remove'] == 'Root'
    assert 'Id' in page.value()['discovered_xml_paths']
    assert 'Id.@value' in page.value()['discovered_xml_paths']
    mode = page.widgets['structure_mode']
    mode.setCurrentIndex(mode.findData('flexible'))
    wait_for_structure(page)
    assert page.value()['prefix_to_remove'] == 'Root'
    assert 'Id' in page.value()['discovered_xml_paths']


def test_xml_offline_open_preserves_prefix_columns_and_contract(tmp_path, xml_page):
    folder = tmp_path / 'source'
    folder.mkdir()
    source = folder / 'order.xml'
    xml = '<Home><Order><Id>001</Id><Value>10</Value></Order></Home>'
    source.write_text(xml, encoding='utf-8')
    page = xml_page(source_directory=str(folder), recursive=False, prefix_to_remove='Home.Order')
    refresh_structure(page)
    saved = page.value()
    source.unlink()
    folder.rmdir()

    reopened = xml_page(saved)
    refresh_structure(reopened, ready=True, status='error')
    prefix = reopened.widgets['prefix_to_remove']
    assert prefix.currentData() == 'Home.Order'
    assert 'Home.Order' in prefix.currentText()
    assert not prefix.isEnabled()
    assert reopened.structure_ready()
    offline_saved = reopened.value()
    assert offline_saved['prefix_to_remove'] == 'Home.Order'
    assert offline_saved['discovered_xml_paths'] == ['Id', 'Value']
    assert offline_saved['xml_structure_contract'] == saved['xml_structure_contract']

    folder.mkdir()
    source.write_text(xml, encoding='utf-8')
    refresh_structure(reopened)
    assert prefix.isEnabled()
    assert prefix.currentData() == 'Home.Order'
    prefix.setCurrentIndex(prefix.findData(''))
    unshortened = reopened.value()
    assert unshortened['prefix_to_remove'] == ''
    assert unshortened['discovered_xml_paths'] == ['Home.Order.Id', 'Home.Order.Value']


def test_xml_discovery_samples_25_files_and_previews_five(tmp_path, xml_page, monkeypatch):
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.schema import infer_step_schema
    from app.storage import ScenarioRepository
    from app.ui import dialogs
    from app.xml_structure import XmlStructure

    xml_paths = []
    extra_fields = {
        24: '<Value>20</Value><Quelldatei>XML name</Quelldatei>',
        30: '<Late>outside the settings sample</Late>',
    }
    for number in range(31):
        path = tmp_path / f'{number:02}.xml'
        extra = extra_fields.get(number, '')
        path.write_text(f'<Home><Order><Id>{number:03}</Id><Value>10</Value>{extra}</Order></Home>', encoding='utf-8')
        xml_paths.append(path)
    page = xml_page(source_directory=str(tmp_path), recursive=False, prefix_to_remove='Home.Order')
    frames = []

    class Preview:
        def __init__(self, title, frame, *args, **kwargs):
            frames.append(frame)

        def show(self):
            return 0

    monkeypatch.setattr(dialogs, 'SourceTablePreviewDialog', Preview)
    original_bytes = {path.name: path.read_bytes() for path in xml_paths}
    page._queue_csv_structure(show_preview=True)
    result = wait_for_structure(page)
    saved = page.value()
    assert result['files'] == result['accepted_files'] == 25
    assert result['rejected_files'] == 0
    assert saved['xml_structure_partial'] is True and saved['xml_structure_checked'] is False
    assert 'Weitere Spalten' in page.widgets['xml_structure_status'].text()
    assert not page._csv_structure_panel.isVisible()
    assert {path.name: path.read_bytes() for path in xml_paths} == original_bytes
    assert saved['discovered_xml_paths'] == ['Id', 'Value[0]', 'Value[1]', 'Quelldatei']
    assert len(frames) == 1 and len(frames[0]) == 5
    assert frames[0]['Id'].tolist() == ['000', '001', '002', '003', '004']
    assert frames[0]['Value[0]'].tolist() == ['10'] * 5
    assert frames[0]['Value[1]'].tolist() == [''] * 5
    assert XmlStructure.from_contract(saved['xml_structure_contract']).layout(prefix='Home.Order')[0] == saved['discovered_xml_paths']
    schema = infer_step_schema({'type': 'xml_read', 'settings': saved}, {})
    assert 'Quelldatei' in schema and '_Service.Quelldatei' in schema
    assert len(schema) == len(set(schema))

    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    step = {'id': 'xml', 'name': 'XML', 'type': 'xml_read', 'output': 'xml_data', 'inputs': {}, 'settings': saved}
    runner = ScenarioRunner(ScenarioRepository(paths), paths, {'id': 'settings_sample', 'steps': [step], 'options': {}})
    try:
        rows = runner._xml_read(step).value.head(32)
        assert len(rows) == 31
        assert rows.iloc[30][['Id', 'Late']].tolist() == ['030', 'outside the settings sample']
    finally:
        runner.close()


def test_xml_folder_strict_reference_uses_casefold_order(tmp_path, xml_page, monkeypatch):
    later = tmp_path / 'Z.xml'
    first = tmp_path / 'b.xml'
    later.write_text('<Alien><Code>other</Code></Alien>', encoding='utf-8')
    first.write_text('<Home><Order><Id>001</Id></Order></Home>', encoding='utf-8')
    page = xml_page(source_directory=str(tmp_path), recursive=False, structure_mode='strict')
    result = refresh_structure(page)
    assert result['files'] == 2 and result['accepted_files'] == result['rejected_files'] == 1
    assert page._xml_structure.root_tag == 'Home'
    assert page.value()['discovered_xml_paths'] == ['Home.Order.Id']


def test_xml_checkpoint_discovery_preserves_table_row_order(tmp_path, xml_page, monkeypatch):
    import pandas as pd
    from app.disk_table import RunTableStore
    from app.system_columns import VOLLSTAENDIGER_PFAD
    first = tmp_path / 'Z.xml'
    later = tmp_path / 'b.xml'
    first.write_text('<Alien><Code>first</Code></Alien>', encoding='utf-8')
    later.write_text('<Home><Order><Id>001</Id></Order></Home>', encoding='utf-8')
    page = xml_page(structure_mode='strict')
    database = tmp_path / 'files.sqlite3'
    store = RunTableStore(database)
    try:
        table = store.new_name('files')
        store.append_frame(table, pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(first), str(later)]}))
    finally:
        store.close()
    monkeypatch.setattr(page, '_selected_source_output_option', lambda: {
        'value': 'file_list', 'checkpoint_database': str(database), 'checkpoint_table': table,
    })
    result = refresh_structure(page)
    assert result['files'] == 2 and result['accepted_files'] == result['rejected_files'] == 1
    assert page._xml_structure.root_tag == 'Alien'
    assert page.value()['discovered_xml_paths'] == ['Alien.Code']


def test_xml_requests_complete_checkpoint_when_saved_preview_is_limited(tmp_path, xml_page, monkeypatch):
    import pandas as pd
    from app.disk_table import RunTableStore
    from app.system_columns import VOLLSTAENDIGER_PFAD
    from app.task_catalog import STEP_TEMPLATES

    source = tmp_path / 'xml'
    source.mkdir()
    first = source / 'first.xml'
    first.write_text('<Home><Id>1</Id></Home>', encoding='utf-8')
    (source / 'late.xml').write_text('<Home><Id>2</Id><Late>complete</Late></Home>', encoding='utf-8')
    checkpoint = tmp_path / 'partial.sqlite3'
    store = RunTableStore(checkpoint)
    try:
        table = store.new_name('files')
        store.append_frame(table, pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(first)]}))
    finally:
        store.close()
    page = xml_page(structure_mode='flexible')
    option = {'value': 'files', 'checkpoint_database': str(checkpoint),
              'checkpoint_table': table, 'checkpoint_limited': True}
    monkeypatch.setattr(page, '_selected_source_output_option', lambda: option)
    data = tmp_path / 'data'
    (data / 'scenarios').mkdir(parents=True)
    (data / 'logs').mkdir()
    settings = copy.deepcopy(STEP_TEMPLATES['file_list'])
    settings.update(source_directory=str(source), recursive=False, owner_mode='never', include_extensions=['.xml'])
    context = {'reference': 'files', 'scenario': {
        'id': 'complete_xml_files', 'name': 'Complete XML files', 'options': {'parallel_workers': 1},
        'steps': [{'id': 'list', 'name': 'Files', 'type': 'file_list', 'inputs': {},
                   'output': 'files', 'settings': settings}],
    }, 'paths': {'app_dir': str(tmp_path), 'data_dir': str(data),
                 'scenarios_dir': str(data / 'scenarios'), 'logs_dir': str(data / 'logs'),
                 'portable_mode': True}}
    page._csv_upstream_provider = lambda reference: context
    result = refresh_structure(page)
    assert result['files'] == result['accepted_files'] == 2
    assert 'Home.Late' in page.value()['discovered_xml_paths']
    assert result['selected_output_checkpoint']['checkpoint_limited'] is False
    assert result['selected_output_checkpoint']['checkpoint_database'] != str(checkpoint)


def test_xml_only_invalid_files_can_save_checked_diagnostic_output(tmp_path, xml_page, monkeypatch):
    from app.ui import dialogs

    folder = tmp_path / 'bad'
    folder.mkdir()
    (folder / 'bad.xml').write_text('<Home><Order></Home>', encoding='utf-8')
    page = xml_page(source_directory=str(folder), recursive=False)
    refresh_structure(page)
    assert page.structure_ready()
    saved = page.value()
    assert saved['xml_structure_checked'] is True
    assert saved['discovered_xml_paths'] == []
    assert isinstance(saved['xml_structure_contract'], dict)
    assert saved['rejected_output']

    warnings = []
    monkeypatch.setattr(dialogs.QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    dialog = dialogs.StepDialog({'id': 'xml', 'name': 'XML', 'type': 'xml_read',
                                 'output': 'data', 'inputs': {}, 'settings': saved}, [], tmp_path)
    try:
        wait_for_structure(dialog._settings_pages['xml_read'])
        assert dialog._validate_all_settings()
        assert dialog.value()['settings']['xml_structure_checked'] is True
        assert warnings == []
        dialog_page = dialog._settings_pages['xml_read']
        empty_for_dialog = tmp_path / 'no_xml'
        empty_for_dialog.mkdir()
        dialog_page.widgets['source_directory'].edit.setText(str(empty_for_dialog))
        assert not dialog._validate_all_settings()
        assert warnings
    finally:
        dialog.close()
        dialog.deleteLater()

    empty = tmp_path / 'empty'
    empty.mkdir()
    page.widgets['source_directory'].edit.setText(str(empty))
    assert not page.structure_ready()
    refresh_structure(page, ready=False, status='error')
    changed = page.value()
    assert not changed.get('xml_structure_checked')
    assert not changed['discovered_xml_paths']
    assert 'xml_structure_contract' not in changed


def test_xml_changing_source_invalidates_saved_contract(tmp_path, xml_page):
    (tmp_path / 'a.xml').write_text('<Home><Id>1</Id></Home>', encoding='utf-8')
    page = xml_page(source_directory=str(tmp_path), recursive=False)
    refresh_structure(page)
    assert page.value()['xml_structure_contract']
    page.widgets['source_directory'].edit.setText(str(tmp_path / 'other'))
    changed = page.value()
    assert changed['discovered_xml_paths'] == []
    assert 'xml_structure_contract' not in changed
    assert not page.structure_ready()
