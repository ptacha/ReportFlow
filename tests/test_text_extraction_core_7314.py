"""Literal extraction, policies, typed runtime and schema/reference contracts."""
from __future__ import annotations

import copy
from datetime import date, datetime

import pandas as pd
import pytest

from app.core.text_extraction import TextExtractionValueError, extract_text_part, normalize_extraction_rules
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


def rule(function="left", **values):
    policy = {key: values.pop(key) for key in ("error_mode", "fixed_value") if key in values}
    return normalize_extraction_rules([{"name": "Result", "column": "Source", "function": function, **values}], **policy)[0]


@pytest.mark.parametrize("text,definition,expected", [
    ("001234", rule(count=3), "001"),
    ("001234", rule("right", count=3), "234"),
    ("001234", rule("right", count=0), ""),
    ("001234", rule(count=0), ""),
    ("001234", rule(count=100), "001234"),
    ("001234", rule("right", count=100), "001234"),
    ("001234", rule("position", start=3, count=3), "123"),
    ("001234", rule("position", start=5, count=100), "34"),
    ("001234", rule("position", start=99, count=3), ""),
    ("001234", rule("position", start=2, count=0), ""),
    ("Ä😀Б中", rule("position", start=2, count=2), "😀Б"),
    ("A\nB\x00C", rule("position", start=2, count=3), "\nB\x00"),
    ("A" * 1400 + "LATE", rule("right", count=4), "LATE"),
    ("AB-001234-DE", rule("delimiter", delimiter="-", part_number=2), "001234"),
    ("AB-001234-DE", rule("delimiter", delimiter="-", part_number=3), "DE"),
    ("A--B-", rule("delimiter", delimiter="-", part_number=2), ""),
    ("A--B-", rule("delimiter", delimiter="-", part_number=4), ""),
    ("-A", rule("delimiter", delimiter="-", part_number=1), ""),
    ("A.*B.*C", rule("delimiter", delimiter=".*", part_number=2), "B"),
    ("A | 001 | B", rule("delimiter", delimiter=" | ", part_number=2), "001"),
    ("aaaaa", rule("delimiter", delimiter="aa", part_number=3), "a"),
    ("A\x00B", rule("delimiter", delimiter="\x00", part_number=2), "B"),
    ("A", rule("position", start=10**100, count=10**100), ""),
    ("A-B", rule("delimiter", delimiter="-", part_number=10**100), None),
])
def test_pure_extraction_exact_manual_examples(text, definition, expected):
    assert extract_text_part(text, definition) == expected


@pytest.mark.parametrize("text", [None, ""])
@pytest.mark.parametrize("mode", ["empty", "fixed", "abort"])
def test_null_and_empty_are_normal_even_for_delimiter_with_abort(text, mode):
    assert extract_text_part(text, rule("delimiter", delimiter="-", part_number=9,
                                      error_mode=mode, fixed_value="fallback")) == text


@pytest.mark.parametrize("text,part", [("NO DELIMITER", 1), ("A-B", 3)])
def test_delimiter_failures_obey_null_fixed_exact_or_context_exception(text, part):
    assert extract_text_part(text, rule("delimiter", delimiter="-", part_number=part)) is None
    assert extract_text_part(text, rule("delimiter", delimiter="-", part_number=part,
                                      error_mode="fixed", fixed_value=" 00123 ")) == " 00123 "
    assert extract_text_part(text, rule("delimiter", delimiter="-", part_number=part,
                                      error_mode="fixed", fixed_value="")) == ""
    with pytest.raises(TextExtractionValueError):
        extract_text_part(text, rule("delimiter", delimiter="-", part_number=part, error_mode="abort"))


@pytest.mark.parametrize("values", [
    {"name": ""}, {"column": ""}, {"function": "unknown"}, {"function": []},
    {"count": -1}, {"count": 1.0}, {"count": True}, {"count": "1.5"}, {"count": "1,0"},
    {"function": "position", "start": 0}, {"function": "delimiter", "delimiter": ""},
    {"function": "delimiter", "delimiter": "-", "part_number": 0},
    {"name": "__ReportFlow_Herkunft_Fake"}, {"name": "bad\x00name"},
])
def test_invalid_active_settings_are_contextual_even_before_rows(values):
    with pytest.raises(ValueError, match="Regel 1"):
        normalize_extraction_rules([{"name": "Result", "column": "Source", **values}])


