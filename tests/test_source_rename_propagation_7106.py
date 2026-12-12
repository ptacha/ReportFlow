"""Task-name migration must never leave obsolete Quelle.Spalte dependencies."""
from __future__ import annotations

import copy

from app.core.step_rename_columns import update_after_step_rename
from app.schema import recalculate_scenario_schemas, output_schemas_for_step
from app.task_catalog import STEP_TEMPLATES


def source(id, name, output, columns):
    return {
        "id": id, "name": name, "type": "csv_load", "output": output,
        "inputs": {}, "settings": {"discovered_columns": list(columns)},
    }


def consolidate(output="cons", inputs=None, prefixes=None, name="Konsolidierung"):
    ins = inputs or {"source_1": "billing", "source_2": "pdf"}
    settings = copy.deepcopy(STEP_TEMPLATES["multi_source_consolidate"])
    settings.update({
        "prefix_source_columns": True,
        "merge_key_columns": True,
        "source_column_prefixes": prefixes or {"source_1": "Billing", "source_2": "PDFs"},
        "keys": [{"source_1": "Dateiname", "source_2": "Datei"}],
    })
    return {"id": output, "name": name, "type": "multi_source_consolidate", "output": output, "inputs": ins, "settings": settings}


def excel(ref="cons", selected=None, renamed=None, name="Output"):
    settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    cols = selected or ["Dateiname", "Billing.Status", "PDFs.Status"]
    settings["sheets"] = [{
        "input": "source_1", "sheet_name": "Pruefung", "selected_columns": cols[:],
        "selected_columns_order": cols[:], "rename_columns": renamed or {"Billing.Status": "Freigabestatus"},
    }]
    return {"id": name, "name": name, "type": "excel_export", "output": f"{name}_output",
            "inputs": {"source_1": ref}, "settings": settings}


def scenario_steps():
    return [
        source("billing_id", "Billing", "billing", ["Dateiname", "Status", "Betrag"]),
        source("pdf_id", "PDFs", "pdf", ["Datei", "Status", "Seiten"]),
        consolidate(),
        {"id": "filter", "name": "Filter", "type": "filter_rows", "output": "filtered",
         "inputs": {"source": "cons"}, "settings": {"conditions": [{"column": "Billing.Status", "operator": "eq", "value": "Neu"}]}},
        excel("filtered", ["Dateiname", "Billing.Status", "PDFs.Status"], name="Report"),
    ]


def test_rename_source_updates_consolidation_filter_and_excel_without_touching_user_alias():
    steps = scenario_steps()
    previous = copy.deepcopy(steps)
    steps[0]["name"] = "Abrechnung"
    assert update_after_step_rename(previous, steps, 0)
    assert steps[2]["settings"]["source_column_prefixes"] == {"source_1": "Abrechnung", "source_2": "PDFs"}
    assert steps[3]["settings"]["conditions"][0] == {"column": "Abrechnung.Status", "operator": "eq", "value": "Neu"}
    sheet = steps[4]["settings"]["sheets"][0]
    assert sheet["selected_columns"] == ["Dateiname", "Abrechnung.Status", "PDFs.Status"]
    assert sheet["selected_columns_order"] == sheet["selected_columns"]
    assert sheet["rename_columns"] == {"Abrechnung.Status": "Freigabestatus"}
    scenario = {"steps": steps}
    recalculate_scenario_schemas(scenario)
    assert steps[2]["schema"] == ["Dateiname", "Abrechnung.Status", "Abrechnung.Betrag", "PDFs.Status", "PDFs.Seiten"]
    assert steps[3]["schema"] == steps[2]["schema"]
    assert "Freigabestatus" in steps[4]["schema"]
    assert "Billing.Status" not in steps[4]["schema"]
    assert not update_after_step_rename(steps, steps, 0)


