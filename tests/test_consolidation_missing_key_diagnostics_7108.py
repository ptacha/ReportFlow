"""Regressions for one-line consolidation warnings with traceable input rows."""
from __future__ import annotations

import pandas as pd
import pytest

from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_SHEET
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


def _runner(tmp_path, names):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    steps = [{"type": "excel_load", "name": name, "output": code} for code, name in names.items()]
    scenario = {"id": "missing_key_warning", "name": "Diagnose", "steps": steps, "options": {}}
    return ScenarioRunner(ScenarioRepository(paths), paths, scenario)


def _add(runner, name, data):
    runner.values[name] = runner._persist_tabular_value(pd.DataFrame(data), name)


def _execute(runner, inputs, keys, key_scope="all"):
    return runner._multi_source_consolidate({
        "type": "multi_source_consolidate", "name": "Konsolidierung",
        "inputs": inputs, "output": "output",
        "settings": {
            "keys": keys, "key_transformation": "trim", "key_scope": key_scope,
            "value_conflict": "first", "duplicate_key_action": "error",
        },
    })


@pytest.mark.parametrize("scope,expected_rows,ending", [
    ("all", 9, "betroffene Datensätze wurden einzeln übernommen"),
    ("common", 1, "betroffene Datensätze wurden nach Regeln ausgeschlossen"),
])
def test_three_sources_report_missing_columns_and_correct_input_rows(tmp_path, scope, expected_rows, ending):
    runner = _runner(tmp_path, {"billing": "Billing", "pdf": "PDFs", "ref": "Referenzliste"})
    try:
        _add(runner, "billing", {"F-Barcode": ["F001", "", "F003", "", "F005"],
                                 "Ordner": ["DE", "DE", "", "", "DE"], "Quelle": [1, 2, 3, 4, 5]})
        _add(runner, "pdf", {"Datei": ["F001", "F002", "F003", ""],
                             "Pfad": ["DE", "DE", "DE", "DE"]})
        _add(runner, "ref", {"Code": ["F001", "F005", "F003"], "Bereich": ["DE", "DE", ""]})
        output = _execute(
            runner,
            {"source_1": "billing", "source_2": "pdf", "source_3": "ref"},
            [
                {"source_1": "F-Barcode", "source_2": "Datei", "source_3": "Code"},
                {"source_1": "Ordner", "source_2": "Pfad", "source_3": "Bereich"},
            ], scope,
        )
        assert output.value.row_count == expected_rows
        assert len(runner.warnings) == 1
        warning = runner.warnings[0]
        assert "\n" not in warning and "\r" not in warning
        assert warning.startswith("Unvollständiger Konsolidierungsschlüssel in 5 Zeile(n) | ")
        assert "Datenquelle 1 (Billing): 3 Zeile(n), Schlüsselspalte(n): F-Barcode (2), Ordner (2), Zeile(n) der Eingabetabelle: 2, 3, 4" in warning
        assert "Datenquelle 2 (PDFs): 1 Zeile(n), Schlüsselspalte(n): Datei (1), Zeile(n) der Eingabetabelle: 4" in warning
        assert "Datenquelle 3 (Referenzliste): 1 Zeile(n), Schlüsselspalte(n): Bereich (1), Zeile(n) der Eingabetabelle: 3" in warning
        assert warning.endswith(ending)
    finally:
        runner.close()


def test_dynamic_excel_sheet_labels_report_true_input_table_positions(tmp_path):
    runner = _runner(tmp_path, {"in": "Excel Import", "second": "Referenz"})
    try:
        _add(runner, "in", {
            "K": ["", "A", "", "B"],
            PROVENANCE_SOURCE_SHEET: ["Blatt1", "Blatt1", "Blatt2", "Blatt2"],
        })
        _add(runner, "second", {"K": ["A", "B"]})
        _execute(runner, {"source_1": "in", "source_2": "second"},
                 [{"source_1": "K", "source_2": "K"}])
        warning = runner.warnings[0]
        assert "Datenquelle 1 (Blatt1): 1 Zeile(n), Schlüsselspalte(n): K (1), Zeile(n) der Eingabetabelle: 1" in warning
        assert "Datenquelle 1 (Blatt2): 1 Zeile(n), Schlüsselspalte(n): K (1), Zeile(n) der Eingabetabelle: 3" in warning
        assert "Datenquelle 2" not in warning
    finally:
        runner.close()


def test_row_numbers_are_not_raw_sqlite_rowids(tmp_path):
    runner = _runner(tmp_path, {"in": "Eingabe", "second": "Referenz"})
    try:
        _add(runner, "in", {"K": ["A", "", "B", ""]})
        _add(runner, "second", {"K": ["A", "B"]})
        input_ref = runner.values["in"]
        with runner._store().connect() as con:
            con.execute(f'UPDATE "{input_ref.table_name}" SET rowid = rowid + 100')
        _execute(runner, {"source_1": "in", "source_2": "second"},
                 [{"source_1": "K", "source_2": "K"}])
        warning = runner.warnings[0]
        assert "Zeile(n) der Eingabetabelle: 2, 4" in warning
        assert "102" not in warning and "104" not in warning
    finally:
        runner.close()


def test_warning_limits_examples_and_escapes_linebreaks(tmp_path):
    runner = _runner(tmp_path, {"in": "Archiv\n2026", "second": "Vergleich"})
    try:
        _add(runner, "in", {"K": [""] * 8 + ["A"]})
        _add(runner, "second", {"K": ["A"]})
        _execute(runner, {"source_1": "in", "source_2": "second"},
                 [{"source_1": "K", "source_2": "K"}])
        warning = runner.warnings[0]
        assert "\n" not in warning and "\r" not in warning
        assert "Datenquelle 1 (Archiv 2026): 8 Zeile(n)" in warning
        assert "Zeile(n) der Eingabetabelle: 1, 2, 3, 4, 5, ..." in warning
    finally:
        runner.close()


def test_no_warn_if_all_keys_nonempty_even_when_other_tables_lack_matches(tmp_path):
    runner = _runner(tmp_path, {"a": "Billing", "b": "PDFs"})
    try:
        _add(runner, "a", {"K": ["A", "B"]})
        _add(runner, "b", {"K": ["C"]})
        _execute(runner, {"source_1": "a", "source_2": "b"},
                 [{"source_1": "K", "source_2": "K"}])
        assert not runner.warnings
    finally:
        runner.close()


def test_excel_export_outputs_use_saved_sheet_names_not_internal_references(tmp_path):
    runner = _runner(tmp_path, {"old": "Vorher", "out__sheet_2": "Interner Test"})
    try:
        # The exported sheet is referenced by its stable output ID, but the
        # user should see the sheet name configured for the saved workbook.
        runner.scenario["steps"].insert(0, {
            "type": "excel_export", "name": "Meine Excel-Aufgabe", "output": "out",
            "settings": {"passthrough_tables": [
                {"output": "out", "source": "old", "sheet_name": "Billing", "input": "source"},
                {"output": "out__sheet_2", "source": "old", "sheet_name": "Referenzliste", "input": "sheet_2"},
            ]},
        })
        _add(runner, "out__sheet_2", {"K": ["", "A"]})
        _add(runner, "old", {"K": ["A"]})
        _execute(runner, {"source_1": "out__sheet_2", "source_2": "old"},
                 [{"source_1": "K", "source_2": "K"}])
        warning = runner.warnings[0]
        assert "Datenquelle 1 (Referenzliste): 1 Zeile(n)" in warning
        assert "out__sheet_2" not in warning
    finally:
        runner.close()
