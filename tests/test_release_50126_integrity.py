from __future__ import annotations

import copy
import tempfile
from pathlib import Path

import pandas as pd

from app.disk_table import RunTableStore
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


def _environment(root: Path):
    paths = AppPaths(root, root / "data", root / "data" / "scenarios", root / "data" / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return paths, ScenarioRepository(paths)


def test_excel_passthrough_uses_physical_columns_for_case_distinct_names():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "x", "name": "x", "steps": [], "options": {}})
        runner.run_id = "case_passthrough"
        runner._init_table_store()
        try:
            ref = runner._store().from_frame(pd.DataFrame([["low", "UP", 1]], columns=["abc", "ABC", "Wert"]), "source")
            view = runner._excel_passthrough_view(
                ref,
                {"selected_columns": ["ABC"], "rename_columns": {"ABC": "UPPER"}},
            )
            assert list(view.columns) == ["UPPER"]
            assert view.head(1).iloc[0, 0] == "UP"
        finally:
            runner.close()


def test_excel_export_keeps_formula_like_text_as_text():
    from app.excel_compat import import_openpyxl

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        source = root / "input.csv"
        output = root / "output.xlsx"
        source.write_text('Text\n"=1+1"\n"+2+2"\n"@name"\n', encoding="utf-8")
        csv_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
        csv_settings.update({"file": str(source), "delimiter": ";", "discovered_columns": ["Text"], "selected_columns": ["Text"]})
        excel_settings = copy.deepcopy(STEP_TEMPLATES["excel_export"])
        excel_settings.update({
            "output_file_name": str(output), "overwrite": True, "include_run_info": False,
            "sheets": [{"input": "source", "sheet_name": "Ergebnis", "selected_columns": ["Text"], "selected_columns_order": ["Text"], "rename_columns": {}}],
        })
        scenario = {"id": "formula_text", "name": "formula text", "options": {}, "steps": [
            {"id": "1", "name": "CSV", "type": "csv_load", "inputs": {}, "output": "a", "schema": ["Text"], "settings": csv_settings},
            {"id": "2", "name": "Excel", "type": "excel_export", "inputs": {"source": "a"}, "output": "b", "schema": ["Text"], "settings": excel_settings},
        ]}
        runner = ScenarioRunner(repo, paths, scenario, run_id="formula_text_run")
        try:
            result = runner.run()
        finally:
            runner.close()
        assert result["status"] == "success"
        workbook = import_openpyxl().load_workbook(output, read_only=False, data_only=False)
        try:
            ws = workbook["Ergebnis"]
            assert ws["A2"].value == "=1+1"
            assert ws["A2"].data_type == "s"
            assert ws["A3"].data_type == "s"
            assert ws["A4"].data_type == "s"
        finally:
            workbook.close()


def test_json_store_recovers_primary_from_backup():
    from app.json_store import JsonStore

    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "scenario.json"
        JsonStore.write_atomic(path, {"value": 1})
        JsonStore.write_atomic(path, {"value": 2})
        assert path.with_suffix(".json.bak").is_file()
        path.write_text("{broken", encoding="utf-8")
        recovered = JsonStore.read(path)
        assert recovered == {"value": 2}
        assert JsonStore.read(path) == {"value": 2}


def test_source_archive_allowlist_excludes_working_directory_artifacts():
    from tools.source_archive import ROOT, archive_members

    relative = {path.relative_to(ROOT).as_posix() for path in archive_members()}
    assert ("README.md" in relative) == (ROOT / "README.md").is_file()
    assert "LICENSE" in relative
    assert "tools/collect_third_party_licenses.py" in relative
    assert "requirements-build-pins.txt" in relative
    assert "requirements-release.txt" in relative
    assert not any("__pycache__" in name for name in relative)
    assert not any(".pytest_cache" in name for name in relative)
    assert not any(name.startswith("RELEASE_") for name in relative)
    assert "requirements-lock.txt" not in relative
    assert "requirements-direct-pins.txt" not in relative
    assert "generate_dependency_lock.bat" not in relative
    assert "tools/dependency_lock.py" not in relative
    assert "NOTICE" in relative
    assert (".gitignore" in relative) == (ROOT / ".gitignore").is_file()
    assert "vendor/pdf_tools/licenses/Apache-2.0.txt" in relative
    assert not any(name.startswith("vendor/") and name.endswith(".zip") for name in relative)


def test_parallel_workers_execute_independent_io_in_multiple_threads_and_keep_order():
    import threading
    import time

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "parallel", "name": "parallel", "steps": [], "options": {"parallel_workers": 3}})
        try:
            thread_names: set[str] = set()
            lock = threading.Lock()

            def work(value: int) -> int:
                time.sleep(0.01)
                with lock:
                    thread_names.add(threading.current_thread().name)
                return value * 2

            assert list(runner._parallel_map(work, range(18))) == [value * 2 for value in range(18)]
            assert len(thread_names) >= 2
        finally:
            runner.close()


