"""Regression tests for source-labelled consolidation and isolated task columns."""
from __future__ import annotations

import copy
from pathlib import Path

import pandas as pd
import pytest

from app.core.consolidation_settings import source_named_output_columns
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.system_columns import service_column_name


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    obj = ScenarioRunner(
        ScenarioRepository(paths), paths,
        {"id": "named_7105", "name": "Test", "steps": [], "options": {}},
        run_id="named_7105",
    )
    try:
        yield obj
    finally:
        obj.close()


def table(runner, name, values):
    runner.values[name] = runner._persist_tabular_value(pd.DataFrame(values), name)


def step(*, named=True, unify=True, scope="all", mode="first", prefixes=None, proof=False, mappings=None):
    opts = copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"])
    opts.update({
        "keys": mappings or [{"source_1": "Dateiname", "source_2": "Datei", "source_3": "Filename"}],
        "prefix_source_columns": named,
        "source_column_prefixes": prefixes or {
            "source_1": "Billing", "source_2": "PDFs", "source_3": "Referenzliste",
        },
        "merge_key_columns": unify,
        "value_conflict": mode,
        "separator_mode": "semicolon",
        "key_scope": scope,
        "add_source_proof_column": proof,
    })
    return {
        "id": "cons", "name": "Konsolidierung", "type": "multi_source_consolidate",
        "output": "consolidated",
        "inputs": {"source_1": "first", "source_2": "second", "source_3": "third"},
        "settings": opts,
    }


def test_prefix_mode_preserves_each_source_and_matches_schema(runner):
    table(runner, "first", {"Dateiname": ["A", "B"], "Status": ["Neu", "Offen"], "Betrag": [120, 240]})
    table(runner, "second", {"Datei": ["A", "C"], "Status": ["Geprüft", "Neu"], "Seiten": [3, 7]})
    table(runner, "third", {"Filename": ["A", "B"], "Status": ["Fertig", "OK"], "Kommentar": ["J", "N"]})
    task = step(proof=True, mode="error")
    schemas = {
        "first": ["Dateiname", "Status", "Betrag"],
        "second": ["Datei", "Status", "Seiten"],
        "third": ["Filename", "Status", "Kommentar"],
    }
    expected = [
        "Dateiname", "Billing.Status", "Billing.Betrag", "PDFs.Status", "PDFs.Seiten",
        "Referenzliste.Status", "Referenzliste.Kommentar", service_column_name("Datenquellen"),
    ]
    assert infer_step_schema(task, schemas) == expected
    outcome = runner._multi_source_consolidate(task)
    df = outcome.value.head(10)
    assert list(df.columns) == expected
    assert df["Dateiname"].tolist() == ["A", "B", "C"]
    a = df.iloc[0]
    assert (a["Billing.Status"], a["PDFs.Status"], a["Referenzliste.Status"]) == ("Neu", "Geprüft", "Fertig")
    assert a["Billing.Betrag"] == 120
    assert pd.api.types.is_integer_dtype(df["Billing.Betrag"].dtype)
    assert int(a["PDFs.Seiten"]) == 3
    assert "zusammengeführt: 3" in outcome.message


@pytest.mark.parametrize("mode", ["first", "last", "error", "join_unique"])
@pytest.mark.parametrize("scope", ["all", "common"])
def test_conflict_radio_ignored_when_prefix_mode_is_enabled(runner, mode, scope):
    table(runner, "first", {"Dateiname": ["A", "B"], "Status": ["FIRST", "B"]})
    table(runner, "second", {"Datei": ["A", "C"], "Status": ["SECOND", "C"]})
    table(runner, "third", {"Filename": ["A", "D"], "Status": ["THIRD", "D"]})
    outcome = runner._multi_source_consolidate(step(mode=mode, scope=scope))
    df = outcome.value.head(10)
    assert len(df) == (4 if scope == "all" else 1)
    a = df.iloc[0]
    assert [a["Billing.Status"], a["PDFs.Status"], a["Referenzliste.Status"]] == ["FIRST", "SECOND", "THIRD"]
    if scope == "common":
        assert "Nach Regeln ausgeschlossene Datensätze: 3" in outcome.message
        assert "zusammengeführt: 2" in outcome.message


def test_without_key_unification_all_key_fields_are_source_named(runner):
    table(runner, "first", {"Dateiname": ["A"], "Status": ["N"]})
    table(runner, "second", {"Datei": ["A"], "Status": ["O"]})
    table(runner, "third", {"Filename": ["A"], "Status": ["P"]})
    task = step(unify=False)
    expected = [
        "Billing.Dateiname", "Billing.Status", "PDFs.Datei", "PDFs.Status",
        "Referenzliste.Filename", "Referenzliste.Status",
    ]
    assert infer_step_schema(task, {"first": ["Dateiname", "Status"], "second": ["Datei", "Status"], "third": ["Filename", "Status"]}) == expected
    frame = runner._multi_source_consolidate(task).value.head(10)
    assert list(frame.columns) == expected
    assert frame.iloc[0]["PDFs.Datei"] == "A"


