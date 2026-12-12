"""Audit parameter fidelity, complete filenames and disk-spanning rule normalization."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_LITERAL_RULES, audit_frame, audit_parameter_text,
    audit_problem, normalize_audit_rule, validate_audit_settings,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository


@pytest.fixture
def runner(tmp_path: Path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    runtime = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "audit_parameter_regression", "name": "Audit parameter regression",
        "steps": [], "options": {"chunk_rows": 2},
    }, run_id="audit_parameter_regression")
    runtime.chunk_size = 2
    try:
        yield runtime
    finally:
        runtime.close()


@pytest.mark.parametrize("value,expected", [
    (None, ""), (0, "0"), (False, "False"), (0.0, "0.0"),
    (" 0 ", " 0 "), (" ", " "), ("\t", "\t"),
])
def test_parameter_text_retains_falsy_values_and_literal_spaces(value, expected):
    assert audit_parameter_text(value) == expected
    original = {"column": " Datei ", "condition": " fixed_value ", "value": value}
    normalized = normalize_audit_rule(original)
    assert original == {"column": " Datei ", "condition": " fixed_value ", "value": value}
    assert normalized == {"column": " Datei ", "condition": "fixed_value", "value": expected}


@pytest.mark.parametrize("condition,value,values,expected_problems", [
    (" fixed_value ", 0, ["0", "1", ""], [False, True, True]),
    ("fixed_value", False, ["False", "True", ""], [False, True, True]),
    ("fixed_value", 0.0, ["0.0", "0", ""], [False, True, True]),
    (" starts_with ", 0, ["001", "100", ""], [False, True, True]),
    ("ends_with", False, ["isFalse", "isTrue", ""], [False, True, True]),
    ("min_length", 0, ["", "0", "ABC"], [False, False, False]),
    ("exact_length", 0, ["", "0", " "], [False, True, True]),
    (" not_empty ", None, ["", "0", " "], [True, False, True]),
    ("fixed_value", " ", [" ", "", "  "], [False, True, True]),
    ("starts_with", " ", [" A", "A ", ""], [False, True, True]),
    ("ends_with", " ", ["A ", " A", ""], [False, True, True]),
    ("fixed_value", " A ", [" A ", "A", " A"], [False, True, True]),
])
def test_validated_rules_execute_with_identical_parameter_semantics(condition, value, values, expected_problems):
    rule = {"column": " Datei ", "condition": condition, "value": value}
    assert validate_audit_settings({"result_column": "Prüfung", "rules": [rule]}) == []
    source = pd.DataFrame({" Datei ": pd.Series(values, dtype="string")})
    result = audit_frame(source, [rule], "Prüfung")
    assert [bool(message) for message in result["Prüfung"]] == expected_problems
    pd.testing.assert_frame_equal(result[source.columns], source)
    assert list(result.columns) == [" Datei ", "Prüfung"]


def test_length_and_list_parameters_retain_their_specific_validation():
    assert AUDIT_LITERAL_RULES == {"fixed_value", "starts_with", "ends_with"}
    for condition, value in [("min_length", 0.0), ("exact_length", False),
                             ("max_length", -1), ("allowed_list", " ; \t ; ")]:
        errors = validate_audit_settings({"result_column": "Prüfung", "rules": [
            {"column": "K", "condition": condition, "value": value},
        ]})
        assert errors, (condition, value)
    assert validate_audit_settings({"result_column": "Prüfung", "rules": [
        {"column": " ", "condition": "not_empty"},
    ]})


@pytest.mark.parametrize("value", [
    "CON", "con.pdf", "NUL.txt", "pRn.xlsx", "AUX.csv", "COM1.csv", "LPT9.txt",
    "COM¹.csv", "com².xml", "COM³.pdf", "LPT¹", "lpt².csv", "LPT³.data",
    "CONIN$", "CONOUT$.txt", "NUL .txt", "COM1 .data", "CON.tar.gz",
])
def test_complete_filename_rejects_reserved_device_names_with_extensions(value):
    message = audit_problem("Dateiname", "windows_filename", "", value)
    assert "reservierter Gerätename" in message
    assert not message.endswith(".")
    # Character-only checks retain their original, deliberately narrower scope.
    assert audit_problem("Dateiname", "windows_chars", "", value) == ""


@pytest.mark.parametrize("value", [
    "", ".", "..", "report.", "report.pdf ", " ", "folder/file.csv",
    "folder\\file.csv", "C:\\report.csv", "a:b.csv", "bad?.csv", "bad|name",
    'bad"name', "bad<name>", "bad*name", "bad\x00name", "bad\x1fname",
    "bad\tname", "bad\nname", "a" * 256, "😀" * 128,
])
def test_complete_filename_rejects_invalid_components_without_treating_them_as_paths(value):
    assert audit_problem("Dateiname", "windows_filename", "", value)


@pytest.mark.parametrize("value", [
    "normal.pdf", "имя.pdf", "Müller.csv", "東京.xlsx", "😀.pdf", ".profile",
    "report", "CONSOLE.pdf", "COM0.csv", "COM10.csv", "LPT10.csv", "COM⁴.csv",
    "NUL_name.csv", " leading.csv", "\u00a0report.csv", "a" * 255,
    "😀" * 127 + "a", "a" * 251 + ".csv", "\ud800.csv",
])
def test_complete_filename_accepts_unicode_and_counts_utf16_units(value):
    assert audit_problem("Dateiname", "windows_filename", "", value) == ""


def test_filename_length_message_explains_utf16_boundary_and_new_rule_needs_no_value():
    message = audit_problem("Dateiname", "windows_filename", "", "😀" * 128)
    assert "256 UTF-16-Einheiten" in message and "maximal 255" in message
    conditions = [code for _label, code in AUDIT_CONDITIONS]
    assert conditions.index("windows_filename") == conditions.index("windows_chars") + 1
    assert conditions[-2:] == ["starts_with", "ends_with"]
    assert validate_audit_settings({"result_column": "Prüfung", "rules": [
        {"column": "Dateiname", "condition": " windows_filename ", "value": None},
    ]}) == []


@pytest.mark.parametrize("value,detail", [
    ("\u00a0report.pdf", "U+00A0"), ("report.pdf\u00a0", "U+00A0"),
    ("\treport.pdf", "Tabulator"), ("report.pdf\t", "U+0009"),
    ("\u202freport.pdf", "U+202F"), ("report.pdf\u2003", "U+2003"),
    ("\nreport.pdf", "U+000A"), (" \u00a0report.pdf\t", "U+0020"),
])
def test_edge_spaces_reports_unicode_whitespace_without_exposing_raw_control_characters(value, detail):
    message = audit_problem("Dateiname", "edge_spaces", "", value)
    assert message.startswith("Dateiname: Rand-Leerzeichen vorhanden")
    assert detail in message
    assert "\t" not in message and "\n" not in message and "\r" not in message


def test_ascii_edge_space_message_is_backwards_compatible_and_inner_spaces_are_allowed():
    assert audit_problem("Dateiname", "edge_spaces", "", " report.pdf ") == "Dateiname: Rand-Leerzeichen vorhanden"
    assert audit_problem("Dateiname", "edge_spaces", "", "re port.pdf") == ""
    assert audit_problem("Dateiname", "edge_spaces", "", "") == ""
    assert audit_problem("Dateiname", "edge_spaces", "", "report\u00a0name.pdf") == ""


def test_runtime_normalizes_padded_duplicate_before_disk_frequency_pass(runner):
    source = pd.DataFrame({
        " Schlüssel ": pd.Series(["001", "A", "B", "", pd.NA, "001", "A"], dtype="string"),
        "Dateiname": pd.Series([f"source_{i}.csv" for i in range(7)], dtype="string"),
    })
    ref = runner._persist_tabular_value(source, "source")
    runner.values["source"] = ref
    rule = {"column": " Schlüssel ", "condition": " duplicate ", "value": None}
    settings = {"result_column": "Prüfung", "rules": [rule]}
    assert validate_audit_settings(settings) == []
    outcome = runner._data_audit({"id": "audit", "output": "audited", "inputs": {"source": "source"}, "settings": settings})
    result = outcome.value.head(20)
    assert [bool(message) for message in result["Prüfung"]] == [True, True, False, False, False, True, True]
    assert "Fehlerhafte Zeilen: 4" in outcome.message
    assert rule["condition"] == " duplicate "
    pd.testing.assert_frame_equal(result[source.columns], source)
    pd.testing.assert_frame_equal(ref.head(20), source)


@pytest.mark.parametrize("condition,value,source_values,expected_errors", [
    (" min_length ", 0, ["", "0", pd.NA], [False, False, False]),
    (" fixed_value ", False, ["False", "True", pd.NA], [False, True, True]),
    (" starts_with ", 0, ["001", "100", pd.NA], [False, True, True]),
    (" starts_with ", " ", [" A", "A ", pd.NA], [False, True, True]),
])
def test_runtime_preserves_falsy_and_literal_parameters_across_chunks(runner, condition, value, source_values, expected_errors):
    frame = pd.DataFrame({" Datei ": pd.Series(source_values, dtype="string"),
                          "Dateiname": pd.Series(["A.csv", "B.csv", "C.csv"], dtype="string")})
    ref = runner._persist_tabular_value(frame, "source")
    runner.values["source"] = ref
    rule = {"column": " Datei ", "condition": condition, "value": value}
    outcome = runner._data_audit({"id": "audit", "output": "audited", "inputs": {"source": "source"},
                                 "settings": {"result_column": "Prüfung", "rules": [rule]}})
    output = outcome.value.head(20)
    assert [bool(message) for message in output["Prüfung"]] == expected_errors
    pd.testing.assert_frame_equal(output[frame.columns], frame)
    pd.testing.assert_frame_equal(ref.head(20), frame)
