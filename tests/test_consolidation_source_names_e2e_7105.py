"""End-to-end three-source consolidation with separate columns and XLSX."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.paths import AppPaths
from app.provenance import visible_columns
from app.runner import ScenarioRunner
from app.schema import recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.system_columns import service_column_name


def csv_source(name, path, columns):
    settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    settings.update({"file": str(path), "delimiter": ";", "discovered_columns": columns, "selected_columns": columns})
    return {"id": name, "name": name, "type": "csv_load", "output": name, "inputs": {}, "settings": settings, "schema": columns}


@pytest.mark.parametrize('key_scope,result_rows,merged,excluded', [
    ('all', 4, 2, 0),
    ('common', 1, 2, 3),
])
def test_full_run_csv_to_source_named_excel(tmp_path, key_scope, result_rows, merged, excluded):
    tmp_path = tmp_path / key_scope
    tmp_path.mkdir()
    a = tmp_path / '1.csv'; b = tmp_path / '2.csv'; c = tmp_path / '3.csv'
    a.write_text('Dateiname;Status;Betrag\nA.pdf;Neu;120\nB.pdf;Alt;240\n', encoding='utf-8')
    b.write_text('Datei;Status;Seiten\nA.pdf;Pruefung;3\nC.pdf;Offen;7\n', encoding='utf-8')
    c.write_text('Filename;Status;Kommentar\nA.pdf;Fertig;Erledigt\nD.pdf;Neu;Warten\n', encoding='utf-8')
    options = copy.deepcopy(STEP_TEMPLATES['multi_source_consolidate'])
    options.update({
        'keys': [{'source_1': 'Dateiname', 'source_2': 'Datei', 'source_3': 'Filename'}],
        'prefix_source_columns': True,
        'merge_key_columns': True,
        'source_column_prefixes': {'source_1': 'Billing', 'source_2': 'PDFs', 'source_3': 'Referenzliste'},
        'key_scope': key_scope,
        'value_conflict': 'join_unique',
        'separator_mode': 'comma',
        'add_source_proof_column': True,
    })
    merge = {
        'id': 'merge', 'name': 'Konsolidierung', 'type': 'multi_source_consolidate',
        'output': 'result', 'inputs': {'source_1': 'a', 'source_2': 'b', 'source_3': 'c'},
        'settings': options,
    }
    expected = [
        'Dateiname', 'Billing.Status', 'Billing.Betrag', 'PDFs.Status', 'PDFs.Seiten',
        'Referenzliste.Status', 'Referenzliste.Kommentar', service_column_name('Datenquellen'),
    ]
    dest = tmp_path / 'named.xlsx'
    excel_options = copy.deepcopy(STEP_TEMPLATES['excel_export'])
    excel_options.update({
        'output_file_name': str(dest), 'overwrite': True, 'include_run_info': False,
        'sheets': [{'input': 'source', 'sheet_name': 'Ergebnis', 'selected_columns': expected, 'rename_columns': {}}],
    })
    export = {
        'id': 'export', 'name': 'Excel-Export', 'type': 'excel_export',
        'output': 'export', 'inputs': {'source': 'result'}, 'settings': excel_options,
    }
    scenario = {
        'id': f'source_named_{key_scope}', 'name': 'Source named integration', 'options': {},
        'steps': [
            csv_source('a', a, ['Dateiname', 'Status', 'Betrag']),
            csv_source('b', b, ['Datei', 'Status', 'Seiten']),
            csv_source('c', c, ['Filename', 'Status', 'Kommentar']),
            merge, export,
        ],
    }
    recalculate_scenario_schemas(scenario)
    assert merge['schema'] == expected
    assert export['schema'] == expected
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id='source_named')
    try:
        status = runner.run()
        assert status['status'] in ('success', 'warning'), status.get('error')
        result = runner.values['result']
        assert result.row_count == result_rows
        frame = result.head(20)
        assert visible_columns(list(frame.columns)) == expected
        assert frame.iloc[0]['Billing.Status'] == 'Neu'
        assert frame.iloc[0]['PDFs.Status'] == 'Pruefung'
        assert frame.iloc[0]['Referenzliste.Status'] == 'Fertig'
        balance = status['datensatzbilanz']
        assert balance['status'] == 'OK'
        report = balance['exports'][0]
        assert report['source_rows'] == 6
        assert report['rows'] == result_rows
        assert report['excluded'] == excluded
        assert report['unexplained'] == 0
        assert dest.exists()
        workbook = load_workbook(dest, read_only=True, data_only=True)
        try:
            sheet = workbook['Ergebnis']
            headers = [cell.value for cell in sheet[1]]
            assert headers == expected
            assert sum(1 for _ in sheet.values) == result_rows + 1
        finally:
            workbook.close()
    finally:
        runner.close()