@pytest.mark.parametrize("values", [None, {}, "invalid", [], [None]])
def test_invalid_rule_container_rejected(values):
    with pytest.raises(ValueError):
        normalize_extraction_rules(values)


@pytest.mark.parametrize("policy", [{"error_mode": "unknown"}, {"error_mode": []},
                                     {"error_mode": "fixed", "fixed_value": 1}])
def test_invalid_global_policy_rejected_once_before_processing_rules(policy):
    with pytest.raises(ValueError, match="für die Aufgabe"):
        normalize_extraction_rules([{"name": "New", "column": "Source"}], **policy)


def test_normalization_drops_inactive_parameters_without_changing_literal_text():
    original = [{"name": " New ", "column": " Source ", "function": "left", "count": " 002 ",
                 "start": "bad", "delimiter": None, "part_number": -1, "fixed_value": 123}]
    before = copy.deepcopy(original)
    assert normalize_extraction_rules(original, [" Source "]) == [
        {"name": "New", "column": " Source ", "function": "left", "count": 2, "error_mode": "empty"}]
    assert original == before


@pytest.mark.parametrize("source,definitions", [
    (["ID"], [{"name": "id", "column": "ID"}]),
    (["Source"], [{"name": "Straße", "column": "Source"}, {"name": "STRASSE", "column": "Source"}]),
    (["Source"], [{"name": "One", "column": "Source"}, {"name": "Two", "column": "One"}]),
])
def test_targets_are_casefold_unique_and_sources_are_only_original_columns(source, definitions):
    with pytest.raises(ValueError):
        normalize_extraction_rules(definitions, source)


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Text extraction"), run_id="extraction")
    instance.chunk_size = 2
    try:
        yield instance
    finally:
        instance.close()


def test_runtime_preserves_original_types_formats_rows_and_unbounded_text(runner):
    from app.provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW
    frame = pd.DataFrame({
        "Source": pd.Series(["00123", "A\nB\x00C", "X" * 1400 + "END", None], dtype="string"),
        "Float": pd.Series([5.0, 1.25, None, -2.0], dtype="Float64"),
        "Integer": pd.Series([9007199254740993, None, 0, -3], dtype="Int64"),
        "Day": [date(2026, 10, 31), date(2026, 1, 2), None, None],
        "Stamp": [datetime(2026, 10, 31, 12, 34, 56, 123456), None, None, None],
        PROVENANCE_SOURCE_FILE: ["synthetic.csv"] * 4,
        PROVENANCE_SOURCE_ROW: pd.Series([2, 3, 4, 5], dtype="Int64"),
    })
    source = runner._store().from_frame(frame, "source")
    with runner._store().connect() as db:
        runner._store()._set_display_formats(db, source.table_name, {"Day": "%d.%m.%Y", "Stamp": "%d.%m.%Y %H:%M:%S.%f"})
    source = runner._store().ref(source.table_name)
    runner.values["source"] = source
    before = source.head(10)
    definitions = [
        {"name": "Tail", "column": "Source", "function": "right", "count": 3},
        {"name": "Full", "column": "Source", "count": 10000},
        {"name": "FloatText", "column": "Float", "count": 20},
        {"name": "IntegerText", "column": "Integer", "count": 30},
        {"name": "DayText", "column": "Day", "count": 10},
        {"name": "StampText", "column": "Stamp", "count": 40},
    ]
    output = runner._extract_text_parts({"inputs": {"source": "source"}, "output": "extracted", "settings": {"extractions": definitions}})
    actual = output.head(10)
    pd.testing.assert_frame_equal(source.head(10), before)
    pd.testing.assert_frame_equal(actual[list(source.columns)], before)
    assert actual["Full"].tolist()[:3] == frame["Source"].tolist()[:3]
    assert actual["Tail"].tolist()[:3] == ["123", "B\x00C", "END"]
    assert actual["FloatText"].tolist()[:2] == ["5.0", "1.25"]
    assert actual["IntegerText"].iloc[0] == "9007199254740993"
    assert actual["DayText"].tolist()[:2] == ["31.10.2026", "02.01.2026"]
    assert actual["StampText"].iloc[0] == "31.10.2026 12:34:56.123456"
    assert output.display_formats == source.display_formats
    assert all(output.logical_types[item["name"]] == "text" for item in definitions)
    assert {key: output.logical_types[key] for key in source.logical_types} == source.logical_types
    assert output.row_count == source.row_count == 4


