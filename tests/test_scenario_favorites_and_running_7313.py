"""Scenario bookmarks and run attention, without changing scenario revisions."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.paths import AppPaths
from app.storage import ScenarioRepository


def _repo(root: Path) -> ScenarioRepository:
    data = root / "data"
    scenarios = data / "scenarios"
    logs = root / "logs"
    scenarios.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    return ScenarioRepository(
        AppPaths(
            app_dir=root,
            data_dir=data,
            scenarios_dir=scenarios,
            logs_dir=logs,
            portable_mode=True,
        )
    )


def test_favorite_persists_in_ui_state_without_scenario_revision(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Zebra")
    sid = str(scenario["id"])
    original = repo.scenario_dir(sid).joinpath("scenario.json").read_bytes()
    versions_before = tuple(sorted(repo.versions_dir(sid).iterdir()))
    assert repo.scenario_is_favorite(sid) is False
    assert repo.set_scenario_favorite(sid, True) is True
    assert repo.set_scenario_favorite(sid, True) is False
    assert repo.scenario_is_favorite(sid) is True
    assert ScenarioRepository(repo.paths).scenario_is_favorite(sid) is True
    assert repo.scenario_dir(sid).joinpath("scenario.json").read_bytes() == original
    assert tuple(sorted(repo.versions_dir(sid).iterdir())) == versions_before
    assert repo.set_scenario_favorite(sid, False) is True
    assert repo.scenario_is_favorite(sid) is False


def test_favorite_and_ready_attention_flags_can_coexist(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Attention")
    sid = str(scenario["id"])
    repo.ensure_ready_report_view_baseline(sid, None)
    assert repo.set_scenario_favorite(sid, True)
    report = {"id": "run_1", "status": "success"}
    assert repo.ready_report_is_unseen(sid, report)
    assert repo.mark_ready_report_viewed(sid, report)
    assert repo.scenario_is_favorite(sid)
    state = json.loads(repo.scenario_ui_state_path(sid).read_text(encoding="utf-8"))
    assert state["favorite"] is True
    assert state["viewed_ready_run_id"] == "run_1"
    assert not repo.ready_report_is_unseen(sid, report)


def test_favorite_independent_of_lock_and_copy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scenario = repo.create_scenario("Alpha")
    sid = str(scenario["id"])
    scenario["locked"] = True
    repo.save_scenario(scenario)
    assert repo.set_scenario_favorite(sid, True)
    assert repo.scenario_is_favorite(sid)
    copied = repo.duplicate_scenario(sid, "Alpha Kopie")
    assert not repo.scenario_is_favorite(str(copied["id"]))
    assert repo.scenario_is_favorite(sid)


def test_unknown_scenario_cannot_be_favorited(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    with pytest.raises(FileNotFoundError):
        repo.set_scenario_favorite("scenario_unknown", True)


def test_running_background_and_favorites_divider_contract() -> None:
    source = (Path(__file__).resolve().parents[1] / "app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'SCENARIO_RUNNING_BACKGROUND = "#FFF2C7"' in source
    assert 'background = SCENARIO_RUNNING_BACKGROUND' in source
    assert 'self._favorites_separator.setFixedHeight(2)' in source
    assert 'QColor("#000000")' in source
    assert 'status_row.addWidget(self.favorite_button' in source
    assert 'card.favorite_requested.connect(self.toggle_scenario_favorite_by_id)' in source
    assert 'self._sort_scenario_tiles()' in source


def test_gui_running_colors_star_and_search_divider(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6", reason="Requires Qt widgets and GUI event delivery")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow, ScenarioCard, SCENARIO_RUNNING_BACKGROUND
    app = QApplication.instance() or QApplication([])
    repo = _repo(tmp_path)
    repo.create_scenario("Alpha")
    repo.create_scenario("Beta")
    favorite = repo.create_scenario("Zebra")
    assert repo.set_scenario_favorite(favorite["id"], True)
    main_window = MainWindow(repository=repo, paths=repo.paths)
    try:
        main_window.resize(1220, 800)
        main_window.show()
        app.processEvents()
        cards = [tile for tile in main_window._scenario_tiles if isinstance(tile, ScenarioCard)]
        assert [c.search_name for c in cards] == ["Zebra", "Alpha", "Beta"]
        assert main_window._favorites_separator.isVisible()
        assert cards[0].favorite_button.isChecked()
        assert cards[0].favorite_button.geometry().x() > cards[0].status_label.geometry().x()
        assert cards[0].favorite_button.accessibleName() == "Aus Favoriten entfernen"
        beta = main_window._scenario_cards[next(sid for sid,c in main_window._scenario_cards.items() if c.search_name == "Beta")]
        beta.update_content("Beta", "-", "Wird ausgeführt", editable=False, locked=False,
                            can_start=False, can_stop=True)
        assert SCENARIO_RUNNING_BACKGROUND in beta.styleSheet()
        beta.set_ready_unseen(True)
        assert SCENARIO_RUNNING_BACKGROUND in beta.styleSheet()
        beta.update_content("Beta", "-", "Erfolgreich", editable=True, locked=False,
                            can_start=True, can_stop=False)
        assert "#D8EBD3" in beta.styleSheet()
        main_window.scenario_search.setText("Zebra")
        app.processEvents()
        assert not main_window._favorites_separator.isVisible()
        main_window.scenario_search.clear()
        app.processEvents()
        assert main_window._favorites_separator.isVisible()
        cards[0].favorite_button.click()
        app.processEvents()
        assert not repo.scenario_is_favorite(favorite["id"])
        assert not main_window._favorites_separator.isVisible()
    finally:
        main_window.close()
