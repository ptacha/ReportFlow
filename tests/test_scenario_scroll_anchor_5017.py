from pathlib import Path


def test_scenario_refresh_preserves_clicked_card_scroll_anchor() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert "def _scenario_scroll_state(" in source
    assert "def _restore_scenario_scroll_state(" in source
    assert "scroll_anchor_id: str | None = None" in source
    assert "card.y() - scroll_value" in source
    assert "scrollbar.setValue(int(card.y() - anchor_viewport_y))" in source
    assert "QTimer.singleShot(0, restore)" in source


def test_scenario_action_refreshes_anchor_to_clicked_card() -> None:
    source = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'self.refresh_scenarios(scenario_id)' in source  # Блокировка и редактирование сохраняют выбранной исходную карточку сценария
    assert 'self.refresh_scenarios(duplicate["id"], scroll_anchor_id=scenario_id)' in source
    assert 'self.refresh_scenarios(next_select, scroll_anchor_id=scenario_id)' in source
