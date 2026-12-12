from __future__ import annotations

import ast
import copy
import inspect
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.branding import APP_VERSION
from app.json_store import JsonStore
from app.models import new_scenario, new_step, step_processing_configuration
from app.paths import AppPaths
from app.scenario_versioning import scenario_content_fingerprint
from app.step_description import (
    TASK_DESCRIPTION_MAX_LENGTH,
    description_length_valid,
    limit_description,
    limit_scenario_descriptions,
)
from app.storage import ScenarioRepository
from app.texts_de import MSG_TASK_DESCRIPTION_TOO_LONG

ROOT = Path(__file__).resolve().parents[1]
LEGACY_TEXT = 'Alte Beschreibung\nПроверка 🙂 und Daten\n' * 40


def _repo(root: Path) -> ScenarioRepository:
    paths = AppPaths(root, root / 'data', root / 'data/scenarios', root / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(paths)


def _legacy(repo: ScenarioRepository, *, history: bool = True):
    """Create actual pre-limit data, without routing it through the current saver."""
    scenario = new_scenario('Alte Schrittbeschreibung')
    step = new_step()
    step['description'] = LEGACY_TEXT
    step['description_important'] = True
    scenario['steps'] = [step]
    scenario['scenario_revision'] = 7
    scenario['reportflow_version'] = '6.1.0.' + '8'
    scenario['last_saved_with_reportflow_version'] = scenario['reportflow_version']
    repo._ensure_structure(scenario['id'])
    primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
    JsonStore.write_atomic(primary, scenario)
    if history:
        JsonStore.write_atomic(repo.versions_dir(scenario['id']) / '000007_20261001120000.json', scenario, backup=False)
    return scenario, primary


def _history(repo, scenario):
    return sorted(repo.versions_dir(scenario['id']).glob('*.json'))


def test_release_and_validation_text_have_no_legacy_exception():
    assert APP_VERSION == '7.5.1.1'
    assert TASK_DESCRIPTION_MAX_LENGTH == 450
    assert list(inspect.signature(description_length_valid).parameters) == ['text']
    message = MSG_TASK_DESCRIPTION_TOO_LONG.format(limit=450)
    assert '450' in message and 'Leerzeichen' in message and 'Zeilenumbrüchen' not in message
    assert 'unverändert' not in message and not message.endswith('.')


@pytest.mark.parametrize('size', [0, 1, 449, 450, 451, 900, 10_000])
def test_strict_codepoint_boundary_for_old_and_new_text(size):
    text = '🙂' * size
    limited = limit_description(text)
    assert len(limited) == min(size, 450)
    assert limited == text[:450]
    assert description_length_valid(limited)
    assert description_length_valid(text) is (size <= 450)
    assert limit_description(limited) == limited
    assert '\ufffd' not in limited


def test_spaces_newlines_and_crlf_use_the_same_counter_as_the_editor():
    assert limit_description(' ' * 451) == ' ' * 450
    assert limit_description('\n' * 451) == ' ' * 450
    assert limit_description('A\r\nB\rC') == 'A B C'
    assert limit_description('X' * 449 + '\r\nEND') == 'X' * 449 + ' '
    assert limit_description(None) == ''


def test_normalization_changes_only_step_documentation_and_is_idempotent():
    scenario = {'steps': [new_step(), {'type': 'file_list'}, None]}
    scenario['steps'][0].update(description=LEGACY_TEXT, description_important=True)
    scenario['steps'][0]['settings']['text'] = LEGACY_TEXT
    processing = step_processing_configuration(copy.deepcopy(scenario['steps'][0]))
    original = copy.deepcopy(scenario)
    limit_scenario_descriptions(scenario)
    assert scenario['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert scenario['steps'][0]['description_important'] is True
    assert step_processing_configuration(scenario['steps'][0]) == processing
    assert scenario['steps'][1]['description'] == ''
    assert scenario['steps'][2] is None
    assert scenario_content_fingerprint({'steps': original['steps'][:1]}) != scenario_content_fingerprint({'steps': scenario['steps'][:1]})
    once = copy.deepcopy(scenario)
    limit_scenario_descriptions(scenario)
    assert scenario == once


@pytest.mark.parametrize('history', [False, True])
def test_legacy_load_caps_working_copy_and_save_creates_one_revision_preserving_original(tmp_path, history):
    repo = _repo(tmp_path)
    original, primary = _legacy(repo, history=history)
    primary_bytes = primary.read_bytes()
    backup_bytes = primary.with_suffix('.json.bak').read_bytes()
    historical_bytes = {p.name: p.read_bytes() for p in _history(repo, original)}
    loaded = repo.get_scenario(original['id'])
    listed = next(item for item in repo.list_scenarios() if item['id'] == original['id'])
    assert loaded['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert listed['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert loaded['steps'][0]['description_important'] is True
    assert primary.read_bytes() == primary_bytes  # Reading never overwrites raw data.
    assert primary.with_suffix('.json.bak').read_bytes() == backup_bytes
    assert {p.name: p.read_bytes() for p in _history(repo, original)} == historical_bytes
    repo.save_scenario(loaded)
    assert loaded['scenario_revision'] == 8
    assert len(_history(repo, loaded)) == 2
    assert JsonStore.read(_history(repo, loaded)[0])['steps'][0]['description'] == LEGACY_TEXT
    saved = JsonStore.read(primary)
    assert saved['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert saved == JsonStore.read(primary.with_suffix('.json.bak'))
    assert saved == JsonStore.read(_history(repo, loaded)[-1])
    for name, content in historical_bytes.items():
        assert (repo.versions_dir(loaded['id']) / name).read_bytes() == content
    repo.save_scenario(loaded)
    assert loaded['scenario_revision'] == 8 and len(_history(repo, loaded)) == 2


def test_programmatic_save_cannot_bypass_limit_or_resave_unchanged_overlong_text(tmp_path):
    repo = _repo(tmp_path)
    original, primary = _legacy(repo)
    repo.save_scenario(original)  # Even saving the unchanged original is strictly capped.
    assert len(original['steps'][0]['description']) == 450
    assert original['scenario_revision'] == 8
    original['steps'][0]['description'] = 'N' * 700
    repo.save_scenario(original)
    assert original['steps'][0]['description'] == 'N' * 450
    assert original['scenario_revision'] == 9
    assert JsonStore.read(primary)['steps'][0]['description'] == 'N' * 450
    original['steps'][0]['description'] = 'N' * 450 + 'extra'
    repo.save_scenario(original)
    assert original['scenario_revision'] == 9  # Rejected overflow creates no false revision.


def test_first_save_of_new_scenario_writes_only_bounded_descriptions(tmp_path):
    repo = _repo(tmp_path)
    scenario = new_scenario('Neuer Ablauf')
    scenario['steps'] = [dict(new_step(), description=LEGACY_TEXT, description_important=True)]
    repo.save_scenario(scenario)
    saved = JsonStore.read(repo.scenario_dir(scenario['id']) / 'scenario.json')
    assert saved['scenario_revision'] == 1
    assert saved['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert saved == JsonStore.read(_history(repo, scenario)[-1])


def test_legacy_backup_recovery_and_manual_snapshot_restore_cannot_restore_overlimit_working_text(tmp_path):
    repo = _repo(tmp_path)
    original, primary = _legacy(repo)
    old_snapshot = _history(repo, original)[0]
    old_snapshot_bytes = old_snapshot.read_bytes()
    primary.write_text('{damaged', encoding='utf-8')
    recovered = repo.get_scenario(original['id'])
    assert recovered['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    repo.save_scenario(recovered)
    recovered['steps'][0]['description'] = 'Neu'
    repo.save_scenario(recovered)
    assert recovered['scenario_revision'] == 9
    primary.write_bytes(old_snapshot_bytes)
    restored = repo.get_scenario(original['id'])
    assert restored['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert restored['steps'][0]['description_important'] is True
    repo.save_scenario(restored)
    assert restored['scenario_revision'] == 10
    assert JsonStore.read(_history(repo, restored)[-1])['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert old_snapshot.read_bytes() == old_snapshot_bytes


def test_data_move_and_scenario_copy_apply_same_limit_and_preserve_importance(tmp_path):
    repo = _repo(tmp_path / 'old')
    original, _ = _legacy(repo)
    original_snapshot_bytes = _history(repo, original)[0].read_bytes()
    shutil.copytree(repo.paths.data_dir, tmp_path / 'new/data')
    shutil.rmtree(tmp_path / 'old')
    moved = _repo(tmp_path / 'new')
    loaded = moved.get_scenario(original['id'])
    assert loaded['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert _history(moved, loaded)[0].read_bytes() == original_snapshot_bytes
    copied = moved.duplicate_scenario(loaded['id'], 'Kopie')
    assert copied['steps'][0]['description'] == limit_description(LEGACY_TEXT)
    assert copied['steps'][0]['description_important'] is True
    assert copied['scenario_revision'] == 1
    moved.save_scenario(loaded)
    assert loaded['scenario_revision'] == 8
    assert not (tmp_path / 'old').exists()


def test_active_ui_boundaries_use_the_limit_and_reset_bold_for_unmarked_cards():
    card_source = (ROOT / 'app/ui/step_chain.py').read_text(encoding='utf-8')
    assert 'self._description = limit_description(description)' in card_source
    assert 'description_font.setBold(self._description_important)' in card_source
    assert 'text.setFont(description_font)' in card_source
    assert '"#B42318" if self._description_important else "#666666"' in card_source
    assert 'background-color: #FFFFFF' in card_source
    editor_source = (ROOT / 'app/ui/description_edit.py').read_text(encoding='utf-8')
    assert '_initial_text' not in editor_source and '_editing_ceiling' not in editor_source
    assert 'super().setPlainText(limit_description(text))' in editor_source
    assert 'description_length_valid(self.toPlainText())' in editor_source
    dialog_source = (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    assert 'description = limit_description(self.description_edit.toPlainText())' in dialog_source


@pytest.mark.parametrize('size', [451, 900])
def test_real_validation_handler_rejects_any_oversized_value_even_if_editor_guard_is_bypassed(size):
    source = (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'StepDialog')
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == '_validate_all_settings')
    warnings = []
    text = 'x' * size
    namespace = {
        'QMessageBox': SimpleNamespace(warning=lambda *args: warnings.append(args)),
        'MSG_TASK_DESCRIPTION_TOO_LONG': MSG_TASK_DESCRIPTION_TOO_LONG,
        'VALIDATION_TITLE': 'Prüfung',
        'TASK_DESCRIPTION_MAX_LENGTH': TASK_DESCRIPTION_MAX_LENGTH,
    }
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(ROOT / 'app/ui/dialogs.py'), 'exec'), namespace)
    focused = []
    fake = SimpleNamespace(description_edit=SimpleNamespace(
        has_valid_length=lambda: description_length_valid(text),
        setFocus=lambda: focused.append(True),
    ))
    assert namespace['_validate_all_settings'](fake) is False
    assert focused == [True] and len(warnings) == 1
