"""Regression coverage for deleted Excel columns, network failures and durable logs."""
from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from app.core.failure_logging import write_failure_log
from app.core.run_logging import RunLoggingMixin
from app.core.scenario_analysis import analyze_scenario
from app.core.scenario_validation import validate_scenario
from app.excel_column_sync import sync_excel_export_columns
from app.schema import recalculate_scenario_schemas


def scenario_example():
    return {"id": "test", "name": "Test", "steps": [
        {"id": "src", "name": "Quelle", "type": "csv_load", "inputs": {}, "output": "table",
         "settings": {"file": "test.csv", "discovered_columns": ["A", "B"], "selected_columns": ["A", "B"]}},
        {"id": "excel", "name": "Excel", "type": "excel_export", "output": "export",
         "inputs": {"source": "table"},
         "settings": {"output_file_name": "report.xlsx", "sheets": [{"input": "source", "sheet_name": "Daten",
             "selected_columns": ["A", "B"], "selected_columns_order": ["B", "A"],
             "rename_columns": {"A": "Erstes Feld", "B": "Zweites Feld"}}]}},
    ]}


def test_stale_excel_fields_removed_without_selecting_new_ones():
    scenario = scenario_example()
    scenario["steps"][0]["settings"]["selected_columns"] = ["A"]
    issues = sync_excel_export_columns(scenario)
    excel_sheet = scenario["steps"][1]["settings"]["sheets"][0]
    assert issues == [("Excel", "Daten", ["B"])]
    assert excel_sheet["selected_columns"] == ["A"]
    assert excel_sheet["selected_columns_order"] == ["A"]
    assert excel_sheet["rename_columns"] == {"A": "Erstes Feld"}
    recalculate_scenario_schemas(scenario)
    assert scenario["steps"][1]["schema"] == ["Erstes Feld"]
    assert not sync_excel_export_columns(scenario)


def test_all_deleted_excel_columns_do_not_turn_into_export_everything():
    scenario = scenario_example()
    scenario["steps"][0]["settings"]["selected_columns"] = ["C"]
    # No selected column is available after the upstream schema change.
    issues = sync_excel_export_columns(scenario)
    sheet = scenario["steps"][1]["settings"]["sheets"][0]
    assert len(issues) == 1
    assert sheet["selected_columns"] == []
    assert sheet["rename_columns"] == {}
    assert any("mindestens eine Spalte" in issue for issue in validate_scenario(scenario))


def test_deleted_producer_ref_remains_visible_to_dependency_validation():
    scenario = scenario_example()
    scenario["steps"][1]["inputs"] = {"source": "deleted-table"}
    assert sync_excel_export_columns(scenario) == []
    assert scenario["steps"][1]["settings"]["sheets"][0]["selected_columns"] == ["A", "B"]
    assert any("noch nicht erzeugte Ergebnistabelle" in issue for issue in validate_scenario(scenario))


def test_network_unavailable_is_preflight_error_without_file_execution():
    scenario = {"steps": [{"id": "source", "name": "Quelle", "type": "csv_merge", "inputs": {},
                           "output": "table", "settings": {"source_directory": r"\\server\offline\folder"}}]}
    with patch("app.core.scenario_analysis._probe_network_source", return_value=("unavailable", "VPN getrennt")):
        issues = analyze_scenario(scenario, require_export=False)
    assert any(issue.code == "network_source_unavailable" and issue.severity == "error" for issue in issues)


def test_preflight_error_log_is_written_to_scenario_logs(tmp_path):
    log = write_failure_log(tmp_path / "scenarios" / "s1" / "logs", "Szenariopruefung", [
        "Quelle\tERROR\tNetzwerkquelle ist nicht erreichbar",
    ])
    assert log and log.is_file()
    assert "Netzwerkquelle ist nicht erreichbar" in log.read_text(encoding="utf-8")
    assert log.parent.name == "logs"


def test_error_report_cannot_initialize_sqlite_while_handling_error(tmp_path):
    class Stub(RunLoggingMixin):
        scenario_id = "scenario"
        scenario = {"name": "Fehler"}
        run_id = "run_test"
        current_step_index = 0
        current_source_label = "\\\\server\\offline"
        table_store = None
        error_log_path = tmp_path / "error.log"
        def _store(self):
            raise AssertionError("must not initialize SQLite while writing an error report")

    Stub()._write_error_report(OSError("VPN getrennt"))
    text = (tmp_path / "error.log").read_text(encoding="utf-8")
    assert "VPN getrennt" in text
    assert '"pipeline_database": ""' in text


