"""Output conflicts are found before a pipeline processes its first task."""
from __future__ import annotations

import ast
import copy
from pathlib import Path
from unittest.mock import patch

from app.core import scenario_analysis as analysis
from app.core.scenario_analysis import analyze_scenario, planned_excel_outputs, probe_excel_output_destination
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def scenario_for(name: str, overwrite: bool = False) -> dict:
    return {
        "id": "check_7101", "name": "Prüflauf", "options": {},
        "steps": [{
            "id": "excel", "name": "Ergebnisse", "type": "excel_export",
            "inputs": {"source": "source_table"}, "output": "out",
            "settings": {"output_file_name": name, "overwrite": overwrite},
        }],
    }


def test_existing_fixed_output_without_overwrite_blocks_preflight(tmp_path: Path):
    output = tmp_path / "X.xlsx"
    output.write_bytes(b"original data")
    issues = analyze_scenario(scenario_for("X.xlsx"), require_export=False,
                              results_dir=tmp_path)
    matches = [issue for issue in issues if issue.code == "output_exists_no_overwrite"]
    assert len(matches) == 1
    assert matches[0].severity == "error"
    assert matches[0].step_name == "Ergebnisse"
    assert str(output) in matches[0].message
    assert "Überschreiben aktivieren" in matches[0].message
    assert output.read_bytes() == b"original data"


def test_existing_fixed_output_with_overwrite_warns_but_is_runnable(tmp_path: Path):
    (tmp_path / "X.xlsx").write_bytes(b"original data")
    issues = analyze_scenario(scenario_for("X.xlsx", overwrite=True),
                              require_export=False, results_dir=tmp_path)
    matches = [issue for issue in issues if issue.code == "output_exists_overwrite"]
    assert len(matches) == 1
    assert matches[0].severity == "warning"
    assert "wird überschrieben" in matches[0].message
    assert not [issue for issue in issues if issue.code == "output_exists_no_overwrite"]


def test_absent_fixed_output_allows_preflight(tmp_path: Path):
    issues = analyze_scenario(scenario_for("new.xlsx"), require_export=False,
                              results_dir=tmp_path)
    assert not [issue for issue in issues if issue.code.startswith("output_exists")]


def test_existing_output_is_found_after_path_normalization(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "X.xlsx").write_bytes(b"old")
    issues = analyze_scenario(scenario_for("sub/../sub/X.xlsx"),
                              require_export=False, results_dir=tmp_path)
    assert any(issue.code == "output_exists_no_overwrite" for issue in issues)


def test_datetime_output_uses_frozen_preflight_timestamp(tmp_path: Path):
    stamp = "20261011_141500"
    scenario = scenario_for("X_{datetime}.xlsx")
    (tmp_path / "X_20261011_141459.xlsx").write_bytes(b"old timestamp")
    issues = analyze_scenario(scenario, require_export=False, results_dir=tmp_path,
                              output_stamp=stamp)
    assert not [issue for issue in issues if issue.code.startswith("output_exists")]
    planned = planned_excel_outputs(scenario, tmp_path, output_stamp=stamp)
    assert planned[0][1].name == f"X_{stamp}.xlsx"
    (tmp_path / f"X_{stamp}.xlsx").write_bytes(b"collision")
    issues = analyze_scenario(scenario, require_export=False, results_dir=tmp_path,
                              output_stamp=stamp)
    assert any(issue.code == "output_exists_no_overwrite" for issue in issues)
    # A reusable analysis that does not yet have a run stamp must not
    # mistakenly stat a literal file containing the template marker.
    issues = analyze_scenario(scenario, require_export=False, results_dir=tmp_path)
    assert not [issue for issue in issues if issue.code.startswith("output_exists")]


def test_multiple_exports_keep_duplicate_file_protection(tmp_path: Path):
    (tmp_path / "X.xlsx").write_bytes(b"old")
    scenario = scenario_for("X.xlsx", overwrite=True)
    scenario["steps"].append({
        "id": "excel2", "name": "Zweites Ergebnis", "type": "excel_export",
        "settings": {"output_file_name": "X.xlsx", "overwrite": True},
    })
    issues = analyze_scenario(scenario, require_export=False, results_dir=tmp_path)
    assert any(issue.code == "duplicate_output" and issue.severity == "error" for issue in issues)
    assert [issue.code for issue in issues].count("output_exists_overwrite") == 2


def test_directory_or_unknown_destination_blocks_even_with_overwrite(tmp_path: Path):
    (tmp_path / "dir.xlsx").mkdir()
    issues = analyze_scenario(scenario_for("dir.xlsx", overwrite=True),
                              require_export=False, results_dir=tmp_path)
    assert any(issue.code == "output_check_failed" and issue.severity == "error" for issue in issues)
    with patch.object(analysis, "probe_excel_output_destination", return_value=("unknown", "VPN-Zeitlimit")):
        issues = analyze_scenario(scenario_for("remote.xlsx", overwrite=True),
                                  require_export=False, results_dir=tmp_path)
    assert any(issue.code == "output_check_failed" and "VPN-Zeitlimit" in issue.message for issue in issues)


def test_network_output_uses_bounded_probe_not_direct_file_stat(tmp_path: Path):
    target = tmp_path / "remote.xlsx"
    with patch.object(analysis, "_is_network_path", return_value=True), \
         patch.object(analysis.shutil, "which", return_value="powershell.exe"), \
         patch.object(analysis, "_run_powershell_network_probe", return_value=("unavailable", "__RF_OUTPUT_MISSING__")) as run:
        assert probe_excel_output_destination(target) == ("missing", "")
        assert run.call_args.args[-1] == analysis.NETWORK_SOURCE_TIMEOUT_SECONDS
    with patch.object(analysis, "_is_network_path", return_value=True), \
         patch.object(analysis.shutil, "which", return_value="powershell.exe"), \
         patch.object(analysis, "_run_powershell_network_probe", return_value=("timeout", "keine Antwort innerhalb von 15 s")):
        state, detail = probe_excel_output_destination(target)
        assert state == "unknown"
        assert "15 s" in detail


