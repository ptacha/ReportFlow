from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_scroll_content_ignores_transient_horizontal_size_hints():
    source = (ROOT / "app" / "ui" / "step_chain.py").read_text(encoding="utf-8")
    assert "self.container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)" in source
    assert "self.container.setMinimumWidth(0)" in source
    assert "self.setWidgetResizable(True)" in source
    assert "self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)" in source