def test_no_unrelated_same_named_columns_or_literal_values_are_changed():
    steps = scenario_steps()
    steps.append(source("other_id", "Unabhaengig", "other", ["Billing.Status", "Dateiname"]))
    steps.append({"id": "other_filter", "name": "Other", "type": "filter_rows", "output": "out_other",
                  "inputs": {"source": "other"}, "settings": {"conditions": [{"column": "Billing.Status", "value": "Billing.Status"}]}})
    before = copy.deepcopy(steps)
    steps[0]["name"] = "Abrechnung"
    assert update_after_step_rename(before, steps, 0)
    assert steps[-1]["settings"]["conditions"] == [{"column": "Billing.Status", "value": "Billing.Status"}]


def test_nested_consolidation_and_exact_columns_migrate():
    steps = scenario_steps()[:3]
    steps.append(source("xml", "Register", "other", ["Referenz", "Notiz"]))
    second = consolidate(
        output="second", name="Second", inputs={"source_1": "cons", "source_2": "other"},
        prefixes={"source_1": "Konsolidierung", "source_2": "Register"},
    )
    second["settings"]["keys"] = [{"source_1": "Dateiname", "source_2": "Referenz"}]
    steps.append(second)
    steps.append(excel("second", ["Dateiname", "Konsolidierung.Billing.Status", "Register.Notiz"],
                       {"Konsolidierung.Billing.Status": "MeinStatus"}, name="Final"))
    old = copy.deepcopy(steps)
    steps[0]["name"] = "Buchhaltung"
    assert update_after_step_rename(old, steps, 0)
    assert "Konsolidierung.Buchhaltung.Status" in steps[-1]["settings"]["sheets"][0]["selected_columns"]
    assert steps[-1]["settings"]["sheets"][0]["rename_columns"] == {"Konsolidierung.Buchhaltung.Status": "MeinStatus"}
    old = copy.deepcopy(steps)
    steps[2]["name"] = "Gesamtdaten"
    assert update_after_step_rename(old, steps, 2)
    assert steps[4]["settings"]["source_column_prefixes"]["source_1"] == "Gesamtdaten"
    assert "Gesamtdaten.Buchhaltung.Status" in steps[-1]["settings"]["sheets"][0]["selected_columns"]


def test_renaming_excel_task_does_not_change_actual_sheet_prefix():
    x = excel("billing", ["Dateiname", "Status"], renamed={}, name="ExportAlt")
    steps = [source("s1", "Billing", "billing", ["Dateiname", "Status"]), x,
             source("s2", "Other", "pdf", ["Datei", "Status"]),
             consolidate(inputs={"source_1": "ExportAlt_output__sheet_1", "source_2": "pdf"},
                         prefixes={"source_1": "Pruefung", "source_2": "Other"})]
    old = copy.deepcopy(steps)
    steps[1]["name"] = "ExportNeu"
    assert not update_after_step_rename(old, steps, 1)
    assert steps[-1]["settings"]["source_column_prefixes"]["source_1"] == "Pruefung"


def test_source_prefix_name_collision_renumbers_columns_without_confusion():
    steps = scenario_steps()[:3]
    steps[1]["name"] = "Abrechnung"
    steps[2]["settings"]["source_column_prefixes"]["source_2"] = "Abrechnung"
    steps.append(excel("cons", ["Billing.Status", "Abrechnung.Status"], renamed={}, name="Out"))
    old = copy.deepcopy(steps)
    steps[0]["name"] = "Abrechnung"
    assert update_after_step_rename(old, steps, 0)
    cols = steps[-1]["settings"]["sheets"][0]["selected_columns"]
    assert cols == ["Abrechnung.Status", "Abrechnung_2.Status"]


