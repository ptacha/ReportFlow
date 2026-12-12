from pathlib import Path


def test_core_accent_contract_is_present():
    text = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert '3: "#0F6CBD"' in text
    assert '6: "#F57C00"' in text
    assert '9: "#111111"' in text
    assert "self._accent_color" in text
    assert "self._update_tab_accent()" in text
    assert 'background = SCENARIO_READY_UNSEEN_BACKGROUND if self._ready_unseen else "palette(base)"' in text
    assert 'f" background-color: {background};"' in text
    assert "border: {width}px solid rgba" in text


def test_card_core_accent_is_visible_but_translucent():
    text = Path("app/ui/main_window.py").read_text(encoding="utf-8")
    assert "alpha = 235 if self._selected else 175" in text