def test_abort_in_later_chunk_has_row_column_provenance_and_rolls_back_output(runner):
    from app.provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW
    frame = pd.DataFrame({"Source": ["A-1", "B-2", "C-3", "BAD"],
                          PROVENANCE_SOURCE_FILE: ["source.csv"] * 4,
                          PROVENANCE_SOURCE_ROW: [2, 3, 4, 5]})
    source = runner._store().from_frame(frame, "source")
    runner.values["source"] = source
    with runner._store().connect() as db:
        before_tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    with pytest.raises(TextExtractionValueError, match="Ergebniszeile 4.*Source.*New.*source.csv.*5"):
        runner._extract_text_parts({"inputs": {"source": "source"}, "output": "extracted", "settings": {
            "error_mode": "abort", "extractions": [
            {"name": "New", "column": "Source", "function": "delimiter", "delimiter": "-", "part_number": 2}]}})
    with runner._store().connect() as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall() == before_tables
    assert source.head(10)["Source"].tolist() == ["A-1", "B-2", "C-3", "BAD"]


def test_empty_input_keeps_output_text_type_and_validates_all_rules(runner):
    source = runner._store().from_frame(pd.DataFrame({"Source": pd.Series([], dtype="string")}), "source")
    runner.values["source"] = source
    step = {"inputs": {"source": "source"}, "output": "extracted", "settings": {"extractions": [{"name": "New", "column": "Source", "count": 0}]}}
    output = runner._extract_text_parts(step)
    assert output.row_count == 0 and list(output.columns) == ["Source", "New"]
    assert output.logical_types["New"] == "text"
    step["settings"]["extractions"][0]["count"] = -1
    with pytest.raises(ValueError, match="Zeichenanzahl"):
        runner._extract_text_parts(step)


def test_registry_schema_metadata_validation_and_reference_rename_are_integrated():
    from app.core.filter_metadata import declared_filter_metadata
    from app.core.scenario_validation import validate_scenario
    from app.core.schema_state import AUTOMATIC_SCHEMA_TYPES, find_schema_reference_issues
    from app.core.step_rename_columns import _rewrite_input_columns
    from app.models import new_step
    from app.schema import infer_step_schema
    from app.scenario_versioning import task_schema_version
    from app.tasks.registry import handler_name_for
    from app.texts_de import TYPE_CATEGORIES, TYPE_LABELS
    source = {"id": "source", "type": "csv_load", "name": "Source", "inputs": {}, "output": "source", "settings": {"file": "source.csv", "discovered_columns": ["Old"]}}
    extraction = {"id": "extract", "type": "extract_text_parts", "name": "Extract", "inputs": {"source": "source"}, "output": "out", "settings": {"extractions": [{"name": "New", "column": "Old", "count": 3}]}}
    assert handler_name_for("extract_text_parts") == "_extract_text_parts"
    assert new_step("extract_text_parts")["schema_version"] == task_schema_version("extract_text_parts") == 1
    assert "extract_text_parts" in AUTOMATIC_SCHEMA_TYPES
    assert TYPE_LABELS["extract_text_parts"] == "Extraktion von Teiltexten" and TYPE_CATEGORIES["extract_text_parts"] == "Transformationen"
    assert infer_step_schema(extraction, {"source": ["Old"]}) == ["Old", "New"]
    assert validate_scenario({"steps": [source, extraction]}, require_export=False) == []
    metadata = declared_filter_metadata([source, extraction])["out"]
    assert metadata["logical_types"] == {"Old": "text", "New": "text"}
    assert find_schema_reference_issues("extract_text_parts", extraction["settings"], extraction["inputs"], {"source": ["Other"]})
    invalid = copy.deepcopy(extraction)
    invalid["settings"]["extractions"][0]["name"] = "old"
    assert any("bereits" in message for message in validate_scenario({"steps": [source, invalid]}, require_export=False))
    _rewrite_input_columns(extraction, {"source": {"Old": "Renamed"}})
    assert extraction["settings"]["extractions"] == [{"name": "New", "column": "Renamed", "count": 3}]


