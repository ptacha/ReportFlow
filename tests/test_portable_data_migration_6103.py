from __future__ import annotations

import copy
import shutil
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from app.checkpoint_sources import checkpoint_file_references
from app.core.resources import GLOBAL_OUTPUT_RESOURCE_REGISTRY
from app.core.scenario_analysis import analyze_scenario, planned_excel_outputs
from app.disk_table import RunTableStore
from app.excel_compat import import_openpyxl
from app.json_store import JsonStore
from app.paths import AppPaths
from app.portable_paths import map_scenario_paths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD

SID = "scenario_moved"


def make_paths(root: Path, data: Path | None = None) -> AppPaths:
    data = data if data is not None else root / "data"
    paths = AppPaths(root, data, data / "scenarios", data / "logs", data == root / "data")
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return paths


def configuration(source: str, output: str) -> dict:
    csv = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    csv.update(file=source, delimiter=";", discovered_columns=["Wert"], selected_columns=["Wert"])
    excel = copy.deepcopy(STEP_TEMPLATES["excel_export"])
    excel.update(output_file_name=output, overwrite=True, include_run_info=False,
                 sheets=[{"input": "source", "sheet_name": "Daten", "selected_columns": ["Wert"],
                          "selected_columns_order": ["Wert"], "rename_columns": {}}])
    return {"id": SID, "name": "Umzug", "locked": False, "options": {}, "created_at": "2026-09-01T10:00:00+02:00",
            "updated_at": "2026-09-03T14:00:00+02:00", "scenario_revision": 7,
            "revision_created_at": "2026-09-03T14:00:00+02:00", "reportflow_version": "6.1.0.2",
            "created_with_reportflow_version": "6.0.0.2", "last_saved_with_reportflow_version": "6.1.0.2",
            "steps": [
                {"id": "read", "name": "Lesen", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Wert"], "schema_version": 1, "settings": csv},
                {"id": "export", "name": "Export", "type": "excel_export", "inputs": {"source": "a"}, "output": "b", "schema": ["Wert"], "schema_version": 1, "settings": excel},
            ]}


def execute(repo: ScenarioRepository, scenario: dict, run_id: str) -> dict:
    runner = ScenarioRunner(repo, repo.paths, scenario, run_id=run_id)
    try:
        result = runner.run()
    finally:
        runner.close()
    assert result["status"] == "success", result.get("error")
    return result


def first_value(path: Path):
    wb = import_openpyxl().load_workbook(path, read_only=True, data_only=True)
    try:
        return wb["Daten"]["A2"].value
    finally:
        wb.close()


def legacy_data(root: Path, *, custom_output=False) -> tuple[dict, Path, Path]:
    paths = make_paths(root)
    source = paths.data_dir / "sources" / "Änderung тест.csv"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("Wert\nOLD\n", encoding="utf-8")
    output = (paths.data_dir / "reports" if custom_output else paths.scenarios_dir / SID / "results") / "Bericht.xlsx"
    repo = ScenarioRepository(paths)
    scenario = configuration(str(source), str(output))
    execute(repo, scenario, "run_old")
    run = repo.latest_run(SID)
    # Recreate an actual pre-migration archive: absolute references and no registry.
    primary = repo.scenario_dir(SID) / "scenario.json"
    JsonStore.write_atomic(primary, scenario)
    JsonStore.write_atomic(repo.runs_dir(SID) / "run_old.json", run)
    JsonStore.write_atomic(repo.versions_dir(SID) / "000007_20260903140000.json", scenario, backup=False)
    for file in paths.data_dir.glob(".reportflow-paths.json*"):
        file.unlink()
    return scenario, source, output


@pytest.mark.parametrize("remove_old", [False, True])
@pytest.mark.parametrize("custom_output", [False, True])
def test_moved_data_real_csv_to_excel_reads_writes_and_opens_current_copy(tmp_path, remove_old, custom_output):
    old = tmp_path / "ReportFlow_1"
    current = tmp_path / "ReportFlow_2"
    original, source, output = legacy_data(old, custom_output=custom_output)
    primary_rel = Path("scenarios") / SID / "scenario.json"
    before = (old / "data" / primary_rel).read_bytes()
    snapshot_rel = Path("scenarios") / SID / "versions" / "000007_20260903140000.json"
    snapshot_bytes = (old / "data" / snapshot_rel).read_bytes()
    shutil.copytree(old / "data", current / "data")
    if remove_old:
        shutil.rmtree(old)
    paths = make_paths(current)
    repo = ScenarioRepository(paths)
    new_source = paths.data_dir / source.relative_to(old / "data")
    new_output = paths.data_dir / output.relative_to(old / "data")
    new_source.write_text("Wert\nNEW\n", encoding="utf-8")
    loaded = repo.get_scenario(SID)
    assert loaded["steps"][0]["settings"]["file"].startswith("{DATA_DIR}/sources/")
    assert loaded["steps"][-1]["settings"]["output_file_name"].startswith("{DATA_DIR}/")
    issues = analyze_scenario(loaded, paths=paths, results_dir=repo.results_dir(SID))
    assert not [issue for issue in issues if issue.severity == "error"], issues
    assert planned_excel_outputs(loaded, repo.results_dir(SID), paths=paths)[0][1] == new_output
    old_history = repo.latest_run(SID)
    assert Path(old_history["result_files"][0]) == new_output
    run = execute(repo, loaded, "run_new")
    assert Path(run["result_files"][0]) == new_output
    assert repo.resolve_recorded_path(SID, run["result_files"][0]) == new_output
    assert first_value(new_output) == "NEW"
    if remove_old:
        assert not old.exists(), "Export must not recreate an old installation directory"
    else:
        assert first_value(output) == "OLD"
        assert source.read_text(encoding="utf-8") == "Wert\nOLD\n"
    assert (paths.data_dir / snapshot_rel).read_bytes() == snapshot_bytes
    assert loaded["scenario_revision"] == 7
    old_updated_at = loaded["updated_at"]
    repo.save_scenario(loaded)
    assert loaded["scenario_revision"] == 7
    assert loaded["updated_at"] == old_updated_at
    backups = list((paths.data_dir / "migration_backups").glob("portable_paths_v1/*/" + primary_rel.as_posix()))
    assert len(backups) == 1
    assert backups[0].read_bytes() == before
    assert (paths.data_dir / primary_rel).read_bytes() == Path(str(paths.data_dir / primary_rel) + ".bak").read_bytes()
    report = JsonStore.read(paths.data_dir / "path_migration_report.json")
    assert report["errors"] == []
    assert primary_rel.as_posix() in report["changed_files"]


def test_migration_is_idempotent_and_survives_a_second_move(tmp_path):
    old, current, final = [tmp_path / name for name in ("one", "two", "three")]
    original, source, output = legacy_data(old, custom_output=True)
    shutil.copytree(old / "data", current / "data")
    repo = ScenarioRepository(make_paths(current))
    primary = repo.scenario_dir(SID) / "scenario.json"
    baseline = primary.read_bytes()
    timestamp = primary.stat().st_mtime_ns
    backups = sorted(repo.paths.data_dir.glob("migration_backups/portable_paths_v1/*"))
    second = ScenarioRepository(make_paths(current))
    assert primary.read_bytes() == baseline
    assert primary.stat().st_mtime_ns == timestamp
    assert sorted(second.paths.data_dir.glob("migration_backups/portable_paths_v1/*")) == backups
    shutil.copytree(current / "data", final / "data")
    shutil.rmtree(old)
    shutil.rmtree(current)
    third = ScenarioRepository(make_paths(final))
    assert third.paths.resolve_user_path(str(source)) == final / "data" / "sources" / source.name
    assert third.resolve_recorded_path(SID, str(output)) == final / "data" / "reports" / output.name
    assert third.get_scenario(SID)["scenario_revision"] == 7


def test_corrupt_primary_backup_recovery_preserves_original_bytes(tmp_path):
    original, _, _ = legacy_data(tmp_path)
    paths = make_paths(tmp_path)
    primary = paths.scenarios_dir / SID / "scenario.json"
    backup_bytes = Path(str(primary) + ".bak").read_bytes()
    primary.write_bytes(b"BROKEN{")
    repo = ScenarioRepository(paths)
    loaded = repo.get_scenario(SID)
    assert loaded["scenario_revision"] == 7
    backup = next(paths.data_dir.glob("migration_backups/portable_paths_v1/*/scenarios/" + SID + "/scenario.json"))
    assert backup.read_bytes() == b"BROKEN{"
    assert Path(str(backup) + ".bak").read_bytes() == backup_bytes
    assert loaded["steps"][0]["settings"]["file"].startswith("{DATA_DIR}/")


def test_backup_only_scenario_migrates_and_appears_in_list(tmp_path):
    legacy_data(tmp_path)
    paths = make_paths(tmp_path)
    primary = paths.scenarios_dir / SID / "scenario.json"
    primary.unlink()
    repo = ScenarioRepository(paths)
    assert [item["id"] for item in repo.list_scenarios()] == [SID]
    assert primary.exists()


def test_restored_old_snapshot_resolves_paths_without_rewriting_history(tmp_path):
    old, current = tmp_path / "old", tmp_path / "current"
    original, _, _ = legacy_data(old)
    shutil.copytree(old / "data", current / "data")
    shutil.rmtree(old)
    repo = ScenarioRepository(make_paths(current))
    scenario = repo.get_scenario(SID)
    scenario["name"] = "Revision Eight"
    repo.save_scenario(scenario)
    assert scenario["scenario_revision"] == 8
    snapshot = repo.versions_dir(SID) / "000007_20260903140000.json"
    preserved = snapshot.read_bytes()
    shutil.copyfile(snapshot, repo.scenario_dir(SID) / "scenario.json")
    restored = repo.get_scenario(SID)
    assert restored["name"] == original["name"]
    assert restored["steps"][0]["settings"]["file"].startswith("{DATA_DIR}/")
    repo.save_scenario(restored)
    assert restored["scenario_revision"] == 9
    assert snapshot.read_bytes() == preserved
    execute(repo, restored, "run_restored")


@pytest.mark.parametrize("external", [
    r"D:\Abteilung\report.xlsx", r"\\server\share\data\reports\report.xlsx",
    r"D:\External\data\scenarios\another_id\results\report.xlsx",
    r"\\server\share\data\scenarios\scenario_moved\results\report.xlsx",
    "/external/data/reports/report.xlsx", "/external/scenarios/scenario_moved/results/report.xlsx",
])
def test_unrelated_data_folders_unc_and_external_paths_are_not_rebased(tmp_path, external):
    repo = ScenarioRepository(make_paths(tmp_path))
    assert repo._encode_run_paths(SID, {"result_files": [external]})["result_files"] == [external]
    assert repo.paths.portable_data_reference(external) == external


def test_windows_legacy_paths_case_separators_and_prefix_boundaries(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    legacy = r"D:\Tools\ReportFlow_1\data\scenarios\scenario_moved\results\report.xlsx"
    assert repo.resolve_recorded_path(SID, legacy) == repo.results_dir(SID) / "report.xlsx"
    assert repo.paths.resolve_user_path(r"d:/TOOLS/REPORTFLOW_1/DATA/sources/a.csv") == repo.paths.data_dir / "sources/a.csv"
    assert repo.paths.portable_data_reference(r"D:\Tools\ReportFlow_1\database\a.csv").endswith(r"database\a.csv")
    assert repo.paths.portable_data_reference(r"D:\Tools\ReportFlow_1\data2\a.csv").endswith(r"data2\a.csv")
    assert repo.paths.portable_data_reference(r"D:\Tools\ReportFlow_1\data\..\private.csv").endswith(r"data\..\private.csv")


@pytest.mark.parametrize("invalid", ["{DATA_DIR}/../private.csv", "{DATA_DIR}/a/../../private.csv", "{DATA_DIR}/C:/private.csv"])
def test_explicit_portable_reference_cannot_escape_data(tmp_path, invalid):
    paths = make_paths(tmp_path)
    with pytest.raises(ValueError):
        paths.resolve_user_path(invalid)


def test_fallback_data_and_app_dir_tokens_have_the_same_resolution(tmp_path):
    paths = make_paths(tmp_path / "app", tmp_path / "LOCALAPPDATA" / "ReportFlow" / "data")
    paths.app_dir.mkdir(exist_ok=True)
    repo = ScenarioRepository(paths)
    source = paths.data_dir / "input.csv"
    source.write_text("Wert\nNEW\n", encoding="utf-8")
    assert paths.resolve_user_path("{APP_DIR}/data/input.csv") == source
    assert paths.resolve_user_path("{DATA_DIR}/input.csv") == source
    scenario = configuration("{APP_DIR}/data/input.csv", "{DATA_DIR}/reports/report.xlsx")
    issues = analyze_scenario(scenario, paths=paths, results_dir=repo.results_dir(SID))
    assert not [issue for issue in issues if issue.severity == "error"]
    result = execute(repo, scenario, "run_fallback")
    assert first_value(Path(result["result_files"][0])) == "NEW"
    assert not (paths.app_dir / "data").exists()


def test_relative_export_name_remains_relative_and_does_not_pin_duplicate(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    scenario = repo.create_scenario("Relative")
    scenario["steps"] = configuration("input.csv", "sub/report.xlsx")["steps"]
    repo.save_scenario(scenario)
    duplicated = repo.duplicate_scenario(scenario["id"], "Kopie")
    assert duplicated["steps"][-1]["settings"]["output_file_name"] == "sub/report.xlsx"
    expected = repo.results_dir(duplicated["id"]) / "sub/report.xlsx"
    assert planned_excel_outputs(duplicated, repo.results_dir(duplicated["id"]), paths=repo.paths)[0][1] == expected


def test_only_file_settings_change_not_xpath_formulas_names_or_literals(tmp_path):
    paths = make_paths(tmp_path)
    literal = str(paths.data_dir / "secret.csv")
    scenario = {"name": literal, "description": literal, "steps": [
        {"type": "xml_read", "settings": {"source_directory": str(paths.data_dir), "discovered_xml_paths": ["Root.Id"]}},
        {"type": "replace_column_values", "settings": {"rules": [{"old_value": literal, "new_value": literal}]}},
    ]}
    mapped = map_scenario_paths(scenario, paths.portable_data_reference)
    assert mapped["name"] == literal and mapped["description"] == literal
    assert mapped["steps"][0]["settings"]["source_directory"] == "{DATA_DIR}"
    assert mapped["steps"][0]["settings"]["discovered_xml_paths"] == scenario["steps"][0]["settings"]["discovered_xml_paths"]
    assert mapped["steps"][1] == scenario["steps"][1]


def test_file_list_runtime_resolves_data_token(tmp_path):
    paths = make_paths(tmp_path)
    repo = ScenarioRepository(paths)
    source = paths.data_dir / "input"
    source.mkdir()
    (source / "one.csv").write_text("a\n1\n", encoding="utf-8")
    settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
    settings.update(source_directory="{DATA_DIR}/input", include_extensions=[".csv"])
    step = {"id": "files", "type": "file_list", "name": "Liste", "inputs": {}, "output": "files", "settings": settings}
    runner = ScenarioRunner(repo, paths, {"id": SID, "name": "Liste", "steps": [step]})
    try:
        preview = runner.preview("files")
        assert preview["status"] == "success", preview.get("error")
        assert preview["rows"] == 1
    finally:
        runner.close()


def test_checkpoints_resolve_file_and_archive_references_without_rewriting_values(tmp_path):
    paths = make_paths(tmp_path)
    repo = ScenarioRepository(paths)
    root = r"C:\ReportFlow_1\data"
    repo.resolve_recorded_path(SID, root + r"\scenarios\scenario_moved\cache\run_old\pipeline.sqlite")
    database = repo.cache_dir(SID) / "run_old" / "pipeline.sqlite"
    store = RunTableStore(database)
    file_value = root + r"\sources\one.csv"
    zip_value = root + r"\archives\one.zip"
    member = "data/scenarios/scenario_moved/sources/inside.csv"
    try:
        store.append_frame("files", pd.DataFrame({VOLLSTAENDIGER_PFAD: [file_value]}), create=True)
        store.append_frame("archives", pd.DataFrame({ARCHIVPFAD: [zip_value], PFAD_IM_ARCHIV: [member]}), create=True)
    finally:
        store.close()
    files = checkpoint_file_references("{DATA_DIR}/scenarios/" + SID + "/cache/run_old/pipeline.sqlite", "files", {".csv"}, resolve_path=paths.resolve_user_path)
    archives = checkpoint_file_references(database, "archives", {".csv"}, allow_zip=True, resolve_path=paths.resolve_user_path)
    assert files == [{"kind": "file", "path": str(paths.data_dir / "sources/one.csv")}]
    assert archives == [{"kind": "zip", "archive_path": str(paths.data_dir / "archives/one.zip"), "member_path": member}]
    store = RunTableStore(database)
    try:
        assert store.ref("files").head().iloc[0, 0] == file_value
        assert store.ref("archives").head().iloc[0, 0] == zip_value
    finally:
        store.close()


def test_shared_report_deletion_uses_same_current_path_for_old_and_new_records(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    scenario = repo.create_scenario("Shared")
    sid = scenario["id"]
    result = repo.results_dir(sid) / "report.xlsx"
    result.write_bytes(b"report")
    old = rf"D:\ReportFlow_1\data\scenarios\{sid}\results\report.xlsx"
    JsonStore.write_atomic(repo.runs_dir(sid) / "run_old.json", {"id": "run_old", "status": "success", "result_files": [old]})
    repo.save_run(sid, {"id": "run_new", "status": "success", "result_files": [str(result)]})
    deleted = repo.delete_run(sid, "run_old")
    assert deleted["retained_shared_files"] == [str(result)]
    assert result.is_file()
    repo.delete_run(sid, "run_new")
    assert not result.exists()


def test_migrated_output_conflict_is_detected_before_running(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    scenario = configuration("unused.csv", r"D:\old\data\scenarios\scenario_moved\results\report.xlsx")
    normalized = repo.path_migration.normalize(scenario, "scenario", SID)
    target = repo.results_dir(SID) / "report.xlsx"
    GLOBAL_OUTPUT_RESOURCE_REGISTRY.reserve("other", [target], owner_label="Other")
    try:
        issues = analyze_scenario(normalized, paths=repo.paths, results_dir=repo.results_dir(SID), check_local_paths=False)
        assert any(issue.code == "output_busy" for issue in issues)
    finally:
        GLOBAL_OUTPUT_RESOURCE_REGISTRY.release_owner("other")


def test_backup_failure_does_not_replace_original_scenario(tmp_path):
    legacy_data(tmp_path)
    paths = make_paths(tmp_path)
    primary = paths.scenarios_dir / SID / "scenario.json"
    before = primary.read_bytes()
    with patch("app.path_migration.DataPathMigration._backup", side_effect=PermissionError("backup denied")):
        repo = ScenarioRepository(paths)
    assert primary.read_bytes() == before
    assert repo.path_migration.report["errors"]


def test_unknown_legacy_custom_root_is_not_guessed_from_name(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    unknown = r"C:\ReportFlow_1\data\reports\only.xlsx"
    scenario = configuration(r"D:\outside.csv", unknown)
    mapped = repo.path_migration.normalize(scenario, "scenario", SID)
    assert mapped["steps"][-1]["settings"]["output_file_name"] == unknown


def test_explicit_old_root_service_command_handles_custom_legacy_directory(tmp_path, capsys):
    from tools.migrate_data_paths import main

    paths = make_paths(tmp_path / "current")
    scenario = configuration(r"D:\previous\custom_storage\input.csv", r"D:\previous\custom_storage\reports\report.xlsx")
    primary = paths.scenarios_dir / SID / "scenario.json"
    JsonStore.write_atomic(primary, scenario)
    assert main(["--data-dir", str(paths.data_dir), "--old-data-dir", r"D:\previous\custom_storage"]) == 0
    stored = JsonStore.read(primary)
    assert stored["steps"][0]["settings"]["file"] == "{DATA_DIR}/input.csv"
    assert stored["steps"][-1]["settings"]["output_file_name"] == "{DATA_DIR}/reports/report.xlsx"
    assert "scenario.json" in capsys.readouterr().out


def test_linked_metadata_outside_data_is_not_migrated(tmp_path):
    paths = make_paths(tmp_path / "current")
    external = tmp_path / "external"
    external.mkdir()
    scenario = configuration(str(paths.data_dir / "input.csv"), str(paths.data_dir / "output.xlsx"))
    JsonStore.write_atomic(external / "run_old.json", scenario)
    before = (external / "run_old.json").read_bytes()
    directory = paths.scenarios_dir / SID
    directory.mkdir()
    try:
        (directory / "runs").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("Symbolic links are unavailable")
    repo = ScenarioRepository(paths)
    assert (external / "run_old.json").read_bytes() == before
    assert repo.path_migration.report["errors"]


def test_relative_data_source_uses_selected_fallback_directory(tmp_path):
    paths = make_paths(tmp_path / "app", tmp_path / "fallback" / "data")
    assert paths.resolve_user_path("data/input.csv") == paths.data_dir / "input.csv"
    assert paths.resolve_user_path(r"data\input.csv") == paths.data_dir / "input.csv"
    # The same relative output text still means results/data/input.xlsx.
    results = paths.scenarios_dir / SID / "results"
    assert paths.resolve_user_path("data/input.xlsx", base_dir=results) == results / "data/input.xlsx"


def test_gui_readers_and_preflight_use_the_same_app_paths():
    import ast

    root = Path(__file__).resolve().parents[1]
    dialogs = (root / "app/ui/dialogs.py").read_text(encoding="utf-8")
    main_window = (root / "app/ui/main_window.py").read_text(encoding="utf-8")
    terminal = (root / "app/ui/terminal_tab.py").read_text(encoding="utf-8")
    worker = (root / "app/ui/scenario_check_dialog.py").read_text(encoding="utf-8")
    tree = ast.parse(main_window)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "StepDialog":
            assert any(keyword.arg == "paths" for keyword in node.keywords)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "start_check":
            assert any(keyword.arg == "paths" for keyword in node.keywords)
    assert "resolve_path=PathPicker.resolve_path" in dialogs
    assert "PathPicker.app_paths = paths" in dialogs
    assert "ScenarioCheckWorker(" in terminal and "output_stamp=self._check_output_stamp" in terminal
    assert "paths=self.paths" in worker


def test_pipeline_migration_does_not_open_network_connections(tmp_path, monkeypatch):
    import socket

    original, _, _ = legacy_data(tmp_path / "old")
    shutil.copytree(tmp_path / "old/data", tmp_path / "new/data")
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected network connection during local migration/execution")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    repo = ScenarioRepository(make_paths(tmp_path / "new"))
    execute(repo, repo.get_scenario(SID), "local_network_guard")


def test_mapped_output_cannot_overwrite_mapped_source(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    source = repo.results_dir(SID) / "source.xlsx"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"protected")
    runner = ScenarioRunner(repo, repo.paths, {"id": SID, "name": "Source protection", "steps": []})
    try:
        runner._register_source_file(source)
        old = r"D:\previous\data\scenarios\scenario_moved\results\source.xlsx"
        repo.paths.path_resolver.learn_recorded_path(SID, old)
        with pytest.raises(PermissionError):
            runner._output_path(old)
        assert source.read_bytes() == b"protected"
    finally:
        runner.close()


def test_all_run_path_fields_use_one_portable_encoding(tmp_path):
    repo = ScenarioRepository(make_paths(tmp_path))
    old = r"C:\old\data\scenarios\scenario_moved"
    run = {"id": "run_fields", "status": "success", "result_file": old + r"\results\one.xlsx",
           "result_files": [old + r"\results\one.xlsx"], "execution_log": old + r"\logs\run_fields.log",
           "error_log": old + r"\logs\run_fields_error.log", "pipeline_database": old + r"\cache\run_fields\pipeline.sqlite",
           "steps": [{"result_file": old + r"\results\one.xlsx"}]}
    repo.save_run(SID, run)
    raw = JsonStore.read(repo.runs_dir(SID) / "run_fields.json")
    for field in ("result_file", "execution_log", "error_log", "pipeline_database"):
        assert raw[field].startswith("{DATA_DIR}/")
        assert str(repo.paths.data_dir) in repo.latest_run(SID)[field]
    assert raw["steps"][0]["result_file"] == raw["result_files"][0]


def test_posix_case_sensitive_data_like_directory_stays_external(tmp_path):
    import os
    if os.name == "nt":
        pytest.skip("POSIX case-sensitivity check")
    paths = make_paths(tmp_path)
    assert paths.portable_data_reference("Data/input.csv") == "Data/input.csv"
    assert paths.resolve_user_path("Data/input.csv") == paths.app_dir / "Data/input.csv"