def test_file_list_worker_selection_has_real_parallel_effect_for_io_bound_metadata(monkeypatch):
    import time

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        folder = root / "files"
        folder.mkdir()
        for index in range(24):
            (folder / f"f_{index:02d}.txt").write_text("x", encoding="utf-8")
        paths, repo = _environment(root)
        original_stat = Path.stat

        def slow_metadata(path, *args, **kwargs):
            # Delay actual file metadata, independently of optional owner reads.
            # Database/log operations and the source directory stay unaffected.
            if path.parent == folder and path.name.startswith("f_") and path.suffix == ".txt":
                time.sleep(0.035)
            return original_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", slow_metadata)

        def measure(workers: int) -> tuple[float, list[str]]:
            scenario = {"id": f"p{workers}", "name": "parallel files", "steps": [], "options": {"parallel_workers": workers}}
            runner = ScenarioRunner(repo, paths, scenario, run_id=f"p{workers}_run")
            step = {"output": "files", "settings": {"source_directory": str(folder), "recursive": False, "include_hidden_files": True}}
            started = time.perf_counter()
            try:
                ref = runner._file_list(step)
                names = ref["_Service.Dateiname"].tolist()
            finally:
                runner.close()
            return time.perf_counter() - started, names

        moderate, moderate_names = measure(3)
        fast, fast_names = measure(9)
        assert fast_names == moderate_names
        assert fast < moderate * 0.80


def test_join_temporary_stage_tables_are_removed_after_materialized_result():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "join_cleanup", "name": "join cleanup", "steps": [], "options": {}}, run_id="join_cleanup_run")
        runner._init_table_store()
        try:
            left = runner._store().from_frame(pd.DataFrame({"K": ["1", "2"], "L": ["a", "b"]}), "left")
            right = runner._store().from_frame(pd.DataFrame({"K": ["1", "2"], "R": ["x", "y"]}), "right")
            runner.values.update({"left": left, "right": right})
            outcome = runner._data_join({
                "inputs": {"left": "left", "right": "right"}, "output": "joined",
                "settings": {"keys": [{"left_column": "K", "right_column": "K"}], "join_type": "left", "multiple_matches": "expand", "left_columns_mode": "all", "right_columns_mode": "all", "name_conflict_action": "suffix", "right_suffix": "_r"},
            })
            assert outcome.value.row_count == 2
            with runner._store().connect() as connection:
                names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert not any("join_left_stage" in name or "join_right_stage" in name or "join_right_unique" in name for name in names)
        finally:
            runner.close()


def test_consolidation_temporary_stage_table_is_removed_after_materialized_result():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "consolidate_cleanup", "name": "consolidate cleanup", "steps": [], "options": {}}, run_id="consolidate_cleanup_run")
        runner._init_table_store()
        try:
            left = runner._store().from_frame(pd.DataFrame({"ID": [1, 2], "Name": ["A", "B"]}), "left")
            right = runner._store().from_frame(pd.DataFrame({"ID": [1, 3], "Code": ["X", "Z"]}), "right")
            runner.values.update({"left_ref": left, "right_ref": right})
            outcome = runner._multi_source_consolidate({
                "inputs": {"source_1": "left_ref", "source_2": "right_ref"},
                "output": "combined",
                "settings": {
                    "keys": [{"source_1": "ID", "source_2": "ID"}],
                    "key_transformation": "trim",
                    "value_conflict": "first",
                    "separator_mode": "linebreak",
                    "custom_separator": "; ",
                    "key_scope": "all",
                    "duplicate_key_action": "error",
                    "add_source_proof_column": False,
                },
            })
            assert outcome.value.row_count == 3
            with runner._store().connect() as connection:
                names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert not any("consolidate_stage" in name for name in names)
        finally:
            runner.close()


def test_cache_compaction_reclaims_dropped_stage_space_without_losing_results():
    with tempfile.TemporaryDirectory() as temp:
        database = Path(temp) / "pipeline.sqlite"
        store = RunTableStore(database, chunk_size=1000)
        try:
            permanent = store.from_frame(pd.DataFrame({"ID": [1, 2], "Text": ["keep-a", "keep-b"]}), "result")
            with store.connect() as connection:
                connection.execute('CREATE TABLE "large_stage" (payload BLOB)')
                connection.executemany(
                    'INSERT INTO "large_stage" (payload) VALUES (zeroblob(65536))',
                    [() for _ in range(160)],
                )
            before_drop = database.stat().st_size
            store.drop("large_stage")
            compacted, before_compact, after_compact = store.compact_if_worthwhile(
                minimum_free_bytes=0,
                minimum_free_ratio=0,
            )
            assert compacted is True
            assert before_compact >= before_drop
            assert after_compact < before_compact
            frame = store.head(permanent, 10)
            assert frame.to_dict("records") == [{"ID": 1, "Text": "keep-a"}, {"ID": 2, "Text": "keep-b"}]
        finally:
            store.close()


