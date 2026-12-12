"""Windows output names and app-icon assets stay valid on every platform."""
from __future__ import annotations

import re
import struct
from pathlib import Path

import pytest

from app.excel_output_names import validate_excel_output_name
from app.core.output_directories import normalize_csv_subdirectory
from app.core.scenario_analysis import analyze_scenario
from app.tasks.excel_runtime import ExcelTaskRuntimeMixin

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", [
    'report?.xlsx', 'report*.xlsx', 'report|teil.xlsx', 'report<1>.xlsx',
    'teil"abc.xlsx', 'report:details.xlsx', 'report\n.xlsx', 'folder./report.xlsx',
    'folder /report.xlsx', 'CON.xlsx', 'con.txt.xlsx', 'nul.xlsx',
    'aux.xlsx', 'prn.xlsx', 'LPT1.xlsx', 'COM9.xlsx', 'COM¹.xlsx',
    'folder/CONOUT$.xlsx', 'folder/CONIN$.xlsx',
    'folder/', 'C:relative.xlsx', 'report.csv',
    'r' * 256 + '.xlsx', '\U0001f600' * 140 + '.xlsx',
])
def test_excel_rejects_unsafe_windows_names(name):
    with pytest.raises(ValueError):
        validate_excel_output_name(name)


@pytest.mark.parametrize("name", [
    'ergebnis_{datetime}.xlsx', 'ergebnis.xlsx', 'report',
    'Berichte/Report_2.xlsx', '{DATA_DIR}/Berichte/report_{datetime}.xlsx',
    r'C:\Reports\output.xlsx', r'\\server\share\output.xlsx',
    'Übersicht/Мета.xlsx', 'Reports/../Reports/final.xlsx',
])
def test_excel_accepts_existing_valid_path_formats(name):
    assert validate_excel_output_name(name) == name


@pytest.mark.parametrize("name", [
    'CON', 'CON.xlsx', 'nul', 'LPT2', 'COM³', 'AUX', 'CONIN$', 'CONOUT$',
    'bad:name', 'bad|name', 'trailing.', 'folder/part', '../other',
])
def test_csv_folders_reject_unsafe_windows_names(name):
    with pytest.raises(ValueError):
        normalize_csv_subdirectory(name)


def test_csv_trims_boundary_spaces_to_safe_name():
    assert normalize_csv_subdirectory('  Report  ') == 'Report'


def test_excel_preflight_rejects_bad_name_before_processing(tmp_path):
    scenario = {'id': 'bad', 'name': 'Bad filename', 'steps': [
        {'id': 'one', 'name': 'Excel', 'type': 'excel_export',
         'settings': {'output_file_name': 'CON.xlsx'}, 'inputs': {}}
    ]}
    problems = analyze_scenario(scenario, require_export=False, results_dir=tmp_path, check_local_paths=False)
    assert any(p.code == 'excel_output_name_invalid' for p in problems)


def test_direct_excel_runtime_rejects_bad_name_without_file_creation():
    # Validator runs first, even if output planning or the GUI were bypassed.
    runtime = ExcelTaskRuntimeMixin()
    with pytest.raises(ValueError, match='reserviert'):
        runtime._excel_export_output_path('NUL.xlsx')


def test_main_icon_assets_are_real_and_versioned():
    asset_dir = ROOT / 'app' / 'ui' / 'assets'
    png = (asset_dir / 'reportflow_icon.png').read_bytes()
    ico = (asset_dir / 'reportflow_icon.ico').read_bytes()
    assert png[:8] == b'\x89PNG\r\n\x1a\n'
    assert png[12:16] == b'IHDR'
    width, height, depth, color_type = struct.unpack_from('>IIBB', png, 16)
    assert width == height and width >= 1024
    assert depth == 8 and color_type == 6  # RGBA with transparency

    reserved, kind, count = struct.unpack_from('<HHH', ico)
    assert reserved == 0 and kind == 1
    directory_end = 6 + count * 16
    assert directory_end <= len(ico)
    sizes = set()
    for offset in range(6, directory_end, 16):
        width, height = ico[offset], ico[offset + 1]
        sizes.add((width or 256, height or 256))
        payload_length, payload_offset = struct.unpack_from('<II', ico, offset + 8)
        assert payload_length > 0
        assert directory_end <= payload_offset < payload_offset + payload_length <= len(ico)
    assert {(size, size) for size in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)} <= sizes
    assert b'--icon "app\\ui\\assets\\reportflow_icon.ico"' in (ROOT / 'build_windows.bat').read_bytes()


def test_runner_output_planning_rejects_invalid_excel_name(tmp_path):
    from app.core.execution import ScenarioValidationError
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository

    data = tmp_path / 'data'
    paths = AppPaths(tmp_path, data, data / 'scenarios', data / 'logs', True)
    repository = ScenarioRepository(paths)
    scenario = {'id': 'win_invalid', 'name': 'Windows invalid', 'steps': [
        {'id': 'excel', 'name': 'Excel', 'type': 'excel_export',
         'settings': {'output_file_name': 'bad?.xlsx'}, 'inputs': {}}
    ], 'options': {}}
    runner = ScenarioRunner(repository, paths, scenario, run_id='invalid_output_name')
    try:
        with pytest.raises(ScenarioValidationError, match='ungültige Zeichen'):
            runner._plan_and_reserve_outputs()
    finally:
        runner.close()
