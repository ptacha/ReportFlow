"""Only the selected task and its real upstream producers belong in preview."""
from __future__ import annotations

import copy
from pathlib import Path

from app.dependencies import preview_dependency_steps
from app.paths import AppPaths
from app.runner import STEP_TEMPLATES, ScenarioRunner
from app.storage import ScenarioRepository


def task(step_id: str, output: str, inputs: dict[str, str] | None = None,
         *, task_type: str = "csv_load", settings: dict | None = None) -> dict:
    return {
        "id": step_id,
        "name": step_id,
        "type": task_type,
        "inputs": inputs or {},
        "output": output,
        "settings": settings if settings is not None else copy.deepcopy(STEP_TEMPLATES[task_type]),
    }


def repository(root: Path) -> tuple[AppPaths, ScenarioRepository]:
    data = root / "data"
    paths = AppPaths(root, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    return paths, ScenarioRepository(paths)


def test_twentieth_unconnected_task_requires_no_earlier_tasks() -> None:
    steps = [task(f"unused_{i}", f"unused_output_{i}") for i in range(19)]
    steps.append(task("target", "target_output"))
    assert [step["id"] for step in preview_dependency_steps(steps, "target")] == ["target"]


def test_transitive_dependencies_across_unrelated_steps_in_original_order() -> None:
    steps = [
        task("source_a", "a"),
        task("unrelated_1", "unused_1"),
        task("source_b", "b"),
        task("joined", "joined_table", {"left": "a", "right": "b"}, task_type="data_join"),
        task("unrelated_2", "unused_2"),
        task("target", "final", {"source": "joined_table"}, task_type="sort_rows"),
        task("future", "later", {"source": "final"}, task_type="sort_rows"),
    ]
    assert [step["id"] for step in preview_dependency_steps(steps, "target")] == [
        "source_a", "source_b", "joined", "target"
    ]
    assert [step["id"] for step in preview_dependency_steps(steps, "source_b")] == ["source_b"]


def test_preview_traces_additional_result_tables_as_dependencies() -> None:
    settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
    settings["excluded_output"] = "excluded_files"
    steps = [
        task("list", "file_list", task_type="file_list", settings=settings),
        task("unused", "unused_output"),
        task("target", "sorted_exclusions", {"source": "excluded_files"}, task_type="sort_rows"),
    ]
    assert [step["id"] for step in preview_dependency_steps(steps, "target")] == ["list", "target"]


def test_bad_input_or_ambiguous_producer_must_not_preview_wrong_data() -> None:
    steps = [task("src_1", "same"), task("src_2", "same"), task("target", "out", {"source": "same"}, task_type="sort_rows")]
    try:
        preview_dependency_steps(steps, "target")
    except ValueError as exc:
        assert "mehrfach" in str(exc)
    else:
        raise AssertionError("Ambiguous producers should not be silently accepted")
    assert [step["id"] for step in preview_dependency_steps(steps, "src_2")] == ["src_2"]


def test_real_preview_only_runs_independent_twentieth_csv_import(tmp_path: Path) -> None:
    paths, repo = repository(tmp_path)
    csv_file = tmp_path / "selected.csv"
    csv_file.write_text("Wert\nNEU\n", encoding="utf-8")
    steps = []
    for i in range(19):
        settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
        settings["file"] = str(tmp_path / f"unreadable_{i}.csv")
        steps.append(task(f"unrelated_{i}", f"unused_{i}", settings=settings))
    settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    settings["file"] = str(csv_file)
    settings["automatic_columns"] = ["Wert"]
    steps.append(task("twentieth", "selected_data", settings=settings))
    scenario = {"id": "isolated_preview", "name": "Test", "steps": steps, "options": {}}
    completed: list[tuple[int, str]] = []
    runner = ScenarioRunner(repo, paths, scenario, step_changed=lambda index, state: completed.append((index, state)))
    try:
        result = runner.preview("twentieth")
        assert result["status"] == "success", result.get("error")
        assert result["preview_step_id"] == "twentieth"
        assert result["rows"] == 1
        assert result["preview_frame"].iloc[0]["Wert"] == "NEU"
        assert completed == [(0, "running"), (0, "success")]
        assert any("[Vorschau 1/1] twentieth" in text for text in result["log"])
        assert not any("unrelated_" in text for text in result["log"])
    finally:
        runner.close()


def test_real_preview_executes_only_selected_ancestors(tmp_path: Path) -> None:
    paths, repo = repository(tmp_path)
    csv_file = tmp_path / "selected.csv"
    csv_file.write_text("Wert\nz\na\n", encoding="utf-8")
    source_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    source_settings["file"] = str(csv_file)
    source_settings["automatic_columns"] = ["Wert"]
    skip_settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    skip_settings["file"] = str(tmp_path / "must_not_open.csv")
    sort_settings = copy.deepcopy(STEP_TEMPLATES["sort_rows"])
    sort_settings["columns"] = [{"column": "Wert", "ascending": True}]
    steps = [
        task("source", "read", settings=source_settings),
        task("skip1", "skip1_output", settings=skip_settings),
        task("sorted", "sorted_data", {"source": "read"}, task_type="sort_rows", settings=sort_settings),
        task("skip2", "skip2_output", settings=skip_settings),
        task("target", "final_data", {"source": "sorted_data"}, task_type="sort_rows", settings=sort_settings),
    ]
    scenario = {"id": "chain_preview", "name": "Test", "steps": steps, "options": {}}
    completed: list[tuple[int, str]] = []
    runner = ScenarioRunner(repo, paths, scenario, step_changed=lambda index, state: completed.append((index, state)))
    try:
        result = runner.preview("target")
        assert result["status"] == "success", result.get("error")
        assert result["rows"] == 2
        assert result["preview_frame"]["Wert"].tolist() == ["a", "z"]
        assert completed == [
            (0, "running"), (0, "success"),
            (1, "running"), (1, "success"),
            (2, "running"), (2, "success"),
        ]
        assert [text.split("[Vorschau ", 1)[1].split("] ", 1)[1] for text in result["log"] if "[Vorschau " in text] == [
            "source", "sorted", "target"
        ]
    finally:
        runner.close()


def test_missing_dependency_reports_error_without_running_unrelated_tasks(tmp_path: Path) -> None:
    paths, repo = repository(tmp_path)
    scenario = {
        "id": "broken_preview", "name": "Test", "options": {},
        "steps": [
            task("earlier", "unused", settings={**STEP_TEMPLATES["csv_load"], "file": "does-not-exist.csv"}),
            task("target", "out", {"source": "not_produced"}, task_type="sort_rows", settings={"columns": [{"column": "Wert"}]}),
        ],
    }
    runner = ScenarioRunner(repo, paths, scenario)
    try:
        result = runner.preview("target")
        assert result["status"] == "error"
        assert "not_produced" in result["error"]["message"]
    finally:
        runner.close()
