"""Archive and favorite controls move existing cards between exclusive groups."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication, QMessageBox

from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.ui.main_window import MainWindow, ScenarioCard, SCENARIO_CARD_WIDTH


_APP = None


@pytest.fixture
def qt_app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


def _repo(root: Path) -> ScenarioRepository:
    data = root / "data"
    (data / "scenarios").mkdir(parents=True)
    (root / "logs").mkdir()
    return ScenarioRepository(AppPaths(root, data, data / "scenarios", root / "logs", True))


def _populate(repo, names_and_states):
    result = {}
    for name, state in names_and_states:
        scenario = repo.create_scenario(name)
        sid = str(scenario["id"])
        repo.set_scenario_organization(sid, state)
        result[name] = sid
    return result


def _show(repo, app, width=1220):
    window = MainWindow(repository=repo, paths=repo.paths)
    window.resize(width, 850)
    window.show()
    for _ in range(3):
        app.processEvents()
    # Window creation can precede the scroll viewport's final geometry. Hold
    # that geometry steady before comparing positions across a user action.
    window._relayout_scenario_grid()
    for _ in range(3):
        app.processEvents()
    return window


def _position(window, widget):
    index = window.scenario_grid.indexOf(widget)
    assert index >= 0, "Visible scenario tile is missing from the grid"
    return window.scenario_grid.getItemPosition(index)[:2]


def _visible_cards(window):
    return sorted((card for card in window._scenario_cards.values() if not card.isHidden()),
                  key=lambda card: _position(window, card))


def _create_tiles(window):
    return [tile for tile in window._scenario_tiles if not isinstance(tile, ScenarioCard)]


def _assert_mark(card, state):
    assert card.is_favorite is (state == "favorite")
    assert card.is_archived is (state == "archive")
    assert card.favorite_button.isChecked() is (state == "favorite")
    assert card.archive_button.isChecked() is (state == "archive")
    assert not (card.favorite_button.isChecked() and card.archive_button.isChecked())


def test_user_can_switch_directly_between_all_three_states_and_restart(tmp_path, qt_app):
    repo = _repo(tmp_path)
    ids = _populate(repo, [("Alpha", "regular"), ("Beta", "regular"), ("Zeta", "favorite")])
    sid = ids["Beta"]
    scenario_bytes = (repo.scenario_dir(sid) / "scenario.json").read_bytes()
    window = _show(repo, qt_app)
    try:
        window._select_scenario_by_id(ids["Alpha"])
        card = window._scenario_cards[sid]
        original_cards = dict(window._scenario_cards)
        for control, expected in ((card.archive_button, "archive"),
                                  (card.favorite_button, "favorite"),
                                  (card.favorite_button, "regular"),
                                  (card.archive_button, "archive"),
                                  (card.archive_button, "regular"),
                                  (card.favorite_button, "favorite"),
                                  (card.archive_button, "archive")):
            control.click()
            qt_app.processEvents()
            _assert_mark(card, expected)
            assert repo.scenario_organization(sid) == expected
            assert all(window._scenario_cards[key] is item for key, item in original_cards.items())
            assert str(window.current_scenario["id"]) == ids["Alpha"]
        assert [item.search_name for item in _visible_cards(window)] == ["Zeta", "Alpha", "Beta"]
        assert (repo.scenario_dir(sid) / "scenario.json").read_bytes() == scenario_bytes
    finally:
        window.close()

    reopened = _show(ScenarioRepository(repo.paths), qt_app)
    try:
        _assert_mark(reopened._scenario_cards[sid], "archive")
        assert [item.search_name for item in _visible_cards(reopened)] == ["Zeta", "Alpha", "Beta"]
    finally:
        reopened.close()


@pytest.mark.parametrize("mask", range(8))
def test_only_nonempty_scenario_groups_have_dividers_and_creation_stays_above_archive(tmp_path, qt_app, mask):
    repo = _repo(tmp_path)
    groups = [("favorite", "Favorite"), ("regular", "Ordinary"), ("archive", "Archived")]
    names = [(name, state) for bit, (state, name) in enumerate(groups) if mask & (1 << bit)]
    ids = _populate(repo, names)
    window = _show(repo, qt_app)
    try:
        visible = _visible_cards(window)
        assert [card.search_name for card in visible] == [name for name, _ in names]
        separators = [window._favorites_separator, window._archive_separator]
        assert sum(not line.isHidden() for line in separators) == max(0, len(names) - 1)
        assert bool(window._favorites_separator.isVisible()) is bool(mask & 1 and mask & 2)
        assert bool(window._archive_separator.isVisible()) is bool(mask & 4 and mask & 3)
        assert any(button.isVisible() for button in window._scenario_add_buttons)
        creators = _create_tiles(window)
        if ids:
            assert len(creators) == 1 and creators[0].isVisible()
            creator_position = _position(window, creators[0])
            for card in visible:
                if card.is_archived:
                    assert _position(window, card)[0] > creator_position[0]
                else:
                    assert _position(window, card) < creator_position
        for line in separators:
            if not line.isHidden():
                line_row = _position(window, line)[0]
                assert any(_position(window, card)[0] < line_row for card in visible)
                assert any(_position(window, card)[0] > line_row for card in visible)
    finally:
        window.close()


def test_search_removes_empty_groups_without_orphan_lines_and_preserves_selection(tmp_path, qt_app):
    repo = _repo(tmp_path)
    ids = _populate(repo, [("Shared Favorite", "favorite"), ("Shared Ordinary", "regular"),
                          ("Shared Archive", "archive"), ("Only Archived", "archive")])
    window = _show(repo, qt_app)
    try:
        window._select_scenario_by_id(ids["Shared Ordinary"])
        original_cards = dict(window._scenario_cards)
        for query, expected, count in (("Shared", ["Shared Favorite", "Shared Ordinary", "Shared Archive"], 2),
                                       ("Favorite", ["Shared Favorite"], 0),
                                       ("Archived", ["Only Archived"], 0),
                                       ("not present", [], 0),
                                       ("", ["Shared Favorite", "Shared Ordinary", "Only Archived", "Shared Archive"], 2)):
            window.scenario_search.setText(query)
            qt_app.processEvents()
            assert [card.search_name for card in _visible_cards(window)] == expected
            assert sum(line.isVisible() for line in (window._favorites_separator, window._archive_separator)) == count
            assert any(button.isVisible() for button in window._scenario_add_buttons)
            assert str(window.current_scenario["id"]) == ids["Shared Ordinary"]
            assert all(window._scenario_cards[key] is card for key, card in original_cards.items())
    finally:
        window.close()


def test_wrapping_keeps_alphabetical_groups_fixed_cards_and_aligned_icon_buttons(tmp_path, qt_app):
    repo = _repo(tmp_path)
    _populate(repo, [("Zebra Favorite", "favorite"), ("Alpha Favorite", "favorite"),
                     ("Zebra Ordinary", "regular"), ("Alpha Ordinary", "regular"),
                     ("Zebra Archived", "archive"), ("Alpha Archived", "archive")])
    window = _show(repo, qt_app)
    try:
        assert [card.search_name for card in _visible_cards(window)] == [
            "Alpha Favorite", "Zebra Favorite", "Alpha Ordinary", "Zebra Ordinary", "Alpha Archived", "Zebra Archived"]
        long_card = next(card for card in window._scenario_cards.values() if card.search_name == "Zebra Favorite")
        long_card.update_content("Zebra Favorite mit einem sehr langen Szenarionamen " * 3, "05.11.2026 17:30", "Wird ausgeführt",
                                 editable=False, locked=False, can_start=False, can_stop=True)
        expected_ids = [card.scenario_id for card in _visible_cards(window)]
        for width in (980, 1220, 1800, 980):
            window.resize(width, 850)
            for _ in range(3):
                qt_app.processEvents()
            window._relayout_scenario_grid()
            qt_app.processEvents()
            assert [card.scenario_id for card in _visible_cards(window)] == expected_ids
            for card in window._scenario_cards.values():
                assert card.width() == SCENARIO_CARD_WIDTH == 350
                assert card.favorite_button.size() == card.archive_button.size() == QSize(26, 26)
                assert card.favorite_button.iconSize() == card.archive_button.iconSize() == QSize(22, 22)
                assert not card.archive_button.icon().isNull()
                assert card.archive_button.accessibleName()
                assert card.favorite_button.geometry().top() == card.archive_button.geometry().top()
                assert not card.favorite_button.geometry().intersects(card.archive_button.geometry())
                assert card.favorite_button.geometry().right() < card.archive_button.geometry().left()
                assert card.archive_button.geometry().right() < card.archive_button.parentWidget().width()
            for line in (window._favorites_separator, window._archive_separator):
                assert line.isVisible() and line.height() == 2
                index = window.scenario_grid.indexOf(line)
                assert window.scenario_grid.getItemPosition(index)[3] == window._scenario_grid_columns
    finally:
        window.close()


class _RunningWorker:
    def isRunning(self):
        return True

    def isFinished(self):
        return False


@pytest.mark.parametrize("busy", ["locked", "running"])
def test_organization_is_available_without_replacing_selected_cards_or_workers(tmp_path, qt_app, busy):
    repo = _repo(tmp_path)
    ids = _populate(repo, [("Alpha", "regular"), ("Beta", "regular")])
    sid = ids["Beta"]
    if busy == "locked":
        scenario = repo.get_scenario(sid)
        scenario["locked"] = True
        repo.save_scenario(scenario)
    original = (repo.scenario_dir(sid) / "scenario.json").read_bytes()
    window = _show(repo, qt_app)
    try:
        window._select_scenario_by_id(ids["Alpha"])
        card = window._scenario_cards[sid]
        worker = _RunningWorker()
        if busy == "running":
            window.workers[sid] = worker
            window.execution_states[sid] = {"mode": "run", "completed": False}
            card.update_content("Beta", "-", "Wird ausgeführt", editable=False,
                                locked=False, can_start=False, can_stop=True)
        action_states = [button.isEnabled() for button in (card.start_button, card.stop_button,
                                                          card.edit_button, card.lock_button)]
        assert card.favorite_button.isEnabled() and card.archive_button.isEnabled()
        for control, state in ((card.archive_button, "archive"), (card.favorite_button, "favorite"),
                               (card.favorite_button, "regular")):
            control.click()
            qt_app.processEvents()
            _assert_mark(card, state)
            assert window._scenario_cards[sid] is card
            assert str(window.current_scenario["id"]) == ids["Alpha"]
            assert action_states == [button.isEnabled() for button in (card.start_button, card.stop_button,
                                                                      card.edit_button, card.lock_button)]
            if busy == "running":
                assert window.workers[sid] is worker
        assert (repo.scenario_dir(sid) / "scenario.json").read_bytes() == original
    finally:
        window.workers.clear()
        window.close()


@pytest.mark.parametrize("initial", ["regular", "favorite", "archive"])
def test_failed_save_restores_both_marks_without_moving_or_rebuilding_the_card(tmp_path, qt_app, monkeypatch, initial):
    repo = _repo(tmp_path)
    ids = _populate(repo, [("Alpha", "regular"), ("Beta", initial)])
    sid = ids["Beta"]
    window = _show(repo, qt_app)
    try:
        card = window._scenario_cards[sid]
        before = _position(window, card)
        raw = repo.scenario_ui_state_path(sid).read_bytes()
        warnings = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))

        def denied(*_args, **_kwargs):
            raise OSError("QA: UI-state write unavailable")

        monkeypatch.setattr(repo, "set_scenario_organization", denied)
        (card.favorite_button if initial == "archive" else card.archive_button).click()
        qt_app.processEvents()
        assert len(warnings) == 1
        _assert_mark(card, initial)
        assert window._scenario_cards[sid] is card
        assert _position(window, card) == before
        assert repo.scenario_ui_state_path(sid).read_bytes() == raw
    finally:
        window.close()


@pytest.mark.parametrize("initial", ["regular", "favorite", "archive"])
def test_save_and_recovery_read_failure_use_previous_marks_without_escaping_the_qt_slot(tmp_path, qt_app, monkeypatch, initial):
    import sys

    repo = _repo(tmp_path)
    ids = _populate(repo, [("Alpha", "regular"), ("Beta", initial)])
    sid = ids["Beta"]
    window = _show(repo, qt_app)
    try:
        card = window._scenario_cards[sid]
        before = _position(window, card)
        warnings, uncaught = [], []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
        monkeypatch.setattr(sys, "excepthook", lambda *args: uncaught.append(args))

        def denied(*_args, **_kwargs):
            raise OSError("QA: save and state read are unavailable")

        monkeypatch.setattr(repo, "set_scenario_organization", denied)
        monkeypatch.setattr(repo, "scenario_organization", denied)
        (card.favorite_button if initial == "archive" else card.archive_button).click()
        qt_app.processEvents()
        assert len(warnings) == 1 and not uncaught
        _assert_mark(card, initial)
        assert window._scenario_cards[sid] is card
        assert _position(window, card) == before
    finally:
        window.close()


@pytest.mark.parametrize("initial", ["regular", "favorite", "archive"])
def test_error_after_persisting_mark_reconciles_card_and_group_before_warning(tmp_path, qt_app, monkeypatch, initial):
    repo = _repo(tmp_path)
    ids = _populate(repo, [("Alpha", "regular"), ("Beta", initial),
                          ("Zeta", "favorite"), ("Omega", "archive")])
    sid = ids["Beta"]
    window = _show(repo, qt_app)
    try:
        card = window._scenario_cards[sid]
        expected = "favorite" if initial == "archive" else "archive"
        expected_names = (["Beta", "Zeta", "Alpha", "Omega"] if expected == "favorite"
                          else ["Zeta", "Alpha", "Beta", "Omega"])
        original_save = repo.set_scenario_organization
        warning_snapshots = []

        def warn(*_args):
            warning_snapshots.append(([item.search_name for item in _visible_cards(window)],
                                      card.favorite_button.isChecked(), card.archive_button.isChecked()))

        def saved_then_error(scenario_id, state):
            original_save(scenario_id, state)
            raise OSError("QA: failure reported after state was committed")

        monkeypatch.setattr(QMessageBox, "warning", warn)
        monkeypatch.setattr(repo, "set_scenario_organization", saved_then_error)
        (card.favorite_button if initial == "archive" else card.archive_button).click()
        qt_app.processEvents()
        assert warning_snapshots == [(expected_names, expected == "favorite", expected == "archive")]
        _assert_mark(card, expected)
        assert repo.scenario_organization(sid) == expected
        assert [item.search_name for item in _visible_cards(window)] == expected_names
        assert window._scenario_cards[sid] is card
    finally:
        window.close()
