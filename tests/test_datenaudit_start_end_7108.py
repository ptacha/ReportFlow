"""Exact literal prefix/suffix Datenaudit checks in ReportFlow 7.2.0.2."""
from __future__ import annotations

import copy
import csv
from pathlib import Path

import pandas as pd
import pytest

from app.core.data_audit import (
    AUDIT_CONDITIONS, AUDIT_PARAMETER_RULES, AUDIT_RESULT_COLUMN_DEFAULT, audit_frame,
    audit_problem, validate_audit_settings,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.mark.parametrize("actual,rule,parameter,is_error", [
    ("ABC_Text", "starts_with", "ABC_", False),
    ("ABC_", "starts_with", "ABC_", False),
    ("Text_ABC", "starts_with", "ABC_", True),
    ("XABC_Text", "starts_with", "ABC_", True),
    ("abc_Text", "starts_with", "ABC_", True),
    (" ABC_Text", "starts_with", "ABC_", True),
    ("", "starts_with", "ABC_", True),
    ("Text_ABC", "ends_with", "_ABC", False),
    ("_ABC", "ends_with", "_ABC", False),
    ("ABC_Text", "ends_with", "_ABC", True),
    ("Text_ABCX", "ends_with", "_ABC", True),
    ("Text_abc", "ends_with", "_ABC", True),
    ("Text_ABC ", "ends_with", "_ABC", True),
    ("", "ends_with", "_ABC", True),
    ("file.name+v2", "starts_with", "file.", False),
    ("file.name+v2", "ends_with", "+v2", False),
    ("AB[C]_Text", "starts_with", "AB[C]_", False),
    ("ABXC_Text", "starts_with", "AB[C]_", True),
    ("A?.txt", "starts_with", "A?", False),
    ("AB.txt", "starts_with", "A?", True),
])
def test_prefix_suffix_are_literal_case_sensitive_and_anchored(actual, rule, parameter, is_error):
    message = audit_problem("Dateiname", rule, parameter, actual)
    assert bool(message) == is_error
    assert not message.endswith(".")
    if is_error:
        assert message.startswith("Dateiname: ")
        assert parameter in message


def test_all_original_rules_retained_new_rules_require_values():
    assert len(AUDIT_CONDITIONS) == 25
    codes = [value for _, value in AUDIT_CONDITIONS]
    assert len(set(codes)) == 25
    assert codes[-2:] == ["starts_with", "ends_with"]
    assert {"starts_with", "ends_with"} <= AUDIT_PARAMETER_RULES
    for code in ("starts_with", "ends_with"):
        assert validate_audit_settings({"result_column": "Auditprobleme", "rules": [
            {"column": "Dateiname", "condition": code, "value": ""}
        ]})
        assert not validate_audit_settings({"result_column": "Auditprobleme", "rules": [
            {"column": "Dateiname", "condition": code, "value": "ABC_"}
        ]})


def test_two_conditions_on_same_column_and_original_rows_preserved():
    values = ["ABC_Text_ABC", "ABC_Text", "Text_ABC", "abc_Text_ABC", "ABC_Text_abc", None]
    source = pd.DataFrame({"Dateiname": values, "Seiten": list(range(len(values)))})
    rules = [
        {"column": "Dateiname", "condition": "starts_with", "value": "ABC_"},
        {"column": "Dateiname", "condition": "ends_with", "value": "_ABC"},
    ]
    output = audit_frame(source, rules, "Auditprobleme")
    assert output["Dateiname"].tolist() == source["Dateiname"].tolist()
    assert output["Seiten"].tolist() == source["Seiten"].tolist()
    assert list(output.columns) == ["Dateiname", "Seiten", "Auditprobleme"]
    messages = output["Auditprobleme"].tolist()
    assert messages == [
        "",
        'Dateiname: Endet nicht mit "_ABC"',
        'Dateiname: Beginnt nicht mit "ABC_"',
        'Dateiname: Beginnt nicht mit "ABC_"',
        'Dateiname: Endet nicht mit "_ABC"',
        'Dateiname: Beginnt nicht mit "ABC_"; Dateiname: Endet nicht mit "_ABC"',
    ]


def test_csv_datenaudit_excel_with_both_conditions_and_whole_row_highlight(tmp_path: Path):
    from openpyxl import load_workbook

    source_path = tmp_path / "data.csv"
    with source_path.open("w", encoding="utf-8", newline="") as h:
        writer = csv.writer(h, delimiter=";")
        writer.writerow(["Dateiname", "ID"])
        writer.writerows([
            ["ABC_Text_ABC", "A"],
            ["ABC_Text", "B"],
            ["Text_ABC", "C"],
            ["ABC_B_ABC", "D"],
        ])
    destination = tmp_path / "audit.xlsx"
    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update(file=str(source_path), delimiter=";",
                        discovered_columns=["Dateiname", "ID"],
                        selected_columns=["Dateiname", "ID"])
    audit_settings = copy.deepcopy(STEP_TEMPLATES["data_audit"])
    audit_settings.update(rules=[
        {"column": "Dateiname", "condition": "starts_with", "value": "ABC_"},
        {"column": "Dateiname", "condition": "ends_with", "value": "_ABC"},
    ], highlight_success=True, highlight_errors=True)
    export_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    export_settings.update(output_file_name=str(destination), include_run_info=False,
                           overwrite=False, sheets=[{
                               "input": "source", "sheet_name": "Audit",
                               "selected_columns": ["Dateiname", "ID", AUDIT_RESULT_COLUMN_DEFAULT],
                               "rename_columns": {},
                           }])
    scenario = {"id": "prefix_suffix_pipeline", "name": "Prüflauf", "options": {}, "steps": [
        {"id": "csv", "name": "CSV", "type": "csv_load", "output": "source",
         "inputs": {}, "settings": csv_settings},
        {"id": "audit", "name": "Datenaudit", "type": "data_audit", "output": "audited",
         "inputs": {"source": "source"}, "settings": audit_settings},
        {"id": "excel", "name": "Excel", "type": "excel_export", "output": "excel_rows",
         "inputs": {"source": "audited"}, "settings": export_settings},
    ]}
    data = tmp_path / "run_data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="audit_prefix_suffix")
    try:
        result = runner.run()
        assert result["status"] == "success", result.get("error")
        wb = load_workbook(destination)
        try:
            ws = wb["Audit"]
            assert ws.max_row == 5
            assert [ws.cell(n, 3).value for n in range(2, 6)] == [
                None,
                'Dateiname: Endet nicht mit "_ABC"',
                'Dateiname: Beginnt nicht mit "ABC_"',
                None,
            ]
            for row_num, expected_color in [(2, "FFE4F5E4"), (3, "FFFFE3E3"), (4, "FFFFE3E3"), (5, "FFE4F5E4")]:
                assert {ws.cell(row_num, col).fill.fgColor.rgb for col in range(1, 4)} == {expected_color}
        finally:
            wb.close()
        assert result.get("record_balance", {}).get("status", "OK") in ("OK", "")
    finally:
        runner.close()


def test_editor_includes_exact_text_boundaries_and_enables_manual_value():
    source = (Path(__file__).resolve().parents[1] / "app/ui/dialogs.py").read_text(encoding="utf-8")
    assert '1: [("", ""), *AUDIT_CONDITIONS]' in source
    assert 'active = condition in AUDIT_PARAMETER_RULES' in source
    assert '"Text" if condition in {"starts_with", "ends_with"}' in source
