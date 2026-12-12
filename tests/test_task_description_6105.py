from __future__ import annotations

import ast
import copy
import shutil
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from app.branding import APP_VERSION
from app.json_store import JsonStore
from app.models import new_step, step_processing_configuration
from app.paths import AppPaths
from app.scenario_versioning import ensure_scenario_version_metadata, scenario_content_fingerprint, task_schema_version
from app.storage import ScenarioRepository
from app.step_description import limit_description
from app.task_catalog import CREATABLE_TASK_TYPES, STEP_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]
TEXT = 'Abgleich aktiver Verträge\nПроверка данных\n<kein HTML> & "Notizen"\nNur gültige Einträge'


def _repo(root: Path) -> ScenarioRepository:
    paths = AppPaths(root, root / 'data', root / 'data/scenarios', root / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(paths)


def _scenario(repo: ScenarioRepository):
    scenario = repo.create_scenario('Dokumentation')
    step = new_step('file_list', copy.deepcopy(STEP_TEMPLATES['file_list']))
    step['name'] = 'Quelle'
    scenario['steps'] = [step]
    repo.save_scenario(scenario)
    return scenario


def _snapshots(repo, scenario):
    return sorted(repo.versions_dir(scenario['id']).glob('*.json'))


def _method(name: str, globals_: dict | None = None):
    """Run the actual UI save-handler body without Qt, using explicit collaborators."""
    tree = ast.parse((ROOT / 'app/ui/main_window.py').read_text(encoding='utf-8'))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = {'step_processing_configuration': step_processing_configuration, **(globals_ or {})}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / 'app/ui/main_window.py'), 'exec'), namespace)
    return namespace[name]


@pytest.mark.parametrize('step_type', CREATABLE_TASK_TYPES)
def test_all_new_task_types_have_empty_optional_description(step_type):
    step = new_step(step_type)
    assert step['description'] == ''
    assert 'description' not in step['settings']
    assert step['schema_version'] == task_schema_version(step_type)


@pytest.mark.parametrize('empty', ['', None, ' \n\t'])
def test_missing_and_empty_descriptions_have_same_fingerprint(empty):
    old = {'id': 'old', 'steps': [{'id': 'one', 'type': 'file_list'}]}
    new = copy.deepcopy(old)
    new['steps'][0]['description'] = empty
    assert scenario_content_fingerprint(old) == scenario_content_fingerprint(new)
    assert 'description' not in old['steps'][0]


def test_nonempty_description_is_part_of_revision_identity():
    scenario = {'steps': [new_step()]}
    changed = copy.deepcopy(scenario)
    changed['steps'][0]['description'] = TEXT
    assert scenario_content_fingerprint(scenario) != scenario_content_fingerprint(changed)
    assert step_processing_configuration(scenario['steps'][0]) == step_processing_configuration(changed['steps'][0])