def test_failure_callback_reports_only_fallbacks_not_normal_null_or_empty():
    reasons = []
    definition = rule("delimiter", delimiter="-", part_number=2, error_mode="fixed", fixed_value=" 001 ")
    assert extract_text_part(None, definition, on_failure=reasons.append) is None
    assert extract_text_part("", definition, on_failure=reasons.append) == ""
    assert extract_text_part("A-B", definition, on_failure=reasons.append) == "B"
    assert reasons == []
    assert extract_text_part("BAD", definition, on_failure=reasons.append) == " 001 "
    assert len(reasons) == 1 and "Trennzeichen" in reasons[0]


@pytest.mark.parametrize("mode", ["empty", "fixed"])
def test_runtime_fallback_diagnostics_count_all_rules_across_chunks_but_keep_only_three_examples(runner, mode):
    from app.provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW
    source = runner._store().from_frame(pd.DataFrame({
        "Source": ["BAD"] * 6 + ["A-B", None, ""],
        PROVENANCE_SOURCE_FILE: ["synthetic.csv"] * 9,
        PROVENANCE_SOURCE_ROW: range(2, 11),
    }), "source")
    runner.values["source"] = source
    messages = []
    runner._log = messages.append
    output = runner._extract_text_parts({"inputs": {"source": "source"}, "output": "extracted", "settings": {
        "error_mode": mode, "fixed_value": " 001 ", "extractions": [
        {"name": "Missing", "column": "Source", "function": "delimiter", "delimiter": "-", "part_number": 2},
        {"name": "Fixed", "column": "Source", "function": "delimiter", "delimiter": "-", "part_number": 2},
    ]}})
    data = output.head(10)
    for name in ("Missing", "Fixed"):
        if mode == "empty":
            assert data[name].isna().tolist() == [True] * 6 + [False, True, False]
        else:
            assert data[name].tolist()[:7] == [" 001 "] * 6 + ["B"]
    summary = [message for message in messages if "fehlgeschlagene Extraktion(en)" in message]
    examples = [message for message in messages if ": Beispiel:" in message]
    assert len(summary) == 1 and "12 fehlgeschlagene" in summary[0]
    assert f'NULL-Ersatz: {12 if mode == "empty" else 0}' in summary[0]
    assert f'fester Ersatzwert: {12 if mode == "fixed" else 0}' in summary[0]
    assert len(examples) == 3
    assert all("Ergebniszeile" in message and "Quellspalte \"Source\"" in message and "Neue Spalte" in message
               and "synthetic.csv" in message and "Quellzeile" in message and "Trennzeichen" in message for message in examples)
    assert output.row_count == 9


def test_runtime_without_fallback_does_not_log_diagnostic_notes(runner):
    runner.values["source"] = runner._store().from_frame(pd.DataFrame({"Source": ["A-B", None, ""]}), "source")
    messages = []
    runner._log = messages.append
    runner._extract_text_parts({"inputs": {"source": "source"}, "output": "extracted", "settings": {"extractions": [
        {"name": "New", "column": "Source", "function": "delimiter", "delimiter": "-", "part_number": 2},
    ]}})
    assert not any("fehlgeschlagene" in message or ": Beispiel:" in message for message in messages)


