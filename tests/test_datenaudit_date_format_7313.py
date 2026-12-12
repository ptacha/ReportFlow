"""Strict date text, calendar validity and unchanged Datenaudit source values."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path

import pandas as pd
import pytest

from app.core.audit_date_format import audit_date_format_problem, validate_audit_date_format
from app.core.execution import ScenarioValidationError
from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_DATE_FORMAT_PRESETS, AUDIT_PARAMETER_RULES,
    audit_frame, audit_problem, audit_text, validate_audit_settings,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


FORMAT_SELECTION_ERROR = "Nur vorgegebene Datumsformate sind zulässig; Format aus Liste auswählen"


@pytest.fixture
def runner(tmp_path: Path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    runtime = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "audit_date_regression", "name": "Audit date regression",
        "steps": [], "options": {"chunk_rows": 2},
    }, run_id="audit_date_regression")
    runtime.chunk_size = 2
    try:
        yield runtime
    finally:
        runtime.close()


@pytest.mark.parametrize("mask,text", [
    ("TT.MM.JJJJ", "24.10.2026"), ("TT/MM/JJJJ", "24/10/2026"),
    ("TT-MM-JJJJ", "24-10-2026"), ("MM/TT/JJJJ", "10/24/2026"),
    ("MM-TT-JJJJ", "10-24-2026"), ("JJJJ-MM-TT", "2026-10-24"),
    ("JJJJ/MM/TT", "2026/10/24"), ("JJJJ.MM.TT", "2026.10.24"),
])
def test_supported_date_masks_require_exact_text_and_a_real_date(mask, text):
    assert validate_audit_date_format(mask) == ""
    assert audit_date_format_problem(text, mask) == ""
    assert audit_problem("Datum", "date_format", mask, text) == ""
    settings = {"result_column": "Prüfung", "rules": [
        {"column": "Datum", "condition": "date_format", "value": mask},
    ]}
    assert validate_audit_settings(settings) == []


@pytest.mark.parametrize("mask,text", [
    ("DD/MM/YYYY", "24/10/2026"), ("YYYY-MM-DD", "2026-10-24"),
    ("TTMMJJJJ", "24102026"), ("JJJJMMTT", "20261024"),
    ("DDMMYYYY", "24102026"), ("YYYYMMDD", "20261024"),
    ("TT.MM.JJ", "24.10.26"), ("MM/DD/YY", "10/24/26"),
    ("TTMMJJ", "241026"), ("%d.%m.%Y", "24.10.2026"),
    ("%Y-%m-%d", "2026-10-24"), ("%m/%d/%y", "10/24/26"),
    ("%d%m%Y", "24102026"), ("%d %% %m %% %Y", "24 % 10 % 2026"),
    ("%d. Tag im %m. Monat %Y", "24. Tag im 10. Monat 2026"),
    (" TT.MM.JJJJ ", " 24.10.2026 "),
    ("TT MM JJJJ", "24 10 2026"),
])
def test_previously_supported_custom_masks_are_rejected_instead_of_silently_normalized(mask, text):
    assert validate_audit_date_format(mask) == FORMAT_SELECTION_ERROR
    for source_text in (text, ""):
        assert FORMAT_SELECTION_ERROR in audit_date_format_problem(source_text, mask)
        assert FORMAT_SELECTION_ERROR in audit_problem("Datum", "date_format", mask, source_text)
    settings = {"result_column": "Prüfung", "rules": [
        {"column": "Datum", "condition": "date_format", "value": mask},
    ]}
    assert validate_audit_settings(settings) == [f"Prüfregel 1: {FORMAT_SELECTION_ERROR}"]


def test_date_rule_is_shared_and_keeps_boundary_conditions_at_the_end():
    assert AUDIT_DATE_FORMAT_PRESETS == (
        "TT.MM.JJJJ", "TT/MM/JJJJ", "TT-MM-JJJJ", "MM/TT/JJJJ",
        "MM-TT-JJJJ", "JJJJ-MM-TT", "JJJJ/MM/TT", "JJJJ.MM.TT",
    )
    codes = [code for _label, code in AUDIT_CONDITIONS]
    assert codes.index("date_format") == codes.index("windows_filename") + 1
    assert codes[-2:] == ["starts_with", "ends_with"]
    assert "date_format" in AUDIT_PARAMETER_RULES


@pytest.mark.parametrize("text,valid", [
    ("29.02.2000", True), ("29.02.2024", True), ("29.02.1900", False),
    ("29.02.2100", False), ("29.02.2026", False), ("31.02.2026", False),
    ("31.04.2026", False), ("30.04.2026", True), ("31.12.9999", True),
    ("01.01.0001", True), ("01.01.0000", False), ("00.10.2026", False),
    ("32.10.2026", False), ("24.00.2026", False), ("24.13.2026", False),
])
def test_gregorian_calendar_boundaries_are_distinguished_from_format_errors(text, valid):
    problem = audit_date_format_problem(text, "TT.MM.JJJJ")
    if valid:
        assert problem == ""
    else:
        assert "ungültiges Kalenderdatum" in problem
        assert 'erwartet "TT.MM.JJJJ"' in problem
        assert f'Wert "{text}"' in problem
        assert not problem.endswith(".")


@pytest.mark.parametrize("text,mask", [
    ("29.02.00", "TT.MM.JJ"), ("29.02.24", "TT.MM.JJ"),
    ("29.02.01", "TT.MM.JJ"), ("29.02.68", "TT.MM.JJ"),
    ("29.02.69", "TT.MM.JJ"), ("29.02.96", "TT.MM.JJ"),
    ("29.02.00", "%d.%m.%y"), ("29.02.01", "%d.%m.%y"),
])
def test_two_digit_year_masks_are_rejected_independently_of_calendar_validity(mask, text):
    problem = audit_date_format_problem(text, mask)
    assert FORMAT_SELECTION_ERROR in problem
    assert "ungültige Maske" in problem


@pytest.mark.parametrize("text", [
    "1.02.2026", "01.2.2026", "1.2.2026", "001.02.2026", "01.002.2026",
    "01.02.26", "01.02.026", "01.02.02026", "2026-02-01", "01/02/2026",
    "01-02-2026", "01022026", " 01.02.2026", "01.02.2026 ",
    "\t01.02.2026", "01.02.2026\t", "01.02.2026\n", "01.02.2026\r\n",
    "\u00a001.02.2026", "01.02.2026\u00a0", "\ufeff01.02.2026",
    "٠١.٠٢.٢٠٢٦", "０１.０２.２０２６", "01.02.2026 trailing", " ", "\t", "\u00a0",
])
def test_format_mismatches_do_not_trim_guess_or_accept_non_ascii_digits(text):
    problem = audit_date_format_problem(text, "TT.MM.JJJJ")
    assert "anderes Format" in problem
    assert 'erwartet "TT.MM.JJJJ"' in problem
    assert "Wert " in problem
    assert not problem.endswith(".")


@pytest.mark.parametrize("text,mask", [
    ("1.02.2026", "TT.MM.JJJJ"), ("01.2.2026", "TT.MM.JJJJ"),
    ("01.02.26", "TT.MM.JJJJ"), ("01.02.20266", "TT.MM.JJJJ"),
    ("2026-2-01", "JJJJ-MM-TT"), ("2026-02-1", "JJJJ-MM-TT"),
    ("2/01/2026", "MM/TT/JJJJ"), ("02/1/2026", "MM/TT/JJJJ"),
])
def test_padding_is_strict_for_each_selected_field_order(text, mask):
    assert "anderes Format" in audit_date_format_problem(text, mask)


@pytest.mark.parametrize("mask", [
    "", " \t ", "TT.MM", "MM.JJJJ", "TT.JJJJ", "JJJJ", "TT.MM.JJJJ TT",
    "TT.MM.JJJJ MM", "TT.MM.JJJJ JJ", "TT.MM.YYYY YYYY", "D.M.YYYY",
    "TT.MMM.JJJJ", "tt.mm.jjjj", "TT.MM.JJJ", "%d.%m.%Y %H", "%e.%m.%Y",
    "%#d.%m.%Y", "%d.%m.%Y%", "%d.%m", "%d.%d.%Y", "%d.%m.%Y %y",
    " TT.MM.JJJJ", "TT.MM.JJJJ ", "\tTT.MM.JJJJ", "TT.MM.JJJJ\n",
    "\u00a0TT.MM.JJJJ", "TT.MM.JJJJ\u00a0", "TT\u2024MM\u2024JJJJ",
])
def test_unlisted_masks_fail_configuration_without_whitespace_case_or_unicode_normalization(mask):
    assert validate_audit_date_format(mask) == FORMAT_SELECTION_ERROR
    errors = validate_audit_settings({"result_column": "Prüfung", "rules": [
        {"column": "Datum", "condition": "date_format", "value": mask},
    ]})
    assert len(errors) == 1 and errors[0].startswith("Prüfregel 1: ")
    assert FORMAT_SELECTION_ERROR in errors[0]
    problem = audit_date_format_problem("24.10.2026", mask)
    assert "ungültige Maske" in problem and FORMAT_SELECTION_ERROR in problem
    assert FORMAT_SELECTION_ERROR in audit_date_format_problem("", mask)


@pytest.mark.parametrize("value", [None, False, 0, 0.0, ["TT.MM.JJJJ"], {"format": "TT.MM.JJJJ"}])
def test_json_parameter_types_cannot_bypass_the_exact_preset_whitelist(value):
    settings = {"result_column": "Prüfung", "rules": [
        {"column": "Datum", "condition": "date_format", "value": value},
    ]}
    before = deepcopy(settings)
    assert validate_audit_settings(settings) == [f"Prüfregel 1: {FORMAT_SELECTION_ERROR}"]
    assert validate_audit_date_format(value) == FORMAT_SELECTION_ERROR
    assert FORMAT_SELECTION_ERROR in audit_date_format_problem("", value)
    assert settings == before


@pytest.mark.parametrize("value", [None, pd.NA, pd.NaT, float("nan"), ""])
def test_empty_cells_pass_date_format_and_can_be_required_by_not_empty(value):
    text = audit_text(value)
    assert text == ""
    assert audit_problem("Datum", "date_format", "TT.MM.JJJJ", text) == ""
    assert audit_problem("Datum", "not_empty", "", text) == "Datum: Wert fehlt"


def test_diagnostics_escape_control_characters_quotes_and_surrogates_and_bound_large_values():
    text = '\n\t"' + "abcdef" * 1000 + "\ud800"
    problem = audit_date_format_problem(text, "TT.MM.JJJJ")
    assert 'erwartet "TT.MM.JJJJ"' in problem
    assert r'\n\t\"' in problem
    assert "..." in problem
    assert len(problem) < 300
    assert not any(char in problem for char in "\r\n\t\u2013\u2014")
    assert not problem.endswith(".")
    short = audit_date_format_problem("\ud800", "TT.MM.JJJJ")
    assert r"\ud800" in short and "\ud800" not in short


@pytest.mark.parametrize("value,mask,valid", [
    (date(2026, 10, 24), "JJJJ-MM-TT", True),
    (date(2026, 10, 24), "TT.MM.JJJJ", False),
    (datetime(2026, 10, 24, 12, 30), "JJJJ-MM-TT", False),
    (pd.Timestamp("2026-10-24"), "JJJJ-MM-TT", False),
    (20261024, "JJJJ-MM-TT", False),
    (20261024.0, "JJJJ-MM-TT", False),
    (False, "TT.MM.JJJJ", False),
    ("00102026", "TT.MM.JJJJ", False),
])
def test_native_values_follow_existing_audit_text_without_date_conversion(value, mask, valid):
    source = pd.DataFrame({"Datum": pd.Series([value], dtype=object),
                           "Dateiname": pd.Series(["Quelle.csv"], dtype="string")})
    before = source.copy(deep=True)
    original_type = type(source.iloc[0, 0])
    result = audit_frame(source, [{"column": "Datum", "condition": "date_format", "value": mask}], "Prüfung")
    assert bool(result.iloc[0]["Prüfung"]) is not valid
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(result[source.columns], before)
    assert type(source.iloc[0, 0]) is original_type
    assert type(result.iloc[0, 0]) is original_type


@pytest.mark.parametrize("mask,expected_problems", [
    ("TT.MM.JJJJ", [False, True, False]),
    (" TT.MM.JJJJ ", [True, True, True]),
])
def test_padded_rule_codes_preserve_sources_but_cannot_normalize_unlisted_mask_spaces(mask, expected_problems):
    source = pd.DataFrame({
        " Datum ": pd.Series([" 24.10.2026 ", "24.10.2026", pd.NA], dtype="string"),
        "Dateiname": pd.Series(["001.csv", "Müller.CSV", "имя.csv"], dtype="string"),
        "Zahl": pd.Series([9007199254740993, 0, pd.NA], dtype="Int64"),
    }, index=[2, 0, 1])
    before = source.copy(deep=True)
    rule = {"column": " Datum ", "condition": " date_format ", "value": mask}
    settings = {"result_column": "Prüfung", "rules": [rule]}
    settings_before = deepcopy(settings)
    assert bool(validate_audit_settings(settings)) is (mask != "TT.MM.JJJJ")
    result = audit_frame(source, [rule], "Prüfung")
    assert [bool(value) for value in result["Prüfung"]] == expected_problems
    assert settings == settings_before
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(result[source.columns], before)


def test_runtime_date_format_checks_all_disk_chunks_and_preserves_filename_and_dtypes(runner):
    source = pd.DataFrame({
        "Datum": pd.Series(["24.10.2026", "31.02.2026", "2026-10-24", "", pd.NA, "29.02.2024", " 24.10.2026"], dtype="string"),
        "Dateiname": pd.Series([f"Quelle_{i:03}.csv" for i in range(7)], dtype="string"),
        "Zahl": pd.Series([9007199254740993, 0, 1, pd.NA, 99, 8, 7], dtype="Int64"),
        "Aktiv": pd.Series([True, False, pd.NA, True, False, True, pd.NA], dtype="boolean"),
        "Zeit": pd.Series([pd.Timestamp("2026-10-24"), pd.NaT, pd.NaT, pd.NaT, pd.NaT, pd.NaT, pd.NaT]),
    })
    before = source.copy(deep=True)
    rule = {"column": "Datum", "condition": " date_format ", "value": "TT.MM.JJJJ"}
    rule_before = deepcopy(rule)
    ref = runner._persist_tabular_value(source, "source")
    runner.values["source"] = ref
    outcome = runner._data_audit({"id": "audit", "output": "audited", "inputs": {"source": "source"},
                                 "settings": {"result_column": "Prüfung", "rules": [rule]}})
    output = outcome.value.head(20)
    assert [bool(message) for message in output["Prüfung"]] == [False, True, True, False, False, False, True]
    assert "ungültiges Kalenderdatum" in output.loc[1, "Prüfung"]
    assert "anderes Format" in output.loc[2, "Prüfung"]
    assert "Geprüfte Zeilen: 7; Fehlerhafte Zeilen: 3; Fehlerfreie Zeilen: 4" in outcome.message
    assert rule == rule_before
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(output[source.columns], before)
    pd.testing.assert_frame_equal(ref.head(20), before)


def test_runtime_rejects_incomplete_mask_before_producing_output(runner):
    source = pd.DataFrame({"Datum": ["24.10.2026"], "Dateiname": ["001.csv"]}, dtype="string")
    ref = runner._persist_tabular_value(source, "source")
    runner.values["source"] = ref
    with pytest.raises(ValueError, match=f"Datenaudit: Prüfregel 1: {FORMAT_SELECTION_ERROR}"):
        runner._data_audit({"id": "audit", "output": "audited", "inputs": {"source": "source"},
                            "settings": {"result_column": "Prüfung", "rules": [
                                {"column": "Datum", "condition": "date_format", "value": "TT.MM"},
                            ]}})
    pd.testing.assert_frame_equal(ref.head(20), source)


def _json_pipeline(tmp_path: Path, mask: str, valid_text: str, invalid_text: str):
    source = pd.DataFrame({
        "Datum": pd.Series([valid_text, invalid_text, "", " "], dtype="string"),
        "Dateiname": pd.Series(["0001.csv", "Müller.CSV", "имя.csv", "報告.csv"], dtype="string"),
    })
    csv_path = tmp_path / "source.csv"
    source.to_csv(csv_path, index=False, sep=";", encoding="utf-8-sig")
    output_path = tmp_path / "report.xlsx"
    load_settings = {**deepcopy(STEP_TEMPLATES["csv_load"]), "file": str(csv_path),
                     "csv_format_mode": "automatic", "discovered_columns": list(source.columns),
                     "selected_columns": list(source.columns), "add_source_file_column": False,
                     "add_source_path_column": False}
    audit_settings = {**deepcopy(STEP_TEMPLATES["data_audit"]), "result_column": "Prüfung",
                      "rules": [{"column": "Datum", "condition": "date_format", "value": mask}]}
    export_settings = {**deepcopy(STEP_TEMPLATES["excel_export"]), "output_file_name": str(output_path),
                       "overwrite": True, "include_run_info": False,
                       "sheets": [{"input": "source", "sheet_name": "Datenaudit",
                                   "selected_columns": ["Datum", "Dateiname", "Prüfung"]}]}
    scenario = {"id": "audit_preset_json", "name": "Datumsformat aus Liste", "options": {}, "steps": [
        {"id": "csv", "name": "CSV lesen", "type": "csv_load", "output": "source", "inputs": {}, "settings": load_settings},
        {"id": "audit", "name": "Datumsformat prüfen", "type": "data_audit", "output": "audited", "inputs": {"source": "source"}, "settings": audit_settings},
        {"id": "excel", "name": "Excel schreiben", "type": "excel_export", "output": "exported", "inputs": {"source": "audited"}, "settings": export_settings},
    ]}
    imported_json = tmp_path / "imported_scenario.json"
    imported_json.write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")
    imported_scenario = json.loads(imported_json.read_text(encoding="utf-8"))
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    runtime = ScenarioRunner(ScenarioRepository(paths), paths, imported_scenario, run_id="audit_preset_json")
    runtime.chunk_size = 2
    return runtime, imported_json, csv_path, output_path, source


@pytest.mark.parametrize("mask,valid_text,invalid_calendar", [
    ("TT.MM.JJJJ", "24.10.2026", "31.02.2026"),
    ("TT/MM/JJJJ", "24/10/2026", "31/02/2026"),
    ("TT-MM-JJJJ", "24-10-2026", "31-02-2026"),
    ("MM/TT/JJJJ", "10/24/2026", "02/31/2026"),
    ("MM-TT-JJJJ", "10-24-2026", "02-31-2026"),
    ("JJJJ-MM-TT", "2026-10-24", "2026-02-31"),
    ("JJJJ/MM/TT", "2026/10/24", "2026/02/31"),
    ("JJJJ.MM.TT", "2026.10.24", "2026.02.31"),
])
def test_all_eight_presets_execute_imported_json_csv_audit_and_excel_pipeline(tmp_path, mask, valid_text, invalid_calendar):
    from app.excel_compat import import_openpyxl

    runtime, imported_json, csv_path, output_path, source = _json_pipeline(tmp_path, mask, valid_text, invalid_calendar)
    csv_before = csv_path.read_bytes()
    json_before = imported_json.read_bytes()
    try:
        result = runtime.run()
        assert result["status"] == "success", result
        audited = runtime.values["audited"].head(20)
        pd.testing.assert_frame_equal(audited[source.columns], source)
        assert [bool(message) for message in audited["Prüfung"]] == [False, True, False, True]
        assert "ungültiges Kalenderdatum" in audited.loc[1, "Prüfung"]
        assert "anderes Format" in audited.loc[3, "Prüfung"]
        assert f'erwartet "{mask}"' in audited.loc[1, "Prüfung"]
        assert result["datensatzbilanz"]["status"] == "OK"
        workbook = import_openpyxl().load_workbook(output_path, read_only=True, data_only=False)
        try:
            rows = list(workbook["Datenaudit"].values)
            assert rows[0] == ("Datum", "Dateiname", "Prüfung")
            assert [[row[0] or "", row[1]] for row in rows[1:]] == source.values.tolist()
            assert [bool(row[2]) for row in rows[1:]] == [False, True, False, True]
        finally:
            workbook.close()
        assert csv_path.read_bytes() == csv_before
        assert imported_json.read_bytes() == json_before
    finally:
        runtime.close()


@pytest.mark.parametrize("mask", [
    "DD/MM/YYYY", "YYYYMMDD", "%d.%m.%Y", "TT.MM.JJ", " TT.MM.JJJJ ", "", "TT.MM",
])
def test_imported_json_custom_formats_stop_scenario_before_output_or_source_execution(tmp_path, mask):
    runtime, imported_json, csv_path, output_path, _source = _json_pipeline(tmp_path, mask, "24.10.2026", "31.02.2026")
    csv_before = csv_path.read_bytes()
    json_before = imported_json.read_bytes()
    try:
        assert runtime.scenario["steps"][1]["settings"]["rules"][0]["value"] == mask
        with pytest.raises(ScenarioValidationError, match=FORMAT_SELECTION_ERROR):
            runtime.run()
        assert runtime.values == {}
        assert runtime.table_store is None
        assert not output_path.exists()
        assert csv_path.read_bytes() == csv_before
        assert imported_json.read_bytes() == json_before
        assert runtime.scenario["steps"][1]["settings"]["rules"][0]["value"] == mask
    finally:
        runtime.close()