def test_legacy_load_and_unchanged_save_do_not_create_false_revision(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
    legacy = copy.deepcopy(scenario)
    legacy['steps'][0].pop('description')
    JsonStore.write_atomic(primary, legacy)
    for path in _snapshots(repo, scenario):
        snapshot = JsonStore.read(path)
        for step in snapshot['steps']:
            step.pop('description', None)
        JsonStore.write_atomic(path, snapshot, backup=False)
    original_bytes = primary.read_bytes()
    snapshot_bytes = {p.name: p.read_bytes() for p in _snapshots(repo, scenario)}
    loaded = repo.get_scenario(scenario['id'])
    listed = repo.list_scenarios()
    assert loaded['steps'][0]['description'] == ''
    assert listed[0]['steps'][0]['description'] == ''
    assert primary.read_bytes() == original_bytes
    repo.save_scenario(loaded)
    assert loaded['scenario_revision'] == legacy['scenario_revision']
    assert {p.name: p.read_bytes() for p in _snapshots(repo, scenario)} == snapshot_bytes
    assert JsonStore.read(primary)['steps'][0]['description'] == ''


def test_description_add_edit_remove_snapshots_backup_and_repeated_save(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    revision = scenario['scenario_revision']
    baseline = {p.name: p.read_bytes() for p in _snapshots(repo, scenario)}
    for expected in [TEXT, TEXT + '\nWeitere Erläuterung', '']:
        scenario['steps'][0]['description'] = expected
        repo.save_scenario(scenario)
        revision += 1
        assert scenario['scenario_revision'] == revision
        primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
        saved = JsonStore.read(primary)
        snapshot = JsonStore.read(_snapshots(repo, scenario)[-1])
        assert snapshot == saved
        assert saved['steps'][0]['description'] == limit_description(expected)
        assert saved['last_saved_with_reportflow_version'] == APP_VERSION
        assert primary.read_bytes() == primary.with_suffix('.json.bak').read_bytes()
        assert 'description' not in saved['steps'][0]['settings']
        repo.save_scenario(scenario)
        assert scenario['scenario_revision'] == revision
    for name, content in baseline.items():
        assert (repo.versions_dir(scenario['id']) / name).read_bytes() == content


def test_description_survives_scenario_copy_and_ids_change(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    scenario['steps'][0]['description'] = TEXT
    repo.save_scenario(scenario)
    copied = repo.duplicate_scenario(scenario['id'], 'Kopie')
    assert copied['steps'][0]['description'] == limit_description(TEXT)
    assert copied['steps'][0]['id'] != scenario['steps'][0]['id']
    assert copied['scenario_revision'] == 1


def test_description_is_restored_from_backup(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    scenario['steps'][0]['description'] = TEXT
    repo.save_scenario(scenario)
    primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
    primary.write_text('{broken', encoding='utf-8')
    restored = repo.get_scenario(scenario['id'])
    assert restored['steps'][0]['description'] == limit_description(TEXT)
    assert restored['scenario_revision'] == scenario['scenario_revision']
    assert JsonStore.read(primary)['steps'][0]['description'] == limit_description(TEXT)


def test_restoring_old_snapshot_without_description_creates_new_revision(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    snapshot = _snapshots(repo, scenario)[-1]
    legacy = JsonStore.read(snapshot)
    legacy['steps'][0].pop('description')
    JsonStore.write_atomic(snapshot, legacy, backup=False)
    baseline_bytes = snapshot.read_bytes()
    scenario['steps'][0]['description'] = TEXT
    repo.save_scenario(scenario)
    previous_revision = scenario['scenario_revision']
    primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
    shutil.copyfile(snapshot, primary)
    restored = repo.get_scenario(scenario['id'])
    assert restored['steps'][0]['description'] == ''
    repo.save_scenario(restored)
    assert restored['scenario_revision'] == previous_revision + 1
    assert snapshot.read_bytes() == baseline_bytes
    assert JsonStore.read(_snapshots(repo, scenario)[-1])['steps'][0]['description'] == ''


def test_data_move_preserves_description_literal_paths_and_revision_history(tmp_path):
    old = _repo(tmp_path / 'old')
    scenario = _scenario(old)
    text = TEXT + '\n' + str(old.paths.data_dir / 'document.txt') + '\n{DATA_DIR}/scenarios/example'
    scenario['steps'][0]['description'] = text
    old.save_scenario(scenario)
    snapshots = {p.name: p.read_bytes() for p in _snapshots(old, scenario)}
    shutil.copytree(old.paths.data_dir, tmp_path / 'new/data')
    shutil.rmtree(tmp_path / 'old')
    new = _repo(tmp_path / 'new')
    loaded = new.get_scenario(scenario['id'])
    assert loaded['steps'][0]['description'] == limit_description(text)
    new.save_scenario(loaded)
    assert loaded['scenario_revision'] == scenario['scenario_revision']
    assert {p.name: p.read_bytes() for p in _snapshots(new, scenario)} == snapshots
    assert not (tmp_path / 'old').exists()


@pytest.mark.parametrize('field,value', [('settings', {'source_directory': 'changed'}), ('inputs', {'source': 'other'}), ('type', 'csv_load'), ('output', 'other')])
def test_processing_changes_are_not_ignored(field, value):
    before = new_step()
    after = copy.deepcopy(before)
    after[field] = value
    assert step_processing_configuration(before) != step_processing_configuration(after)


def test_version_metadata_normalization_is_idempotent_and_does_not_edit_description():
    scenario = {'steps': [new_step()]}
    scenario['steps'][0]['description'] = TEXT
    ensure_scenario_version_metadata(scenario)
    before = copy.deepcopy(scenario)
    ensure_scenario_version_metadata(scenario)
    assert scenario == before
    assert scenario['steps'][0]['description'] == TEXT


@pytest.mark.parametrize('processing_changed', [False, True])
@pytest.mark.parametrize('documentation_field', ['description', 'description_important'])
def test_actual_save_handlers_preserve_preview_for_description_only(processing_changed, documentation_field):
    old_step = new_step()
    edited = copy.deepcopy(old_step)
    edited[documentation_field] = TEXT if documentation_field == 'description' else True
    if processing_changed:
        edited['settings']['source_directory'] = 'changed'
    calls = []
    fake = SimpleNamespace(
        _step_editor_active=True,
        _step_editor=SimpleNamespace(value=lambda: edited),
        _step_editor_row=0,
        _step_editor_is_new=False,
        current_scenario={'id': 'scenario', 'steps': [old_step]},
        _clear_step_editor=lambda: calls.append('editor_closed'),
        _clear_preview_results=lambda scenario_id: calls.append('preview_cleared'),
        repository=SimpleNamespace(save_scenario=lambda scenario: calls.append('saved')),
        refresh_steps=lambda row: calls.append('refreshed'),
        _update_scenario_card=lambda scenario_id: None,
        _update_scenario_card_selection=lambda scenario_id: None,
    )
    fake._save_current_scenario = MethodType(_method('_save_current_scenario', {'recalculate_scenario_schemas': lambda scenario: calls.append('recalculated')}), fake)
    _method('_save_step_editor')(fake)
    assert fake.current_scenario['steps'][0][documentation_field] == edited[documentation_field]
    assert ('preview_cleared' in calls) == processing_changed
    assert ('recalculated' in calls) == processing_changed
    assert calls.count('saved') == 1


def test_actual_task_duplication_preserves_description_without_aliasing():
    task = new_step()
    task['description'] = TEXT
    task['description_important'] = True
    fake = SimpleNamespace(
        _step_editor_active=False,
        _can_edit_current_scenario=lambda: True,
        _selected_step_row=lambda: 0,
        current_scenario={'steps': [task]},
        _unique_output_name=lambda name: name,
        _save_current_scenario=lambda **kwargs: None,
    )
    from app.models import new_id, unique_task_name
    _method('duplicate_step', {'copy': copy, 'new_id': new_id, 'unique_task_name': unique_task_name})(fake)
    original, copied = fake.current_scenario['steps']
    assert copied['description'] == TEXT
    assert copied['description_important'] is True
    assert copied['id'] != original['id']
    copied['description'] = 'Andere Beschreibung'
    assert original['description'] == TEXT


def test_common_description_editor_and_inline_only_plaintext_source():
    editor = (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    block = editor[editor.index('    def _build_settings_page('):editor.index('    def _activate_settings(')]
    assert block.index('content_layout.addWidget(self._settings_host') < block.index('self.description_edit = DescriptionEdit') < block.index('self._settings_bottom_spacer')
    assert not (ROOT / 'app/ui/task_description.py').exists()
    card = (ROOT / 'app/ui/step_chain.py').read_text(encoding='utf-8')
    assert 'text.setTextFormat(Qt.TextFormat.PlainText)' in card
    assert 'text.setText(self._description)' in card
    for removed in ('TaskDescriptionDialog', 'description_button', '_show_description', 'stepDescriptionHeading'):
        assert removed not in card


def test_documentation_does_not_change_actual_csv_to_excel_results(tmp_path):
    from app.runner import ScenarioRunner
    from app.excel_compat import import_openpyxl

    repo = _repo(tmp_path)
    source = tmp_path / 'source.csv'
    source.write_text('Code;Name\n001;Anna\n002;Berta\n', encoding='utf-8')
    scenario = repo.create_scenario('CSV-Test')
    load = new_step('csv_load', copy.deepcopy(STEP_TEMPLATES['csv_load']))
    load['name'] = 'CSV'
    load['schema'] = ['Code', 'Name']
    load['settings'].update(file=str(source), delimiter=';', discovered_columns=['Code', 'Name'], selected_columns=['Code', 'Name'])
    export = new_step('excel_export', copy.deepcopy(STEP_TEMPLATES['excel_export']))
    export['name'] = 'Excel'
    export['inputs'] = {'source': load['output']}
    export['settings'].update(output_file_name='result.xlsx', overwrite=True, include_run_info=False, sheets=[{'input': 'source', 'sheet_name': 'Ergebnis', 'selected_columns': ['Code', 'Name'], 'selected_columns_order': ['Code', 'Name'], 'rename_columns': {}}])
    scenario['steps'] = [load, export]
    values = []
    for number in (1, 2):
        if number == 2:
            for task in scenario['steps']:
                task['description'] = TEXT
                task['description_important'] = True
        repo.save_scenario(scenario)
        runner = ScenarioRunner(repo, repo.paths, scenario, run_id=f'run_description_{number}')
        try:
            result = runner.run()
        finally:
            runner.close()
        assert result['status'] == 'success'
        assert len(result['steps']) == 2
        assert result['scenario_revision'] == scenario['scenario_revision']
        book = import_openpyxl().load_workbook(repo.results_dir(scenario['id']) / 'result.xlsx')
        try:
            values.append(list(book['Ergebnis'].values))
            assert book['Ergebnis']['A2'].alignment.vertical == 'center'
        finally:
            book.close()
    assert values[0] == values[1] == [('Code', 'Name'), ('001', 'Anna'), ('002', 'Berta')]
