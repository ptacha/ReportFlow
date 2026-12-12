"""Scenario card titles never show an icon for the barcode-scanning task."""
from __future__ import annotations

import os
from pathlib import Path

import pytest


def test_scenario_card_name_uses_full_width_and_has_no_barcode_marker():
    source = (Path(__file__).resolve().parents[1] / "app/ui/main_window.py").read_text(encoding="utf-8")
    assert 'layout.addWidget(self.name_label)' in source
    assert 'self.search_name = str(name or "")' in source
    assert 'display_name = (name or "Ohne Namen")[:SCENARIO_CARD_NAME_LIMIT]' in source
    assert 'ScenarioLoadMarker' not in source
    assert 'self.load_marker' not in source
    assert 'has_barcode_task' not in source
    assert 'has_barcode_scanning' not in source


def test_gui_scenario_card_no_longer_has_marker_and_preserves_name():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import ScenarioCard

    application = QApplication.instance() or QApplication([])
    card = ScenarioCard(
        "scenario-1", "PDF mit Barcodes", "-", "Noch nicht ausgeführt",
        editable=True, locked=False, can_start=True, can_stop=False,
    )
    try:
        card.show()
        application.processEvents()
        assert not hasattr(card, "load_marker")
        assert card.name_label.text() == "PDF mit Barcodes"
        assert card.search_name == "PDF mit Barcodes"
        assert card.width() == 350
        assert card.height() == 228

        original_x = card.name_label.mapTo(card, card.name_label.rect().topLeft()).x()
        card.update_content("Ohne Barcodes", "-", "Noch nicht ausgeführt",
                            editable=True, locked=False, can_start=True, can_stop=False)
        application.processEvents()
        assert card.name_label.text() == "Ohne Barcodes"
        assert card.search_name == "Ohne Barcodes"
        assert card.name_label.mapTo(card, card.name_label.rect().topLeft()).x() == original_x
    finally:
        card.close()


@pytest.mark.parametrize(
    ("name", "fits"),
    [
        ("ABC-Stadt_Dorf_Gemeinde_Namenvergleich_Hochladen", True),
        ("Namenvergleich_Stadt_Gemeinde_Hochladen_Archiv_2026", True),
        ("Anlage_🗃_Verzeichnis_Dorf_Gemeinde_Namenvergleich", True),
        ("W" * 100, False),
    ],
)
def test_scenario_card_wraps_long_names_within_the_title_area(name, fits):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import ScenarioCard

    application = QApplication.instance() or QApplication([])
    card = ScenarioCard(
        "scenario-wrap", name, "-", "Noch nicht ausgeführt",
        editable=True, locked=False, can_start=True, can_stop=False,
    )
    try:
        card.show()
        application.processEvents()
        label = card.name_label
        bounds = label.contentsRect()
        layout, elided = label._title_layout(bounds.width())
        assert 2 <= layout.lineCount() <= 4
        encoded = layout.text().encode("utf-16-le")
        lines = []
        for index in range(layout.lineCount()):
            line = layout.lineAt(index)
            assert line.naturalTextWidth() <= bounds.width()
            assert line.y() + line.height() <= bounds.height()
            start = line.textStart()
            end = start + line.textLength()
            lines.append(encoded[2 * start:2 * end].decode("utf-16-le").replace("\u200b", ""))
        if fits:
            assert elided is None
            assert lines[0].endswith("_")
            assert "".join(lines) == name
        else:
            assert elided.endswith("…")
            assert label.fontMetrics().horizontalAdvance(elided) <= bounds.width()
            assert name in card.toolTip()
        assert label.text() == card.search_name == name
        assert label.geometry().bottom() < card.bottom_title_separator.geometry().top()
        assert card.last_run_label.height() >= card.last_run_label.fontMetrics().height()
    finally:
        card.close()