def test_windows_build_uses_build_venv_before_dependency_install_and_checks_bundle_before_success():
    root = Path(__file__).resolve().parents[1]
    source = (root / "build_windows.bat").read_text(encoding="utf-8", errors="replace")
    create_venv = source.index('-m venv "%BUILD_VENV%"')
    install_step = source.index('-m pip install --disable-pip-version-check --only-binary=zxing-cpp --find-links ' + chr(34) + '%BARCODE_WHEEL_DIR%' + chr(34) + ' --requirement requirements-release.txt')
    pytest_step = source.index(r'tools\run_release_tests.py -q')
    bundle_step = source.index(r'tools\verify_windows_bundle.py "dist\ReportFlow"')
    packaged_selftest = source.index('--self-test "%SELFTEST_FILE%"')
    success_exit = source.index('exit /b 0', packaged_selftest)
    barcode_wheel_check = source.index('set "BUILD_STAGE=Barcode-Wheel-Pruefung"')
    assert create_venv < barcode_wheel_check < install_step < pytest_step < bundle_step < packaged_selftest < success_exit
    assert 'dependency_lock.py' not in source
    assert 'requirements-lock.txt' not in source
    assert '--require-hashes' not in source
    assert 'python -m pip install' not in source.lower().replace('"%python%" -m pip install', '')


def _process_probe(value: int) -> tuple[int, int]:
    import os
    import time

    time.sleep(0.2)
    return os.getpid(), value


def test_parallel_workers_can_use_multiple_processes_for_cpu_bound_work_and_keep_order():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        runner = ScenarioRunner(repo, paths, {"id": "cpu_parallel", "name": "cpu parallel", "steps": [], "options": {"parallel_workers": 3}})
        try:
            result = list(runner._parallel_process_map(_process_probe, range(12)))
        finally:
            runner.close()
        assert [value for _pid, value in result] == list(range(12))
        assert len({pid for pid, _value in result}) >= 2


def test_run_history_uses_atomic_backups_and_recovers_backup_only_run():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        scenario_id = "history_backup"
        run = {"id": "run_1", "scenario_id": scenario_id, "started_at": "2026-09-02T12:00:00", "status": "running"}
        path = repo.save_run(scenario_id, run)
        run["status"] = "success"
        repo.save_run(scenario_id, run)
        backup = path.with_suffix(path.suffix + ".bak")
        assert backup.is_file()
        path.unlink()
        runs = repo.list_runs(scenario_id)
        assert len(runs) == 1
        # The backup mirrors the latest committed state and is restored atomically.
        assert runs[0]["id"] == "run_1"
        assert runs[0]["status"] == "success"
        assert path.is_file()


def test_old_persisted_run_caches_are_pruned_but_current_cache_and_history_remain():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        paths, repo = _environment(root)
        scenario_id = "cache_prune"
        for run_id, started in (("run_old", "2026-09-01T10:00:00"), ("run_current", "2026-09-02T10:00:00")):
            repo.save_run(scenario_id, {"id": run_id, "scenario_id": scenario_id, "started_at": started, "status": "success"})
            cache = repo.cache_dir(scenario_id) / run_id
            cache.mkdir(parents=True, exist_ok=True)
            (cache / "pipeline.sqlite").write_bytes(b"cache")
        transient = repo.cache_dir(scenario_id) / "preview_transient"
        transient.mkdir(parents=True)
        (transient / "preview.tmp").write_text("keep", encoding="utf-8")

        removed = repo.prune_run_caches(scenario_id, keep_run_ids={"run_current"})
        assert removed == ["run_old"]
        assert not (repo.cache_dir(scenario_id) / "run_old").exists()
        assert (repo.cache_dir(scenario_id) / "run_current" / "pipeline.sqlite").is_file()
        assert transient.is_dir()
        assert {run["id"] for run in repo.list_runs(scenario_id)} == {"run_old", "run_current"}


def test_source_archive_validates_required_tree_and_writes_verified_zip():
    source = (Path(__file__).resolve().parents[1] / "tools" / "source_archive.py").read_text(encoding="utf-8")
    assert "missing_files" in source
    assert "missing_dirs" in source
    assert "archive.testzip()" in source
    assert "actual_names != expected_names" in source
    assert 'target.name + ".tmp"' in source
    assert "temporary.replace(target)" in source


def test_packaged_selftest_checks_all_runtime_reader_modules():
    source = (Path(__file__).resolve().parents[1] / "app" / "self_test.py").read_text(encoding="utf-8")
    for module in ("access_parser", "construct", "pypdf", "pyodbc", "pymupdf", "tabulate", "xlrd", "zxingcpp"):
        assert f"import {module}" in source