@pytest.mark.parametrize("mode", ["empty", "fixed", "abort"])
def test_global_policy_is_injected_into_all_rules_and_raw_rule_overrides_are_ignored(mode):
    raw = [
        {"name": "One", "column": "Source", "function": "delimiter", "delimiter": "-",
         "error_mode": "fixed", "fixed_value": "LOCAL"},
        {"name": "Two", "column": "Source", "function": "delimiter", "delimiter": "-",
         "error_mode": [], "fixed_value": object()},
    ]
    definitions = normalize_extraction_rules(raw, ["Source"], error_mode=mode, fixed_value=" 000 GLOBAL ")
    for definition in definitions:
        assert definition["error_mode"] == mode
        if mode == "fixed":
            assert definition["fixed_value"] == " 000 GLOBAL "
        else:
            assert "fixed_value" not in definition
        if mode == "abort":
            with pytest.raises(TextExtractionValueError, match="Trennzeichen"):
                extract_text_part("BAD", definition)
        else:
            assert extract_text_part("BAD", definition) == (None if mode == "empty" else " 000 GLOBAL ")


@pytest.mark.parametrize("mode", ["empty", "fixed", "abort"])
@pytest.mark.parametrize("failed_column,failed_target", [("Source", "First"), ("Other", "Second")])
def test_runtime_global_policy_applies_to_either_original_column_despite_malicious_rule_override(
    runner, mode, failed_column, failed_target,
):
    frame = pd.DataFrame({"Source": ["A-B", "C-D", None, ""], "Other": ["X-Y", "Z-T", None, ""]})
    frame.loc[1, failed_column] = "BAD"
    source = runner._store().from_frame(frame, "source")
    runner.values["source"] = source
    step = {"inputs": {"source": "source"}, "output": "extracted", "settings": {
        "error_mode": mode, "fixed_value": " 000 GLOBAL ", "extractions": [
            {"name": "First", "column": "Source", "function": "delimiter", "delimiter": "-", "part_number": 2,
             "error_mode": "empty" if mode == "abort" else "abort", "fixed_value": "LOCAL1"},
            {"name": "Second", "column": "Other", "function": "delimiter", "delimiter": "-", "part_number": 2,
             "error_mode": "empty" if mode == "abort" else "abort", "fixed_value": "LOCAL2"},
        ]}}
    original = copy.deepcopy(step)
    if mode == "abort":
        with pytest.raises(TextExtractionValueError, match=f"Ergebniszeile 2.*{failed_column}.*{failed_target}"):
            runner._extract_text_parts(step)
    else:
        result = runner._extract_text_parts(step)
        actual = result.head(10)
        if mode == "empty":
            assert pd.isna(actual[failed_target].iloc[1])
        else:
            assert actual[failed_target].iloc[1] == " 000 GLOBAL "
        assert pd.isna(actual["First"].iloc[2]) and pd.isna(actual["Second"].iloc[2])
        assert actual["First"].iloc[3] == actual["Second"].iloc[3] == ""
        assert actual["First"].iloc[0] == "B" and actual["Second"].iloc[0] == "Y"
        assert result.row_count == source.row_count == 4
        assert result.logical_types["First"] == result.logical_types["Second"] == "text"
    assert step == original
    pd.testing.assert_frame_equal(source.head(10), runner._store().ref(source.table_name).head(10))


def test_global_policy_is_validated_on_empty_table_and_static_preflight(runner):
    from app.core.scenario_validation import validate_scenario
    from app.task_catalog import STEP_TEMPLATES
    assert STEP_TEMPLATES["extract_text_parts"]["error_mode"] == "empty"
    source = runner._store().from_frame(pd.DataFrame({"Source": pd.Series([], dtype="string")}), "source")
    runner.values["source"] = source
    settings = {"error_mode": "bad", "extractions": [{"name": "New", "column": "Source"}]}
    with pytest.raises(ValueError, match="Fehlerbehandlung für die Aufgabe"):
        runner._extract_text_parts({"inputs": {"source": "source"}, "output": "out", "settings": settings})
    scenario = {"steps": [
        {"id": "source", "type": "csv_load", "inputs": {}, "output": "source", "settings": {"file": "source.csv", "discovered_columns": ["Source"]}},
        {"id": "extract", "type": "extract_text_parts", "inputs": {"source": "source"}, "output": "out", "settings": settings},
    ]}
    assert any("Fehlerbehandlung für die Aufgabe" in message for message in validate_scenario(scenario, require_export=False))
