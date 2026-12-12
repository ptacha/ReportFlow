"""A configured XML task exports every selected field beyond the old sample."""
from __future__ import annotations

from copy import deepcopy
from structure_gui_wait import refresh_structure


def test_editor_to_excel_preserves_late_repeat_and_source_metadata(tmp_path):
    from PySide6.QtWidgets import QApplication
    from openpyxl import load_workbook
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.schema import infer_step_schema, recalculate_scenario_schemas
    from app.storage import ScenarioRepository
    from app.task_catalog import STEP_TEMPLATES
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication(['xml-complete-export'])
    source = tmp_path / 'xml'
    source.mkdir()
    for index in range(31):
        extra = '<Value>second</Value><Quelldatei>XML content</Quelldatei>' if index == 30 else ''
        (source / f'{index:03}.xml').write_text(
            f'<Root><Id>{index:03}</Id><Value>first</Value>{extra}</Root>', encoding='utf-8')
    settings = deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(source_directory=str(source), recursive=False, prefix_to_remove='Root')
    page = SettingsPage('xml_read', settings)
    try:
        refresh_structure(page)
        saved = page.value()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
    assert saved['discovered_xml_paths'] == ['Id', 'Value[0]', 'Value[1]', 'Quelldatei']
    saved['rejected_output'] = 'rejected'
    xml = {'id': 'xml', 'type': 'xml_read', 'name': 'XML', 'output': 'xml_data',
           'inputs': {}, 'settings': saved}
    selected = infer_step_schema(xml, {})
    assert '_Service.Quelldatei' in selected
    target = tmp_path / 'complete.xlsx'
    export = {'id': 'excel', 'name': 'Excel', 'type': 'excel_export', 'output': 'report',
              'inputs': {'source': 'xml_data'}, 'settings': {
                  'output_file_name': str(target), 'overwrite': True, 'include_run_info': False,
                  'sheets': [{'input': 'source', 'sheet_name': 'XML', 'selected_columns': selected}],
              }}
    scenario = {'id': 'xml_complete', 'name': 'XML complete', 'options': {}, 'steps': [xml, export]}
    recalculate_scenario_schemas(scenario)
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario)
    try:
        run = runner.run()
        assert run['status'] == 'success', run.get('error')
        assert runner.warnings == []
        book = load_workbook(target, read_only=True, data_only=True)
        try:
            rows = list(book['XML'].values)
            assert list(rows[0]) == selected
            records = [dict(zip(rows[0], values)) for values in rows[1:]]
            assert len(records) == 31
            assert [row['_Service.Quelldatei'] for row in records] == [f'{i:03}.xml' for i in range(31)]
            assert records[30]['Value[0]'] == 'first'
            assert records[30]['Value[1]'] == 'second'
            assert records[30]['Quelldatei'] == 'XML content'
        finally:
            book.close()
    finally:
        runner.close()