def test_direct_runner_aborts_before_first_task_and_preserves_file(tmp_path: Path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    path = tmp_path / "X.xlsx"
    path.write_bytes(b"important file")
    scenario = scenario_for(str(path))
    # Source data is valid, but it must not be read when the output collides.
    csv_path = tmp_path / "source.csv"
    csv_path.write_text("Name\nAnna\n", encoding="utf-8")
    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update(file=str(csv_path), discovered_columns=["Name"], selected_columns=["Name"])
    excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel_settings.update(output_file_name=str(path), overwrite=False, include_run_info=False,
                          sheets=[{"input": "source", "sheet_name": "Daten", "selected_columns": ["Name"],
                                   "rename_columns": {}}])
    scenario["steps"][0]["settings"] = excel_settings
    scenario["steps"].insert(0, {
        "id": "input", "name": "Input", "type": "csv_load", "output": "source_table",
        "inputs": {}, "settings": csv_settings,
    })
    runner = ScenarioRunner(repo, paths, scenario, run_id="check_collision")
    try:
        result = runner.run()
        assert result["status"] == "error"
        assert len(result["steps"]) == 2
        assert all(item["status"] == "skipped" and item["started_at"] is None
                   for item in result["steps"])
        assert "Überschreiben aktivieren" in result["error"]["message"]
        assert path.read_bytes() == b"important file"
    finally:
        runner.close()


def test_runner_uses_exact_stamp_from_preflight(tmp_path: Path):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    stamp = "20261011_141501"
    runner = ScenarioRunner(repo, paths, scenario_for("X_{datetime}.xlsx", overwrite=True),
                            run_id="frozen", output_stamp=stamp)
    try:
        runner._plan_and_reserve_outputs()
        assert runner._run_output_stamp == stamp
        assert runner._planned_output_paths["excel"] == (repo.results_dir("check_7101") / f"X_{stamp}.xlsx")
    finally:
        runner.close()


def test_gui_integrates_frozen_stamp_and_reports_output_conflicts_in_section_five():
    project = Path(__file__).resolve().parents[1]
    dialog = (project / "app/ui/scenario_check_dialog.py").read_text(encoding="utf-8")
    terminal = (project / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
    main = (project / "app/ui/main_window.py").read_text(encoding="utf-8")
    worker = (project / "app/workers.py").read_text(encoding="utf-8")
    assert "output_exists_no_overwrite" in dialog
    assert "output_exists_overwrite" in dialog
    assert '"Ausgabedateien",\n            outputs,' in dialog
    assert "output_stamp=self._check_output_stamp" in terminal
    assert 'output_stamp=str(getattr(summary, "output_stamp", "") or "")' in main
    assert "output_stamp=self.output_stamp" in worker
    for src in (dialog, terminal, main, worker):
        ast.parse(src)


def _valid_excel_pipeline(tmp_path: Path, *, overwrite: bool = False):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repo = ScenarioRepository(paths)
    csv_file = tmp_path / "source.csv"
    csv_file.write_text("Name\nAnna\nBernd\n", encoding="utf-8")
    destination = tmp_path / "output.xlsx"
    csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv_settings.update(file=str(csv_file), discovered_columns=["Name"], selected_columns=["Name"])
    export_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    export_settings.update(output_file_name=str(destination), include_run_info=False,
                           overwrite=overwrite,
                           sheets=[{"input": "source", "sheet_name": "Daten",
                                    "selected_columns": ["Name"], "rename_columns": {}}])
    scenario = {"id": "full_7101", "name": "Ausgabe", "steps": [
        {"id": "input", "type": "csv_load", "name": "CSV", "output": "values", "inputs": {},
         "schema": ["Name"], "settings": csv_settings},
        {"id": "excel", "type": "excel_export", "name": "Export", "output": "final", "inputs": {"source": "values"},
         "schema": ["Name"], "settings": export_settings},
    ], "options": {}}
    return paths, repo, scenario, destination


def test_no_overwrite_publishes_new_workbook_correctly(tmp_path: Path):
    from openpyxl import load_workbook

    paths, repo, scenario, dest = _valid_excel_pipeline(tmp_path, overwrite=False)
    runner = ScenarioRunner(repo, paths, scenario, run_id="create_new_workbook")
    try:
        result = runner.run()
        assert result["status"] == "success", result.get("error")
        assert dest.exists()
        workbook = load_workbook(dest, read_only=True)
        try:
            assert list(workbook["Daten"].values) == [("Name",), ("Anna",), ("Bernd",)]
        finally:
            workbook.close()
    finally:
        runner.close()


def test_file_created_during_excel_write_cannot_be_overwritten(tmp_path: Path):
    from openpyxl import Workbook

    paths, repo, scenario, dest = _valid_excel_pipeline(tmp_path, overwrite=False)
    original_save = Workbook.save

    def inject_external_file(self, filename):
        original_save(self, filename)
        dest.write_bytes(b"other application created this file")

    with patch.object(Workbook, "save", new=inject_external_file):
        runner = ScenarioRunner(repo, paths, scenario, run_id="concurrent_excel_writer")
        try:
            result = runner.run()
            assert result["status"] == "error", result
            assert "Überschreiben aktivieren" in result["error"]["message"]
            assert dest.read_bytes() == b"other application created this file"
            assert result["steps"][0]["status"] == "success"
            assert result["steps"][1]["status"] == "error"
        finally:
            runner.close()
