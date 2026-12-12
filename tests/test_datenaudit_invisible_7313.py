"""Invisible Unicode audit, safe diagnostics and persisted duplicate compatibility."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import unicodedata

import pandas as pd
import pytest

from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_PARAMETER_RULES, audit_frame, audit_problem,
    validate_audit_settings,
)
from app.core.scenario_validation import validate_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


_CONTROL_CHARACTERS = tuple(chr(code) for code in (*range(0x20), *range(0x7F, 0xA0)))
_FORMAT_CHARACTERS = (
    "\u00ad", "\u061c", "\u180e", "\u200b", "\u200c", "\u200d",
    "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d",
    "\u202e", "\u2060", "\u2061", "\u2062", "\u2063", "\u2064",
    "\u2066", "\u2067", "\u2068", "\u2069", "\ufeff", "\U000e0001",
    "\U000e0020", "\U000e007f",
)
_UNICODE_WHITESPACE = (
    "\u00a0", "\u1680", *(chr(code) for code in range(0x2000, 0x200B)),
    "\u2028", "\u2029", "\u202f", "\u205f", "\u3000",
)
_INVISIBLE_COMBINING = (
    "\u034f", *(chr(code) for code in range(0x180B, 0x1810)),
    *(chr(code) for code in range(0xFE00, 0xFE10)),
    *(chr(code) for code in range(0xE0100, 0xE01F0)),
)


def _codepoint(character: str) -> str:
    return f"U+{ord(character):04X}"


def _assert_safe_diagnostic(message: str) -> None:
    assert message.startswith("Feld: Unsichtbare Zeichen vorhanden (")
    assert message.endswith(")")
    assert all(unicodedata.category(character) not in {"Cc", "Cf", "Zl", "Zp"}
               for character in message)
    assert all(character not in message for character in _UNICODE_WHITESPACE)
    assert all(character not in message for character in _INVISIBLE_COMBINING)


@pytest.fixture
def runtime(tmp_path: Path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    repository = ScenarioRepository(paths)
    runner = ScenarioRunner(repository, paths, {
        "id": "invisible_audit", "name": "Unsichtbare Zeichen prüfen", "steps": [],
        "options": {"chunk_rows": 2},
    }, run_id="invisible_audit_7313")
    runner.chunk_size = 2
    try:
        yield runner, repository
    finally:
        runner.close()


def _audit_step(rules):
    settings = deepcopy(STEP_TEMPLATES["data_audit"])
    settings.update(result_column="Prüfung", rules=rules)
    return {
        "id": "audit", "name": "Datenaudit", "type": "data_audit", "output": "audited",
        "inputs": {"source": "source"}, "settings": settings,
    }


@pytest.mark.parametrize("character", _CONTROL_CHARACTERS, ids=_codepoint)
def test_all_control_characters_are_found_inside_values_without_raw_controls_in_report(character):
    message = audit_problem("Feld", "invisible_chars", "", "before" + character + "after")
    _assert_safe_diagnostic(message)
    assert _codepoint(character) in message


@pytest.mark.parametrize("character", _FORMAT_CHARACTERS + _UNICODE_WHITESPACE, ids=_codepoint)
def test_invisible_format_characters_and_unicode_whitespace_are_found_inside_values(character):
    message = audit_problem("Feld", "invisible_chars", "", "before" + character + "after")
    _assert_safe_diagnostic(message)
    assert _codepoint(character) in message


def test_grapheme_joiner_and_every_variation_selector_are_found_without_flagging_all_combining_marks():
    for character in _INVISIBLE_COMBINING:
        message = audit_problem("Feld", "invisible_chars", "", "A" + character + "B")
        _assert_safe_diagnostic(message)
        assert _codepoint(character) in message, _codepoint(character)
    for text in ("e\u0301", "a\u0308", "c\u0327", "и\u0306", "a\u20dd"):
        assert audit_problem("Feld", "invisible_chars", "", text) == "", repr(text)


@pytest.mark.parametrize("text", [
    "", " ", "  ", "a b", " leading", "trailing ", "  both sides  ",
    "123.0", "00123", "Müller", "имя файла", "東京 報告", "😀", "é",
    "Straße", "a\u0308", "x + y = z", "<visible>",
])
def test_ordinary_spaces_and_visible_unicode_are_clean(text):
    assert audit_problem("Feld", "invisible_chars", "", text) == ""


@pytest.mark.parametrize("text", ["\nvalue", "va\nlue", "value\n", "\n"])
def test_invisible_character_detection_includes_edges_and_values_containing_only_a_control(text):
    message = audit_problem("Feld", "invisible_chars", "", text)
    _assert_safe_diagnostic(message)
    assert "U+000A" in message


def test_report_names_multiple_invisible_characters_using_safe_codepoints_and_readable_descriptions():
    message = audit_problem("Feld", "invisible_chars", "", "a\r\nb\tc\u00a0d\u200be\ufeff")
    _assert_safe_diagnostic(message)
    for character in ("\r", "\n", "\t", "\u00a0", "\u200b", "\ufeff"):
        assert _codepoint(character) in message
    assert "Tabulator" in message
    assert "Zeilenumbruch" in message


@pytest.mark.parametrize("condition,text,expected", [
    ("line_break", "A\nB", "Feld: Zeilenumbruch vorhanden"),
    ("line_break", "A\rB", "Feld: Zeilenumbruch vorhanden"),
    ("line_break", "A\r\nB", "Feld: Zeilenumbruch vorhanden"),
    ("line_break", "A\tB", ""),
    ("line_break", "A\u200bB", ""),
    ("tab", "A\tB", "Feld: Tabulatorzeichen vorhanden"),
    ("tab", "A\nB", ""),
    ("tab", "A\u00a0B", ""),
])
def test_existing_line_break_and_tab_rules_keep_their_specific_messages_and_scope(condition, text, expected):
    assert audit_problem("Feld", condition, "", text) == expected


def test_audit_frame_preserves_original_values_order_index_types_and_nulls():
    source = pd.DataFrame({
        "Feld": [None, "A\nB", pd.NA, " a b ", float("nan"), "A\u200bB", "e\u0301"],
        "Nummer": [40, 10, 90, 20, 80, 30, 70],
    }, index=[8, 2, 7, 3, 9, 1, 5])
    before = source.copy(deep=True)
    rule = {"column": "Feld", "condition": "invisible_chars"}
    rule_before = deepcopy(rule)
    audited = audit_frame(source, [rule], "Prüfung")
    assert audited["Prüfung"].astype(bool).tolist() == [False, True, False, False, False, True, False]
    assert list(audited.columns) == ["Feld", "Nummer", "Prüfung"]
    assert rule == rule_before
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(audited[source.columns], before)


def test_new_rule_survives_repository_storage_and_validates_without_a_parameter(runtime):
    _runner, repository = runtime
    labels = {code: label for label, code in AUDIT_CONDITIONS}
    assert labels["invisible_chars"] == "Unsichtbare Zeichen vorhanden"
    assert len([code for _label, code in AUDIT_CONDITIONS if code == "invisible_chars"]) == 1
    assert "invisible_chars" not in AUDIT_PARAMETER_RULES
    step = _audit_step([{"column": "Feld", "condition": "invisible_chars", "value": None}])
    scenario = repository.create_scenario("Persistierte unsichtbare Zeichen")
    scenario["steps"] = [
        {"id": "load", "name": "CSV", "type": "csv_load", "output": "source", "inputs": {},
         "settings": {"file": "source.csv", "discovered_columns": ["Feld", "Nummer"]}},
        step,
    ]
    repository.save_scenario(scenario)
    loaded = repository.get_scenario(scenario["id"])
    loaded_step = loaded["steps"][1]
    assert loaded_step["settings"]["rules"] == step["settings"]["rules"]
    assert validate_audit_settings(loaded_step["settings"]) == []
    assert validate_scenario(loaded, require_export=False) == []
    assert infer_step_schema(loaded_step, {"source": ["Feld", "Nummer"]}) == ["Feld", "Nummer", "Prüfung"]


def test_runtime_audits_multiple_chunks_and_keeps_every_source_value(runtime):
    runner, _repository = runtime
    source = pd.DataFrame({
        "Feld": pd.Series([
            "good", "a\nb", "", pd.NA, "a\tb", "a\u00a0b", " a b ",
            "a\u200bb", "e\u0301", "a\r\nb", "a\ufe0fb", "last",
        ], dtype="string"),
        "Nummer": pd.Series([str(number) for number in range(12)], dtype="string"),
    })
    before = source.copy(deep=True)
    reference = runner._persist_tabular_value(source, "source")
    runner.values["source"] = reference
    step = _audit_step([{"column": "Feld", "condition": "invisible_chars"}])
    outcome = runner._data_audit(step)
    audited = outcome.value.head(100)
    assert outcome.value.row_count == len(source)
    assert audited["Prüfung"].astype(bool).tolist() == [
        False, True, False, False, True, True, False, True, False, True, True, False,
    ]
    assert "Geprüfte Zeilen: 12; Fehlerhafte Zeilen: 6; Fehlerfreie Zeilen: 6" in outcome.message
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(reference.head(100), before)
    pd.testing.assert_frame_equal(audited[source.columns], before)


def test_saved_duplicate_code_uses_new_label_and_marks_first_and_all_matches_across_chunks(runtime):
    runner, repository = runtime
    assert dict((code, label) for label, code in AUDIT_CONDITIONS)["duplicate"] == "Duplikat in Spalte"
    step = _audit_step([{"column": "Feld", "condition": "duplicate"}])
    scenario = repository.create_scenario("Vorhandene Duplikatregel")
    scenario["steps"] = [step]
    repository.save_scenario(scenario)
    loaded_step = repository.get_scenario(scenario["id"])["steps"][0]
    assert loaded_step["settings"]["rules"] == [{"column": "Feld", "condition": "duplicate"}]
    assert validate_audit_settings(loaded_step["settings"]) == []
    source = pd.DataFrame({
        "Feld": pd.Series(["123", "123.0", "A", "", pd.NA, "123", "B", "A", "123"], dtype="string"),
        "Nummer": pd.Series([str(number) for number in range(9)], dtype="string"),
    })
    reference = runner._persist_tabular_value(source, "source")
    runner.values["source"] = reference
    outcome = runner._data_audit(loaded_step)
    audited = outcome.value.head(100)
    assert audited["Prüfung"].tolist() == [
        "Feld: Duplikat in Spalte", "", "Feld: Duplikat in Spalte", "", "",
        "Feld: Duplikat in Spalte", "", "Feld: Duplikat in Spalte", "Feld: Duplikat in Spalte",
    ]
    assert "Fehlerhafte Zeilen: 5" in outcome.message
    assert outcome.value.row_count == len(source)
    pd.testing.assert_frame_equal(audited[source.columns], source)
    pd.testing.assert_frame_equal(reference.head(100), source)