def test_prefix_collision_and_existing_key_name_have_unambiguous_columns(runner):
    table(runner, "first", {"Dateiname": ["A"], "Status": ["N"]})
    table(runner, "second", {"Datei": ["A"], "Dateiname": ["unrelated"], "Status": ["O"]})
    table(runner, "third", {"Filename": ["A"], "Status": ["P"]})
    task = step(prefixes={"source_1": "Billing", "source_2": "billing", "source_3": "Billing"})
    cols = infer_step_schema(task, {
        "first": ["Dateiname", "Status"],
        "second": ["Datei", "Dateiname", "Status"],
        "third": ["Filename", "Status"],
    })
    assert cols == ["Dateiname", "Billing.Status", "billing_2.Dateiname", "billing_2.Status", "Billing_3.Status"]
    frame = runner._multi_source_consolidate(task).value.head(10)
    assert list(frame.columns) == cols
    assert frame.iloc[0]["billing_2.Dateiname"] == "unrelated"


def test_two_part_key_keeps_two_plain_columns(runner):
    mappings = [
        {"source_1": "Dateiname", "source_2": "Datei", "source_3": "Filename"},
        {"source_1": "Ordner", "source_2": "Folder", "source_3": "Verzeichnis"},
    ]
    table(runner, "first", {"Dateiname": ["A", "A"], "Ordner": ["Berlin", "Hamburg"], "Status": ["N", "Z"]})
    table(runner, "second", {"Datei": ["A"], "Folder": ["Berlin"], "Status": ["O"]})
    table(runner, "third", {"Filename": ["A"], "Verzeichnis": ["Hamburg"], "Status": ["P"]})
    task = step(mappings=mappings)
    frame = runner._multi_source_consolidate(task).value.head(10)
    assert list(frame.columns[:2]) == ["Dateiname", "Ordner"]
    assert len(frame) == 2
    assert set(frame["Ordner"].tolist()) == {"Berlin", "Hamburg"}


def test_legacy_scenario_without_prefix_still_unifies_status(runner):
    table(runner, "first", {"Dateiname": ["A"], "Status": ["N"]})
    table(runner, "second", {"Datei": ["A"], "Status": ["O"]})
    table(runner, "third", {"Filename": ["A"], "Status": ["P"]})
    task = step(named=False, mode="join_unique")
    task["settings"].pop("prefix_source_columns")
    df = runner._multi_source_consolidate(task).value.head(10)
    assert list(df.columns) == ["Dateiname", "Status"]
    assert df.iloc[0]["Status"] == "N; O; P"


def test_source_prefixes_can_be_derived_without_gui_metadata():
    keys = [{"s1": "key", "s2": "ref"}]
    names, columns = source_named_output_columns(
        {"merge_key_columns": True, "source_column_prefixes": {}},
        {"s1": ["key", "Value"], "s2": ["ref", "Value"]}, keys,
    )
    assert names == ["key"]
    assert columns == [("s1", "Value", "s1.Value"), ("s2", "Value", "s2.Value")]


def test_ui_wiring_and_card_insert_command_are_present():
    root = Path(__file__).parents[1]
    dialogs = (root / "app/ui/dialogs.py").read_text(encoding="utf-8")
    cards = (root / "app/ui/step_chain.py").read_text(encoding="utf-8")
    main = (root / "app/ui/main_window.py").read_text(encoding="utf-8")
    section = dialogs.split("    def _build_multi_source_consolidate(self)", 1)[1].split("    def _build_append_tables(self)", 1)[0]
    assert 'self._form_group("Schlüsselvergleich")' in section
    assert '"Alle Spalten mit Quellnamen ausgeben"' in section
    assert 'values_section.setEnabled(not separated)' in section
    assert 'separator_section.setEnabled(is_merging)' in section
    assert 'source_names.toggled.connect(update_conflict_access)' in section
    assert 'check_grid.addWidget(checkbox, 0, index)' in dialogs
    assert 'insert_button.setObjectName("stepInsertAfterButton")' in cards
    assert 'card.insert_after_requested.connect(self.insert_after_requested.emit)' in cards
    assert 'self.step_chain.insert_after_requested.connect(self.add_step_after_id)' in main
    assert 'self._open_step_editor(None, row + 1, is_new=True)' in main
