"""Calendar-only validity and current date presentation through real imports."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

import pandas as pd
import pytest

from app.core.audit_date_format import AUDIT_DATE_FORMAT_PRESETS, audit_valid_date_problem
from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_PARAMETER_RULES, audit_frame, audit_problem,
    audit_text, validate_audit_settings,
)
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.preview_data import apply_preview_display_formats
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    runtime = ScenarioRunner(ScenarioRepository(paths), paths,
                             {"id": "two_date_checks", "name": "Two date checks", "steps": [], "options": {}},
                             run_id="two_date_checks")
    runtime.chunk_size = 2
    try:
        yield runtime
    finally:
        runtime.close()


@pytest.mark.parametrize("text", [
    "10.01.2026", "10/01/2026", "10-01-2026", "01/10/2026", "01-10-2026",
    "2026-01-10", "2026/01/10", "2026.01.10",
    "1.2.2026", "1/2/2026", "1-2-2026", "2026-1-2", "2026/1/2", "2026.1.2",
    "29.02.2024", "02/29/2024", "02-29-2024", "29.02.2000", "31.12.9999", "01.01.0001",
    # Existence under one allowed layout is sufficient; no locale is assigned.
    "07/02/2026", "02/07/2026", "31/01/2026", "01/31/2026",
    "2026-01-10 00:00:00", "2026-01-10 23:59:59", "2024-02-29 12:30:05.123456",
    "2026-01-10 12:30:05.123456789", "2026-01-10 12:30:05.1",
    "2026-01-10 12:30:05+02:00", "2026-01-10 12:30:05-05:30",
    "2026-01-10 12:30:05.123456+02:30", "2026-01-10 12:30:05+23:59",
])
def test_calendar_check_accepts_supported_dates_without_requiring_one_spelling(text):
    assert audit_valid_date_problem(text) == ""
    assert audit_problem("Datum", "valid_date", "", text) == ""


@pytest.mark.parametrize("text,reason", [
    ("31.02.2026", "ungültiges Kalenderdatum"),
    ("29.02.1900", "ungültiges Kalenderdatum"),
    ("29.02.2100", "ungültiges Kalenderdatum"),
    ("2026-02-29", "ungültiges Kalenderdatum"),
    ("31/04/2026", "ungültiges Kalenderdatum"),
    ("04/31/2026", "ungültiges Kalenderdatum"),
    ("00.01.2026", "ungültiges Kalenderdatum"),
    ("01.00.2026", "ungültiges Kalenderdatum"),
    ("01.01.0000", "ungültiges Kalenderdatum"),
    ("2026-13-01", "ungültiges Kalenderdatum"),
    ("32/12/2026", "ungültiges Kalenderdatum"),
    ("12/32/2026", "ungültiges Kalenderdatum"),
    ("2026-02-31 00:00:00", "ungültiges Datum oder ungültige Uhrzeit"),
    ("2026-01-10 24:00:00", "ungültiges Datum oder ungültige Uhrzeit"),
    ("2026-01-10 23:60:00", "ungültiges Datum oder ungültige Uhrzeit"),
    ("2026-01-10 23:59:60", "ungültiges Datum oder ungültige Uhrzeit"),
    ("2026-01-10 00:00:00+24:00", "ungültiger UTC-Versatz"),
    ("2026-01-10 00:00:00+01:60", "ungültiger UTC-Versatz"),
    ("2026-01-10 00:00:00-01:99", "ungültiger UTC-Versatz"),
    ("2026-01-10 00:00:00+99:00", "ungültiger UTC-Versatz"),
    ("20260110", "kein unterstütztes Datumsformat"),
    ("10.01.26", "kein unterstütztes Datumsformat"),
    ("10 January 2026", "kein unterstütztes Datumsformat"),
    (" 10.01.2026", "kein unterstütztes Datumsformat"),
    ("10.01.2026 ", "kein unterstütztes Datumsformat"),
    ("\t10.01.2026", "kein unterstütztes Datumsformat"),
    ("10.01.2026\n", "kein unterstütztes Datumsformat"),
    ("2026-01-10T00:00:00", "kein unterstütztes Datumsformat"),
    ("2026-01-10 00:00", "kein unterstütztes Datumsformat"),
    ("2026-01-10 00:00:00Z", "kein unterstütztes Datumsformat"),
    ("2026-01-10 00:00:00+0200", "kein unterstütztes Datumsformat"),
    ("2026-01-10 00:00:00.1234567890", "kein unterstütztes Datumsformat"),
    ("１０.０１.２０２６", "kein unterstütztes Datumsformat"),
    (" ", "kein unterstütztes Datumsformat"),
    ("False", "kein unterstütztes Datumsformat"),
])
def test_calendar_failures_are_specific_without_guessing_or_trimming(text, reason):
    issue = audit_valid_date_problem(text)
    assert reason in issue
    assert "Wert " in issue
    assert not issue.endswith(".")
    assert not any(char in issue for char in "\r\n\t\u2013\u2014")


@pytest.mark.parametrize("value", [None, pd.NA, pd.NaT, float("nan"), ""])
def test_empty_date_values_are_optional_until_required_separately(value):
    text = audit_text(value)
    assert audit_valid_date_problem(text) == ""
    assert audit_problem("Datum", "not_empty", "", text) == "Datum: Wert fehlt"


def test_valid_date_registration_needs_no_value_and_keeps_existing_mask_presets():
    assert ("Gültiges Datum", "valid_date") in AUDIT_CONDITIONS
    assert "valid_date" not in AUDIT_PARAMETER_RULES
    assert len(AUDIT_PARAMETER_RULES) == 8
    assert len(AUDIT_DATE_FORMAT_PRESETS) == 8
    assert validate_audit_settings({"result_column": "Prüfung", "rules": [
        {"column": "Datum", "condition": "valid_date", "value": ""},
    ]}) == []


def test_valid_date_diagnostics_escape_controls_surrogates_and_bound_large_text():
    issue = audit_valid_date_problem('\n\t"' + "a" * 6000 + "\ud800")
    assert r'\n\t\"' in issue
    assert "..." in issue
    assert len(issue) < 250
    issue = audit_valid_date_problem("\ud800")
    assert r"\ud800" in issue and "\ud800" not in issue


@pytest.mark.parametrize("value", [
    date(2026, 1, 10), datetime(2026, 1, 10, 15, 30, 5),
    datetime(2026, 1, 10, 15, 30, 5, tzinfo=timezone(timedelta(hours=2))),
    pd.Timestamp("2026-01-10 15:30:05.123456789"),
])
def test_native_current_dates_are_valid_without_changing_the_source_value(value):
    source = pd.DataFrame({"Datum": pd.Series([value], dtype=object)})
    before = source.copy(deep=True)
    result = audit_frame(source, [{"column": "Datum", "condition": "valid_date"}], "Prüfung")
    assert result["Prüfung"].tolist() == [""]
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(result[source.columns], before)


FORMATS = [
    ("TT.MM.JJJJ", "%d.%m.%Y"), ("TT/MM/JJJJ", "%d/%m/%Y"),
    ("TT-MM-JJJJ", "%d-%m-%Y"), ("MM/TT/JJJJ", "%m/%d/%Y"),
    ("MM-TT-JJJJ", "%m-%d-%Y"), ("JJJJ-MM-TT", "%Y-%m-%d"),
    ("JJJJ/MM/TT", "%Y/%m/%d"), ("JJJJ.MM.TT", "%Y.%m.%d"),
]


@pytest.mark.parametrize("mask,display_format", FORMATS)
def test_strict_format_uses_current_typed_date_presentation_only(mask, display_format):
    source = pd.DataFrame({"Datum": [date(2026, 1, 10)], "Dateiname": ["0001.csv"]})
    before = source.copy(deep=True)
    rules = [{"column": "Datum", "condition": "date_format", "value": mask}]
    actual = audit_frame(source, rules, "Prüfung", display_formats={"Datum": display_format})
    assert actual["Prüfung"].tolist() == [""]
    assert apply_preview_display_formats(source, {"Datum": display_format})["Datum"].iloc[0] == date(2026, 1, 10).strftime(display_format)
    pd.testing.assert_frame_equal(actual[source.columns], before)
    pd.testing.assert_frame_equal(source, before)


def test_display_formats_do_not_rewrite_strings_or_other_audit_rules():
    source = pd.DataFrame({"Datum": pd.Series(["2026-01-10", date(2026, 1, 10)], dtype=object)})
    before = source.copy(deep=True)
    rules = [{"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"},
             {"column": "Datum", "condition": "fixed_value", "value": "2026-01-10"}]
    result = audit_frame(source, rules, "Prüfung", display_formats={"Datum": "%d.%m.%Y"})
    assert "anderes Format" in result["Prüfung"].iloc[0]
    assert "Festwert" not in result["Prüfung"].iloc[0]
    assert result["Prüfung"].iloc[1] == ""
    pd.testing.assert_frame_equal(result[source.columns], before)


@pytest.mark.parametrize("display_format,strict_passes", [
    ("%d.%m.%Y %H:%M:%S", False), ("%d.%m.%Y", True), ("", False),
])
def test_datetime_uses_complete_selected_presentation_without_implicit_time_truncation(display_format, strict_passes):
    source = pd.DataFrame({"Datum": [datetime(2026, 1, 10, 15, 30, 5)]})
    rules = [{"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"},
             {"column": "Datum", "condition": "valid_date"}]
    result = audit_frame(source, rules, "Prüfung", display_formats={"Datum": display_format})
    assert bool(result["Prüfung"].iloc[0]) is not strict_passes
    assert "Gültiges Datum" not in result["Prüfung"].iloc[0]
    pd.testing.assert_frame_equal(result[source.columns], source)


def test_runtime_audit_preserves_date_metadata_and_uses_it_across_chunks(runner):
    source = pd.DataFrame({"Datum": [date(2026, 1, 10), None, date(2024, 2, 29), date(2000, 2, 29)],
                           "Dateiname": pd.Series(["0001.csv", "002.csv", "Müller.csv", "報告.csv"], dtype="string")})
    runner._store().append_frame("source", source, create=True,
                                logical_types={"Datum": "date", "Dateiname": "text"},
                                display_formats={"Datum": "%d.%m.%Y"})
    ref = runner._store().ref("source")
    before = ref.head(20)
    runner.values["source"] = ref
    outcome = runner._data_audit({"inputs": {"source": "source"}, "output": "audited", "settings": {
        "result_column": "Prüfung", "rules": [
            {"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"},
            {"column": "Datum", "condition": "valid_date"},
            {"column": "Datum", "condition": "not_empty"},
        ]}})
    actual = outcome.value.head(20)
    assert actual["Prüfung"].tolist() == ["", "Datum: Wert fehlt", "", ""]
    assert outcome.value.logical_types == {**ref.logical_types, "Prüfung": "text"}
    assert outcome.value.display_formats == ref.display_formats
    pd.testing.assert_frame_equal(actual[list(ref.columns)], before)
    pd.testing.assert_frame_equal(ref.head(20), before)
    assert "Geprüfte Zeilen: 4; Fehlerhafte Zeilen: 1; Fehlerfreie Zeilen: 3" in outcome.message


@pytest.mark.parametrize("kind", ["csv", "excel_text", "excel_date"])
def test_real_import_conversion_two_checks_and_excel_export(runner, tmp_path, kind):
    original_text = "10.01.2026"
    if kind == "csv":
        source_path = tmp_path / "dates.csv"
        source_path.write_text("ID;Datum\n0001;10.01.2026\n0002;29.02.2024\n", encoding="utf-16")
        settings = {**deepcopy(STEP_TEMPLATES["csv_load"]), "file": str(source_path),
                    "csv_format_mode": "automatic", "discovered_columns": ["ID", "Datum"]}
        load = runner._csv_load
    else:
        source_path = tmp_path / "dates.xlsx"
        book = import_openpyxl().Workbook()
        sheet = book.active
        sheet.title = "Data"
        sheet.append(["ID", "Datum"])
        sheet.append(["0001", datetime(2026, 1, 10) if kind == "excel_date" else original_text])
        sheet.append(["0002", datetime(2024, 2, 29) if kind == "excel_date" else "29.02.2024"])
        sheet["B2"].number_format = sheet["B3"].number_format = "dd.mm.yyyy"
        book.save(source_path)
        book.close()
        settings = {**deepcopy(STEP_TEMPLATES["excel_load"]), "file": str(source_path),
                    "sheet": "Data", "add_source_sheet_column": False}
        load = runner._excel_load
    original_bytes = source_path.read_bytes()
    raw = load({"inputs": {}, "output": "raw", "settings": settings})
    runner.values["raw"] = raw
    raw_before = raw.head(20)
    assert raw.logical_types["Datum"] == "text"
    assert raw_before["Datum"].iloc[0] == ("2026-01-10 00:00:00" if kind == "excel_date" else original_text)
    audit_settings = {"result_column": "Prüfung", "rules": [
        {"column": "Datum", "condition": "valid_date"},
        {"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"},
    ]}
    before_audit = runner._data_audit({"inputs": {"source": "raw"}, "output": "before",
                                       "settings": audit_settings}).value
    assert [bool(value) for value in before_audit.head(20)["Prüfung"]] == [kind == "excel_date"] * 2
    convert_settings = {**deepcopy(STEP_TEMPLATES["convert_data_type"]),
                        "rules": [{"column": "Datum", "operations": ["to_date"]}],
                        "source_date_format": "%d.%m.%Y", "target_date_format": "%d.%m.%Y"}
    typed = runner._convert_data_types({"inputs": {"source": "raw"}, "output": "typed", "settings": convert_settings})
    runner.values["typed"] = typed
    typed_before = typed.head(20)
    assert typed.logical_types["Datum"] == "date"
    assert typed.display_formats["Datum"] == "%d.%m.%Y"
    audited = runner._data_audit({"inputs": {"source": "typed"}, "output": "audited", "settings": audit_settings}).value
    runner.values["audited"] = audited
    assert audited.head(20)["Prüfung"].tolist() == ["", ""]
    assert audited.display_formats == typed.display_formats
    pd.testing.assert_frame_equal(audited.head(20)[list(typed.columns)], typed_before)
    pd.testing.assert_frame_equal(raw.head(20), raw_before)
    output_path = tmp_path / "report.xlsx"
    export = {**deepcopy(STEP_TEMPLATES["excel_export"]), "output_file_name": str(output_path),
              "overwrite": True, "include_run_info": False,
              "sheets": [{"input": "source", "sheet_name": "Data", "selected_columns": ["ID", "Datum", "Prüfung"]}]}
    runner._excel_export({"id": "export", "type": "excel_export", "inputs": {"source": "audited"},
                          "output": "exported", "settings": export})
    book = import_openpyxl().load_workbook(output_path, read_only=True, data_only=True)
    try:
        sheet = book["Data"]
        assert sheet["A2"].value == "0001"
        assert sheet["B2"].value in (date(2026, 1, 10), datetime(2026, 1, 10))
        assert sheet["B2"].number_format == "dd.mm.yyyy"
        assert sheet["C2"].value in (None, "")
        assert sheet["C3"].value in (None, "")
    finally:
        book.close()
    assert source_path.read_bytes() == original_bytes


def test_imported_json_runs_both_date_rules_exports_original_text_and_balances_all_rows(tmp_path):
    source_path = tmp_path / "dates.csv"
    texts = ["10.01.2026", "2026-01-10 00:00:00", "31.02.2026", "1.2.2026", "", "2026-01-10 99:00:00"]
    source_path.write_text("ID;Datum\n" + "".join(f"{index:04};{text}\n" for index, text in enumerate(texts, 1)),
                           encoding="utf-16")
    output_path = tmp_path / "report.xlsx"
    scenario = {"id": "both_date_rules_json", "name": "Datenaudit", "options": {}, "steps": [
        {"id": "load", "name": "CSV lesen", "type": "csv_load", "inputs": {}, "output": "raw",
         "settings": {**deepcopy(STEP_TEMPLATES["csv_load"]), "file": str(source_path),
                      "discovered_columns": ["ID", "Datum"]}},
        {"id": "audit", "name": "Datumswerte prüfen", "type": "data_audit", "inputs": {"source": "raw"},
         "output": "checked", "settings": {**deepcopy(STEP_TEMPLATES["data_audit"]),
            "result_column": "Prüfung", "highlight_errors": True, "highlight_success": True, "rules": [
                {"column": "Datum", "condition": "valid_date", "value": ""},
                {"column": "Datum", "condition": "date_format", "value": "TT.MM.JJJJ"},
            ]}},
        {"id": "export", "name": "Excel schreiben", "type": "excel_export", "inputs": {"source": "checked"},
         "output": "exported", "settings": {**deepcopy(STEP_TEMPLATES["excel_export"]),
            "output_file_name": str(output_path), "overwrite": True, "include_run_info": False,
            "sheets": [{"input": "source", "sheet_name": "Data", "selected_columns": ["ID", "Datum", "Prüfung"]}]}},
    ]}
    json_path = tmp_path / "scenario.json"
    json_path.write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")
    original_csv, original_json = source_path.read_bytes(), json_path.read_bytes()
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    runtime = ScenarioRunner(ScenarioRepository(paths), paths,
                             json.loads(json_path.read_text(encoding="utf-8")), run_id="both_date_rules_json")
    runtime.chunk_size = 2
    try:
        result = runtime.run()
        assert result["status"] == "success", result
        raw = runtime.values["raw"].head(20)
        checked = runtime.values["checked"].head(20)
        assert raw["Datum"].tolist() == texts
        pd.testing.assert_frame_equal(checked[list(raw.columns)], raw)
        messages = checked["Prüfung"].tolist()
        assert ["Gültiges Datum" in message for message in messages] == [False, False, True, False, False, True]
        assert ["Datumsformat prüfen" in message for message in messages] == [False, True, True, True, False, True]
        assert result["datensatzbilanz"]["status"] == "OK", result
        total = result["datensatzbilanz"]["total"]
        assert total["source_rows"] == total["included"] == len(texts)
        assert total["unexplained"] == 0
        book = import_openpyxl().load_workbook(output_path, read_only=False, data_only=False)
        try:
            sheet = book["Data"]
            assert [cell.value for cell in sheet[1]] == ["ID", "Datum", "Prüfung"]
            for index, (text, message) in enumerate(zip(texts, messages), 2):
                assert sheet.cell(index, 1).value == f"{index - 1:04}"
                assert (sheet.cell(index, 2).value or "") == text
                assert (sheet.cell(index, 3).value or "") == message
                expected_color = "FFFFE3E3" if message else "FFE4F5E4"
                assert all(sheet.cell(index, col).fill.fgColor.rgb == expected_color for col in range(1, 4))
        finally:
            book.close()
        assert source_path.read_bytes() == original_csv
        assert json_path.read_bytes() == original_json
    finally:
        runtime.close()
