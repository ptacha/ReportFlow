"""CSV format examples must stay identical in the three task editors."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.task_catalog import STEP_TEMPLATES

DIALOGS_PATH = Path(__file__).resolve().parents[1] / "app/ui/dialogs.py"


def _literal_assignment(name: str):
    tree = ast.parse(DIALOGS_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"Missing {name}")


def test_shared_delimiter_and_quote_examples_are_defined_once():
    delimiters = _literal_assignment("DELIMITER_ITEMS")
    quotes = _literal_assignment("CSV_QUOTE_ITEMS")
    assert delimiters == [
        ("Semikolon ( ; )", ";"),
        ("Komma ( , )", ","),
        ("Tabulator", "\\t"),
        ("Senkrechter Strich ( | )", "|"),
    ]
    assert quotes == [
        ('Doppelte Anführungszeichen ( " )', '"'),
        ("Einfache Anführungszeichen ( ' )", "'"),
        ("Keine Anführungszeichen", ""),
    ]
    source = DIALOGS_PATH.read_text(encoding="utf-8")
    # Both import editors use the same source for choices. The export uses the
    # identical text while preserving its pre-existing mode identifiers.
    assert 'choice = InlineRadioChoice(DELIMITER_ITEMS,' in source
    assert source.count('quote = InlineRadioChoice(CSV_QUOTE_ITEMS,') == 3
    assert 'delimiter = InlineRadioChoice(CSV_ROW_EXPORT_DELIMITER_ITEMS, previous_mode)' in source
    assert 'quote = self._combo(CSV_QUOTE_ITEMS,' not in source
    assert source.count('self._csv_delimiter_selector(format_form)') == 2


def test_labels_and_saved_values_match_in_real_editors_when_qt_available():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage

    app = QApplication.instance() or QApplication(["reportflow-csv-format-examples"])
    pages = []
    try:
        for kind in ("csv_load", "csv_merge", "csv_row_export"):
            page = SettingsPage(kind, dict(STEP_TEMPLATES[kind]))
            pages.append(page)
        def options(widget):
            if hasattr(widget, "_items"):
                return list(widget._items)
            return [(widget.itemText(i), widget.itemData(i)) for i in range(widget.count())]

        single, merge, export = pages
        expected_separator_labels = [
            "Semikolon ( ; )", "Komma ( , )", "Tabulator", "Senkrechter Strich ( | )"
        ]
        expected_quotes = [
            'Doppelte Anführungszeichen ( " )',
            "Einfache Anführungszeichen ( ' )",
            "Keine Anführungszeichen",
        ]
        for page in (single, merge):
            assert page.widgets["csv_format_mode"].currentData() == "automatic"
            assert not page.widgets["delimiter"].isEnabled()
            assert not page.widgets["quote_character"].isEnabled()
            page.widgets["csv_format_mode"].setCurrentIndex(
                page.widgets["csv_format_mode"].findData("manual")
            )
            assert page.widgets["delimiter"].isEnabled()
            assert page.widgets["quote_character"].isEnabled()
            assert [label for label, _ in options(page.widgets["delimiter"])] == expected_separator_labels
            assert [value for _, value in options(page.widgets["delimiter"])] == [";", ",", "\\t", "|"]
            assert [label for label, _ in options(page.widgets["quote_character"])] == expected_quotes
            assert [value for _, value in options(page.widgets["quote_character"])] == ['"', "'", ""]
            assert page.value()["delimiter"] == ";"
            assert page.value()["quote_character"] == '"'
        assert [label for label, _ in options(export.widgets["delimiter_mode"])] == expected_separator_labels
        assert [value for _, value in options(export.widgets["delimiter_mode"])] == [
            "semicolon", "comma", "tab", "pipe"
        ]
        assert [label for label, _ in options(export.widgets["quote_character"])] == expected_quotes
        assert [value for _, value in options(export.widgets["quote_character"])] == ['"', "'", ""]
        assert export.value()["delimiter_mode"] == "semicolon"
        assert export.value()["quote_character"] == '"'
    finally:
        for page in pages:
            page.close()
            page.deleteLater()
        app.processEvents()