def test_options_in_other_transformations_are_updated_without_touching_targets():
    steps = scenario_steps()[:3]
    steps.append({"id": "sort", "name": "Sort", "type": "sort_rows", "output": "sorted",
                  "inputs": {"source": "cons"}, "settings": {"columns": [{"column": "Billing.Status", "direction": "asc"}]}})
    steps.append({"id": "dedup", "name": "Dedup", "type": "deduplicate", "output": "deduped",
                  "inputs": {"source": "sorted"}, "settings": {"deduplication": {"columns_mode": "selected", "columns": ["Billing.Status"]}}})
    steps.append({"id": "calc", "name": "Calc", "type": "calculated_or_conditional_column", "output": "calced",
                  "inputs": {"source": "deduped"}, "settings": {"calculations": [{"name": "Billing.Status", "rows": [{"kind": "column", "column": "Billing.Betrag"}]}]}})
    old = copy.deepcopy(steps)
    steps[0]["name"] = "Abrechnung"
    assert update_after_step_rename(old, steps, 0)
    assert steps[3]["settings"]["columns"][0]["column"] == "Abrechnung.Status"
    assert steps[4]["settings"]["deduplication"]["columns"] == ["Abrechnung.Status"]
    assert steps[5]["settings"]["calculations"][0]["rows"][0]["column"] == "Abrechnung.Betrag"
    assert steps[5]["settings"]["calculations"][0]["name"] == "Billing.Status"


def test_real_csv_consolidation_excel_after_source_rename(tmp_path):
    """Read real CSVs; validate new SQLite and physical XLSX column names."""
    from openpyxl import load_workbook
    from app.paths import AppPaths
    from app.runner import ScenarioRunner
    from app.storage import ScenarioRepository

    first_file = tmp_path / "billing.csv"
    second_file = tmp_path / "pdfs.csv"
    first_file.write_text("Dateiname;Status;Betrag\nA.pdf;Neu;12\nB.pdf;Geprueft;20\n", encoding="utf-8")
    second_file.write_text("Datei;Status;Seiten\nA.pdf;OK;3\nC.pdf;Fertig;8\n", encoding="utf-8")
    first = source("billing", "Billing", "billing", ["Dateiname", "Status", "Betrag"])
    first["settings"].update({"file": str(first_file), "delimiter": ";", "selected_columns": ["Dateiname", "Status", "Betrag"]})
    second = source("pdf", "PDFs", "pdf", ["Datei", "Status", "Seiten"])
    second["settings"].update({"file": str(second_file), "delimiter": ";", "selected_columns": ["Datei", "Status", "Seiten"]})
    merged = consolidate()
    filename = tmp_path / "test.xlsx"
    exported = excel("cons", selected=["Dateiname", "Billing.Status", "PDFs.Status"],
                     renamed={"Billing.Status": "BenutzerStatus"}, name="Final")
    exported["settings"].update({"output_file_name": str(filename), "overwrite": True, "include_run_info": False})
    steps = [first, second, merged, exported]
    old = copy.deepcopy(steps)
    steps[0]["name"] = "Abrechnung"
    assert update_after_step_rename(old, steps, 0)
    scenario = {"id": "rename_e2e", "name": "Rename", "options": {}, "steps": steps}
    recalculate_scenario_schemas(scenario)
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="rename_run")
    try:
        result = runner.run()
        assert result["status"] in {"success", "warning"}, result.get("error")
        frame = runner.values["cons"].head(10)
        assert list(frame.columns)[:5] == ["Dateiname", "Abrechnung.Status", "Abrechnung.Betrag", "PDFs.Status", "PDFs.Seiten"]
        assert frame["Dateiname"].tolist() == ["A.pdf", "B.pdf", "C.pdf"]
        assert frame.iloc[0]["Abrechnung.Status"] == "Neu"
        assert result["datensatzbilanz"]["status"] == "OK"
        workbook = load_workbook(filename, read_only=True, data_only=True)
        try:
            sheet = workbook["Pruefung"]
            assert [cell.value for cell in sheet[1]] == ["Dateiname", "BenutzerStatus", "PDFs.Status"]
            assert sum(1 for _ in sheet.values) == 4
        finally:
            workbook.close()
    finally:
        runner.close()
