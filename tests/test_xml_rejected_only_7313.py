"""A checked XML source can export rejected files without accepted columns."""
from __future__ import annotations

from copy import deepcopy

import pytest
from openpyxl import load_workbook

from app.core.scenario_validation import validate_scenario
from app.core.schema_state import manual_structure_ready
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from tests.test_record_balance_7102 import excel


def xml_step(folder, *, checked=False):
    settings = deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(source_directory=str(folder), recursive=False,
                    discovered_xml_paths=[], rejected_output='xml_rejected')
    if checked:
        settings['xml_structure_checked'] = True
        settings['xml_structure_contract'] = {
            'root_tag': '', 'base_fields': [], 'keys': [], 'repeats': [],
        }
    return {
        'id': 'xml', 'name': 'XML', 'type': 'xml_read', 'output': 'xml_data',
        'inputs': {}, 'settings': settings,
    }


def test_checked_all_invalid_source_exports_rejected_files_with_real_runner(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'broken.xml').write_text('<Root><A></Root>', encoding='utf-8')
    (source / 'empty.xml').write_text('', encoding='utf-8')
    target = tmp_path / 'rejected.xlsx'
    scenario = {
        'id': 'xml_rejected_only', 'name': 'XML rejected only', 'options': {},
        'steps': [
            xml_step(source, checked=True),
            excel('export', target, {'source': 'xml_rejected'}, [
                ('source', 'Abgewiesen', ['_Service.Dateiname', '_Service.Dateipfad', '_Service.Grund']),
            ]),
        ],
    }
    recalculate_scenario_schemas(scenario)
    assert validate_scenario(scenario) == []
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='xml_rejected_only')
    try:
        result = runner.run()
        assert result['status'] in {'success', 'warning'}, result.get('error')
        assert runner.values['xml_data'].row_count == 0
        assert runner.values['xml_rejected'].row_count == 2
        workbook = load_workbook(target, read_only=True, data_only=True)
        try:
            rows = list(workbook['Abgewiesen'].values)
            assert rows[0] == ('_Service.Dateiname', '_Service.Dateipfad', '_Service.Grund')
            assert {row[0] for row in rows[1:]} == {'broken.xml', 'empty.xml'}
            assert all(row[1] and row[2] for row in rows[1:])
        finally:
            workbook.close()
    finally:
        runner.close()


@pytest.mark.parametrize('marker', [None, False, 'true', 'false', 1])
def test_empty_structure_without_explicit_check_is_not_ready(marker):
    settings = {'discovered_xml_paths': []}
    if marker is not None:
        settings['xml_structure_checked'] = marker
    assert not manual_structure_ready('xml_read', settings)
    assert manual_structure_ready('xml_read', {'xml_structure_checked': True})


def test_whitespace_only_discovery_does_not_make_xml_ready():
    assert not manual_structure_ready('xml_read', {'discovered_xml_paths': ['', '   ']})


@pytest.mark.parametrize('contents', [None, 'readme.txt'])
def test_empty_or_no_xml_source_remains_blocked_without_discovery(tmp_path, contents):
    folder = tmp_path / 'source'
    folder.mkdir()
    if contents:
        (folder / contents).write_text('not XML', encoding='utf-8')
    scenario = {'steps': [xml_step(folder)]}
    errors = validate_scenario(scenario, require_export=False)
    assert any('Automatische XML-Struktur' in error for error in errors)


def test_missing_source_is_blocked_even_with_checked_marker():
    scenario = {'steps': [xml_step('', checked=True)]}
    errors = validate_scenario(scenario, require_export=False)
    assert any('XML-Quelle fehlt' in error for error in errors)
