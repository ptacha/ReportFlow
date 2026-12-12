from __future__ import annotations

import ast
import copy
import random
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.branding import APP_VERSION
from app.json_store import JsonStore
from app.models import new_step, step_processing_configuration
from app.paths import AppPaths
from app.scenario_versioning import ensure_scenario_version_metadata, scenario_content_fingerprint
from app.step_description import (
    TASK_DESCRIPTION_MAX_LENGTH, description_is_important, description_length_valid,
    description_overflow_span, limit_description, normalize_description, qt_text_position, python_text_position,
)
from app.storage import ScenarioRepository
from app.task_catalog import CREATABLE_TASK_TYPES
from app.texts_de import TASK_DESCRIPTION_LABEL, TASK_DESCRIPTION_IMPORTANT

ROOT = Path(__file__).resolve().parents[1]


def _repo(root):
    paths = AppPaths(root, root / 'data', root / 'data/scenarios', root / 'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(paths)


def _scenario(repo, text='Hinweis'):
    scenario = repo.create_scenario('Beschreibung')
    step = new_step()
    step['description'] = text
    scenario['steps'] = [step]
    repo.save_scenario(scenario)
    return scenario


def _limit(previous, current, limit=450, *, inserted_end=None):
    overflow = description_overflow_span(current, limit, len(current) if inserted_end is None else inserted_end)
    if overflow is None:
        return current
    start, end = overflow
    return current[:start] + current[end:]


def test_current_release_and_description_labels():
    assert APP_VERSION == '7.5.1.1'
    assert TASK_DESCRIPTION_LABEL == 'Schrittbeschreibung'
    assert TASK_DESCRIPTION_IMPORTANT == 'Wichtig'
    assert TASK_DESCRIPTION_MAX_LENGTH == 450


@pytest.mark.parametrize('task_type', CREATABLE_TASK_TYPES)
def test_new_tasks_default_to_nonimportant_empty_description(task_type):
    step = new_step(task_type)
    assert step['description'] == ''
    assert step['description_important'] is False
    assert 'description_important' not in step['settings']


@pytest.mark.parametrize('value', [None, False, 0, 1, 'false', 'true', '', [], {}])
def test_only_explicit_true_enables_important_description(value):
    assert not description_is_important(value)
    assert description_is_important(True)


def test_description_normalization_removes_all_hard_line_breaks():
    assert normalize_description('A\nB\rC\r\nD\u2028E\u2029F') == 'A B C D E F'
    assert limit_description('Erste Zeile\nZweite Zeile') == 'Erste Zeile Zweite Zeile'
    assert '\n' not in limit_description('A\n' * 300)
    assert '\r' not in limit_description('A\r' * 300)


def test_legacy_normalization_does_not_mutate_fingerprint_or_history(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
    scenario['steps'][0].pop('description_important')
    JsonStore.write_atomic(primary, scenario)
    snapshots = list(repo.versions_dir(scenario['id']).glob('*.json'))
    for path in snapshots:
        payload = JsonStore.read(path)
        for step in payload['steps']:
            step.pop('description_important', None)
        JsonStore.write_atomic(path, payload, backup=False)
    original_snapshots = {p.name: p.read_bytes() for p in snapshots}
    before = primary.read_bytes()
    loaded = repo.get_scenario(scenario['id'])
    assert loaded['steps'][0]['description_important'] is False
    assert primary.read_bytes() == before
    assert scenario_content_fingerprint(scenario) == scenario_content_fingerprint(loaded)
    repo.save_scenario(loaded)
    assert loaded['scenario_revision'] == scenario['scenario_revision']
    assert {p.name: p.read_bytes() for p in snapshots} == original_snapshots


def test_importance_revisions_backup_duplication_and_restore(tmp_path):
    repo = _repo(tmp_path)
    scenario = _scenario(repo)
    primary = repo.scenario_dir(scenario['id']) / 'scenario.json'
    revision = scenario['scenario_revision']
    snapshots = lambda: sorted(repo.versions_dir(scenario['id']).glob('*.json'))
    original_snapshot = snapshots()[-1].read_bytes()
    scenario['steps'][0]['description_important'] = True
    repo.save_scenario(scenario)
    assert scenario['scenario_revision'] == revision + 1
    saved = JsonStore.read(primary)
    assert saved['steps'][0]['description_important'] is True
    assert saved == JsonStore.read(snapshots()[-1])
    assert saved == JsonStore.read(primary.with_suffix('.json.bak'))
    count = len(snapshots())
    repo.save_scenario(scenario)
    assert len(snapshots()) == count
    copied = repo.duplicate_scenario(scenario['id'], 'Kopie')
    assert copied['steps'][0]['description_important'] is True
    primary.write_text('{broken', encoding='utf-8')
    recovered = repo.get_scenario(scenario['id'])
    assert recovered['steps'][0]['description_important'] is True
    primary.write_bytes(original_snapshot)
    restored = repo.get_scenario(scenario['id'])
    assert restored['steps'][0]['description_important'] is False
    repo.save_scenario(restored)
    assert restored['scenario_revision'] == revision + 2
    assert JsonStore.read(snapshots()[-1])['steps'][0]['description_important'] is False


def test_capped_description_and_importance_survive_moving_data(tmp_path):
    repo = _repo(tmp_path / 'old')
    text = 'Änderung\nПроверка 🙂\n' * 80
    scenario = _scenario(repo, text)
    scenario['steps'][0]['description_important'] = True
    repo.save_scenario(scenario)
    new_root = tmp_path / 'new'
    new_root.mkdir()
    shutil.copytree(repo.paths.data_dir, new_root / 'data')
    shutil.rmtree(tmp_path / 'old')
    new_repo = _repo(new_root)
    loaded = new_repo.get_scenario(scenario['id'])
    assert loaded['steps'][0]['description'] == limit_description(text)
    assert loaded['steps'][0]['description_important'] is True
    revision = loaded['scenario_revision']
    new_repo.save_scenario(loaded)
    assert loaded['scenario_revision'] == revision
    assert loaded['steps'][0]['description'] == limit_description(text)


def test_importance_changes_revision_but_not_processing_and_missing_false_are_equivalent():
    before = {'steps': [new_step()]}
    after = copy.deepcopy(before)
    after['steps'][0]['description_important'] = True
    assert scenario_content_fingerprint(before) != scenario_content_fingerprint(after)
    assert step_processing_configuration(before['steps'][0]) == step_processing_configuration(after['steps'][0])
    before['steps'][0].pop('description_important')
    after['steps'][0]['description_important'] = False
    assert scenario_content_fingerprint(before) == scenario_content_fingerprint(after)
    ensure_scenario_version_metadata(after)
    assert after['steps'][0]['description_important'] is False


@pytest.mark.parametrize('text', ['', 'x' * 449, 'x' * 450, '🙂' * 450, 'A\n' * 225])
def test_valid_lengths_include_spaces_newlines_and_unicode(text):
    assert description_length_valid(text)
    assert _limit('', text) == text


@pytest.mark.parametrize('text', ['x' * 451, '🙂' * 451, 'A\n' * 226])
def test_all_oversized_text_is_invalid_without_a_legacy_exception(text):
    assert not description_length_valid(text)
    assert len(_limit('', text)) == 450
    assert not description_length_valid(text[:-1] + 'Z')


def test_inserting_in_middle_preserves_existing_suffix_and_selection():
    old = 'A' * 220 + 'Z' * 220
    assert _limit(old, old[:220] + 'B' * 2000 + old[220:], inserted_end=2220) == 'A' * 220 + 'B' * 10 + 'Z' * 220
    old = 'L' * 100 + 'M' * 200 + 'R' * 150
    assert _limit(old, 'L' * 100 + 'N' * 500 + 'R' * 150, inserted_end=600) == 'L' * 100 + 'N' * 200 + 'R' * 150
    assert _limit('x' * 450, 'Q' + 'x' * 450, inserted_end=1) == 'x' * 450


def test_overflow_span_randomized_replacements_preserve_original_prefix_and_suffix():
    rng = random.Random(6108)
    alphabet = 'abcÄЖ🙂\n '
    for _ in range(2000):
        old = ''.join(rng.choices(alphabet, k=rng.randrange(451)))
        a = rng.randrange(len(old) + 1)
        b = rng.randrange(a, len(old) + 1)
        insertion = ''.join(rng.choices(alphabet, k=rng.randrange(900)))
        current = old[:a] + insertion + old[b:]
        expected = old[:a] + insertion[:450 - (len(old) - (b - a))] + old[b:]
        assert _limit(old, current, inserted_end=a + len(insertion)) == expected


def test_qt_positions_do_not_cut_a_unicode_surrogate_pair():
    assert qt_text_position('A🙂Ж\n') == 5
    assert python_text_position('A🙂Ж\n', 2) == 1
    assert python_text_position('A🙂Ж\n', 3) == 2
    assert python_text_position('A🙂Ж\n', 999) == 4
    current = '🙂' * 460
    start, end = description_overflow_span(current, 450, len(current))
    assert (qt_text_position(current[:start]), qt_text_position(current[:end])) == (900, 920)


def test_invalid_editing_ceiling_is_rejected():
    with pytest.raises(ValueError):
        description_overflow_span('', -1, 0)
    with pytest.raises(ValueError):
        description_overflow_span('new', 2, 0)


def test_checkbox_order_plain_text_styles_and_popup_removal_in_runtime():
    source = (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    assert source.index('description_layout.addWidget(self.description_edit)') < source.index('self.description_important_check = QCheckBox') < source.index('content_layout.addWidget(self._description_section')
    assert 'self.description_edit.setPlaceholderText' not in source
    assert '"description_important": self.description_important_check.isChecked()' in source
    cards = (ROOT / 'app/ui/step_chain.py').read_text(encoding='utf-8')
    assert '"#B42318" if self._description_important else "#666666"' in cards
    assert 'background-color: #FFFFFF' in cards
    assert 'description_important=description_is_important(step.get("description_important"))' in cards
    assert not (ROOT / 'app/ui/task_description.py').exists()
    for p in (ROOT / 'app').rglob('*.py'):
        text = p.read_text(encoding='utf-8')
        for removed in ('TaskDescriptionDialog', '_description_dialog', 'taskDescriptionButton', 'stepDescriptionHeading', 'TASK_DESCRIPTION_ACTION', 'TASK_DESCRIPTION_CLOSE'):
            assert removed not in text, (p, removed)


def test_changed_legacy_overlength_description_is_blocked_by_actual_save_validation():
    source = (ROOT / 'app/ui/dialogs.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'StepDialog')
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_validate_all_settings')
    warnings, focused = [], []
    from app.texts_de import MSG_TASK_DESCRIPTION_TOO_LONG, VALIDATION_TITLE
    ns = dict(QMessageBox=SimpleNamespace(warning=lambda *args: warnings.append(args)),
              MSG_TASK_DESCRIPTION_TOO_LONG=MSG_TASK_DESCRIPTION_TOO_LONG,
              VALIDATION_TITLE=VALIDATION_TITLE, TASK_DESCRIPTION_MAX_LENGTH=450)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(ROOT / 'app/ui/dialogs.py'), 'exec'), ns)
    fake = SimpleNamespace(description_edit=SimpleNamespace(has_valid_length=lambda: False, setFocus=lambda: focused.append(True)))
    assert ns['_validate_all_settings'](fake) is False
    assert len(warnings) == 1 and '450' in warnings[0][2]
    assert focused == [True]