def test_excel_editor_hides_deleted_upstream_column_and_keeps_no_selection():
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    import pytest
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage
    app = QApplication.instance() or QApplication([])
    settings = {'output_file_name': 'report.xlsx', 'sheets': [
        {'input': 'source', 'sheet_name': 'Daten', 'selected_columns': ['Alt'],
         'selected_columns_order': ['Alt'], 'rename_columns': {'Alt': 'Neu'}}]}
    page = SettingsPage('excel_export', settings)
    try:
        page.set_available_columns([], excel_sources=[{
            'input_name': 'source', 'reference': 'table', 'label': 'Tabelle', 'columns': ['Aktuell'],
        }])
        chosen = page.widgets['excel_selected_columns']
        assert chosen.values() == [], 'Removed Excel columns must not become implicitly selected'
        names = [chosen.table.item(row, 0).text() for row in range(chosen.table.rowCount())]
        assert names == ['Aktuell']
        configs = page.excel_source_configs()['source']
        assert configs['selected_columns'] == []
        assert configs['rename_columns'] == {}
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_unknown_schema_keeps_stored_excel_selection_for_later_recovery():
    scenario = scenario_example()
    # Simulate a source whose columns could not be discovered (offline share).
    scenario["steps"][0]["settings"]["discovered_columns"] = []
    scenario["steps"][0]["settings"]["selected_columns"] = []
    assert sync_excel_export_columns(scenario) == []
    excel_sheet = scenario["steps"][1]["settings"]["sheets"][0]
    assert excel_sheet["selected_columns"] == ["A", "B"]


def test_excel_editor_does_not_erase_choices_while_network_schema_unknown():
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    import pytest
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage
    app = QApplication.instance() or QApplication([])
    settings = {'output_file_name': 'report.xlsx', 'sheets': [
        {'input': 'source', 'sheet_name': 'Daten', 'selected_columns': ['Gespeichert'],
         'selected_columns_order': ['Gespeichert'], 'rename_columns': {'Gespeichert': 'Ausgabe'}}]}
    page = SettingsPage('excel_export', settings)
    try:
        page.set_available_columns([], excel_sources=[{
            'input_name': 'source', 'reference': 'table', 'label': 'Offline-Quelle', 'columns': [],
        }])
        selected = page.widgets['excel_selected_columns']
        assert selected.values() == []
        assert selected.table.rowCount() == 0
        configs = page.excel_source_configs()['source']
        assert configs['selected_columns'] == ['Gespeichert']
        assert configs['rename_columns'] == {'Gespeichert': 'Ausgabe'}
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_missing_source_during_execution_stops_before_excel_and_saves_error_log(tmp_path):
    from app.paths import AppPaths
    from app.storage import ScenarioRepository
    from app.runner import ScenarioRunner
    from app.task_catalog import STEP_TEMPLATES
    import copy
    paths = AppPaths(tmp_path, tmp_path / 'data', tmp_path / 'data/scenarios', tmp_path / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    repo = ScenarioRepository(paths)
    source_settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    source_settings.update(file=str(tmp_path / 'unreachable.csv'), discovered_columns=['A'], selected_columns=['A'])
    excel_settings = copy.deepcopy(STEP_TEMPLATES['excel_export'])
    excel_settings.update(output_file_name='export.xlsx', overwrite=True, sheets=[
        {'input': 'source', 'sheet_name': 'Ergebnis', 'selected_columns': ['A'], 'rename_columns': {}}
    ])
    scenario = {'id': 'offline_source', 'name': 'Offline', 'steps': [
        {'id': 'read', 'name': 'Quelle', 'type': 'csv_load', 'inputs': {}, 'output': 'source', 'settings': source_settings},
        {'id': 'excel', 'name': 'Excel', 'type': 'excel_export', 'inputs': {'source': 'source'}, 'output': 'done', 'settings': excel_settings},
    ]}
    runner = ScenarioRunner(repo, paths, scenario, run_id='offline_source_test')
    try:
        result = runner.run()
        assert result['status'] == 'error', result
        assert result['steps'][0]['status'] == 'error'
        assert result['steps'][1]['status'] == 'skipped'
        assert not (repo.results_dir(scenario['id']) / 'export.xlsx').exists()
        assert Path(result['error_log']).is_file()
        assert 'unreachable' in Path(result['error_log']).read_text(encoding='utf-8')
    finally:
        runner.close()
