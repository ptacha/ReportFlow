"""Header meaning survives saved tasks, file-list checkpoints and batching."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import copy
import json
from pathlib import Path

import pandas as pd
import pytest

from app.core import csv_structure_discovery as discovery
from app.core.execution import StepOutcome
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import VOLLSTAENDIGER_PFAD
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def environment(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Header integration")
    runner = ScenarioRunner(repository, paths, scenario, run_id="headers")
    try:
        yield repository, paths, runner, scenario
    finally:
        runner.close()


def merge_task(folder, **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
    settings.update(source_directory=str(folder), recursive=False, csv_format_mode="manual",
                    encoding="utf-8", delimiter=";", header_mode="first_file",
                    discovered_columns=["ID", "Text"], column_structure_mode="flexible")
    settings.update(overrides)
    return {"id": "merge", "name": "CSV headers", "type": "csv_merge", "output": "merged",
            "inputs": {}, "settings": settings}


def unwrap(value):
    return value.value if isinstance(value, StepOutcome) else value


def file_list(runner, paths):
    store = runner._store()
    name = store.new_name("ordered_files")
    store.append_frame(name, pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(path) for path in paths]}), create=True)
    reference = store.ref(name)
    runner.values["files"] = reference
    return {"checkpoint_database": str(store.database_path), "checkpoint_table": reference.table_name}


def discover_from_checkpoint(folder, settings, checkpoint):
    return discovery.discover_csv_structure({
        "step_type": "csv_merge", "base_directory": str(folder), "settings": settings,
        "selected_output": {"value": "files", **checkpoint},
    })


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("structure", ["strict", "flexible"])
@pytest.mark.parametrize("mode", ["first_file", "each_file"])
def test_each_file_has_its_own_header_independent_of_file_list_order(
        environment, tmp_path, reverse, structure, mode):
    _repository, _paths, runner, _scenario = environment
    folder = tmp_path / "input"
    folder.mkdir()
    # Runtime intentionally sorts file paths. Change names as well as the
    # checkpoint order so the other business file really is read first.
    empty = folder / ("z_header_only.csv" if reverse else "0_header_only.csv")
    first = folder / ("b.csv" if reverse else "a.csv")
    second = folder / ("a.csv" if reverse else "b.csv")
    empty.write_text("ID;Text\n", encoding="utf-8")
    first.write_text("ID;Text\n0001;Ä\n0002;5,0\n", encoding="utf-8")
    second.write_text("ID;Text\n0003;三\n0004;5.0\n", encoding="utf-8")
    ordered = [empty, first, second]
    expected = [["0001", "Ä"], ["0002", "5,0"], ["0003", "三"], ["0004", "5.0"]]
    if reverse:
        ordered.reverse()
        expected = expected[2:] + expected[:2]
    checkpoint = file_list(runner, ordered)
    step = merge_task(folder, header_mode=mode, column_structure_mode=structure)
    step["inputs"] = {"source": "files"}
    result = unwrap(runner._csv_merge(step))
    frame = result.head(20)
    assert drop_internal_provenance(frame).values.tolist() == expected
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2, 3, 2, 3]
    assert result.logical_types["ID"] == result.logical_types["Text"] == "text"
    discovered = discover_from_checkpoint(folder, step["settings"], checkpoint)
    assert discovered["status"] == "ok", discovered
    assert discovered["columns"] == ["ID", "Text"]
    assert discovered["preview"]["rows"] == expected
    assert (discovered["files"], discovered["records"]) == (3, 7)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode", ["no_header", "none", "no"])
def test_headerless_file_lists_preserve_the_first_record_of_every_file(
        environment, tmp_path, reverse, mode):
    _repository, _paths, runner, _scenario = environment
    folder = tmp_path / "input"
    folder.mkdir()
    first = folder / ("b.csv" if reverse else "a.csv")
    second = folder / ("a.csv" if reverse else "b.csv")
    # A header-looking row is legitimate business data in this explicit mode.
    first.write_text("ID;Text\n0001;5,0\n", encoding="utf-8")
    second.write_text("0002;5.0\n0003;Ä\n", encoding="utf-8")
    ordered = [first, second]
    expected = [["ID", "Text"], ["0001", "5,0"], ["0002", "5.0"], ["0003", "Ä"]]
    if reverse:
        ordered.reverse()
        expected = expected[2:] + expected[:2]
    checkpoint = file_list(runner, ordered)
    step = merge_task(folder, header_mode=mode, custom_columns=["ID", "Text"])
    step["inputs"] = {"source": "files"}
    result = unwrap(runner._csv_merge(step))
    frame = result.head(10)
    assert drop_internal_provenance(frame).values.tolist() == expected
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [1, 2, 1, 2]
    discovered = discover_from_checkpoint(folder, step["settings"], checkpoint)
    assert discovered["status"] == "ok", discovered
    assert discovered["columns"] == ["ID", "Text"]
    assert discovered["preview"]["rows"] == expected
    assert (discovered["files"], discovered["records"]) == (2, 4)


def test_saved_legacy_task_public_preview_uses_each_header_without_rewriting_history(environment, tmp_path):
    repository, paths, _runner, scenario = environment
    folder = tmp_path / "input"
    folder.mkdir()
    (folder / "a.csv").write_text("ID;Text\n0001;first\n", encoding="utf-8")
    (folder / "b.csv").write_text("ID;Text\n0002;second\n", encoding="utf-8")
    scenario["steps"] = [merge_task(folder)]
    repository.save_scenario(scenario)
    primary = repository.scenario_dir(scenario["id"]) / "scenario.json"
    # Reproduce a real legacy JSON even if a future save path canonicalizes it.
    legacy = json.loads(primary.read_text(encoding="utf-8-sig"))
    legacy["steps"][0]["settings"]["header_mode"] = "first_file"
    primary.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
    history = {path.name: path.read_bytes() for path in repository.versions_dir(scenario["id"]).glob("*.json")}
    primary_before = primary.read_bytes()
    loaded = repository.get_scenario(scenario["id"])
    assert primary.read_bytes() == primary_before
    assert {path.name: path.read_bytes() for path in repository.versions_dir(scenario["id"]).glob("*.json")} == history
    value = ScenarioRunner(repository, paths, loaded, run_id="saved_header_preview")
    try:
        result = value.preview("merge", row_limit=100)
        assert result["status"] == "success", result
        assert result["rows"] == 2
        assert result["preview_frame"][["ID", "Text"]].values.tolist() == [
            ["0001", "first"], ["0002", "second"],
        ]
        assert result["checkpoint_table"] == result["output_checkpoints"]["merged"]
        assert Path(result["pipeline_database"]).is_file()
    finally:
        value.close()
    assert primary.read_bytes() == primary_before
    assert {path.name: path.read_bytes() for path in repository.versions_dir(scenario["id"]).glob("*.json")} == history


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("has_header", [False, True])
def test_automatic_format_keeps_per_file_header_detection_in_both_orders(
        environment, tmp_path, reverse, has_header):
    _repository, _paths, runner, _scenario = environment
    folder = tmp_path / "input"
    folder.mkdir()
    first = folder / ("b.csv" if reverse else "a.csv")
    second = folder / ("a.csv" if reverse else "b.csv")
    header = "ID;Name;Amount\n" if has_header else ""
    first.write_text(header + "0001;Alice;10\n0002;Bob;20\n0003;Eva;30\n", encoding="utf-8")
    second.write_text(header + "0004;Clara;40\n0005;Dennis;50\n0006;Frank;60\n", encoding="utf-8")
    ordered = [first, second]
    expected = [["0001", "Alice", "10"], ["0002", "Bob", "20"], ["0003", "Eva", "30"],
                ["0004", "Clara", "40"], ["0005", "Dennis", "50"], ["0006", "Frank", "60"]]
    if reverse:
        ordered.reverse()
        expected = expected[3:] + expected[:3]
    checkpoint = file_list(runner, ordered)
    step = merge_task(folder, csv_format_mode="automatic", header_mode="first_file",
                      discovered_columns=[], custom_columns=["inactive", "manual", "columns"])
    step["inputs"] = {"source": "files"}
    result = unwrap(runner._csv_merge(step))
    frame = drop_internal_provenance(result.head(10))
    expected_columns = ["ID", "Name", "Amount"] if has_header else ["Spalte_1", "Spalte_2", "Spalte_3"]
    assert list(frame.columns) == expected_columns
    assert frame.values.tolist() == expected
    discovered = discover_from_checkpoint(folder, step["settings"], checkpoint)
    assert discovered["status"] == "ok", discovered
    assert discovered["columns"] == expected_columns
    assert discovered["preview"]["rows"] == expected


@pytest.mark.parametrize("mode,contents,expected_row", [
    ("first_file", "ID;Text\n0001;5,0\n", 2),
    ("first_row", "ID;Text\n0001;5,0\n", 2),
    ("no_header", "0001;5,0\n", 1),
])
def test_single_csv_import_remains_consistent_with_merge_header_meaning(
        environment, tmp_path, mode, contents, expected_row):
    _repository, _paths, runner, _scenario = environment
    source = tmp_path / "one.csv"
    source.write_text(contents, encoding="utf-8")
    settings = copy.deepcopy(STEP_TEMPLATES["csv_load"])
    settings.update(file=str(source), csv_format_mode="manual", encoding="utf-8", delimiter=";",
                    header_mode=mode, custom_columns=["ID", "Text"], discovered_columns=["ID", "Text"])
    reference = runner._csv_load({"id": "single", "type": "csv_load", "output": "one", "inputs": {},
                                  "settings": settings})
    frame = reference.head(10)
    assert drop_internal_provenance(frame).values.tolist() == [["0001", "5,0"]]
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [expected_row]


def test_legacy_header_mode_retains_single_pass_bounded_writes_and_no_copy_finalize(
        environment, tmp_path, monkeypatch):
    _repository, _paths, runner, _scenario = environment
    folder = tmp_path / "input"
    folder.mkdir()
    for number in range(121):
        (folder / f"{number:04}.csv").write_text(f"ID;Text\n{number:06};5,0\n", encoding="utf-8")
    runner.chunk_size = 50
    store = runner._store()
    opened = Counter()
    writes = []
    sql = []
    original_open = runner._open_csv_reference_binary
    original_append = store.append_frame
    original_connect = store.connect

    @contextmanager
    def observe_open(reference):
        opened[Path(reference["path"]).name] += 1
        with original_open(reference) as result:
            yield result

    def observe_append(*args, **kwargs):
        writes.append(len(args[1]))
        return original_append(*args, **kwargs)

    @contextmanager
    def observe_connect():
        with original_connect() as connection:
            connection.set_trace_callback(sql.append)
            try:
                yield connection
            finally:
                connection.set_trace_callback(None)

    monkeypatch.setattr(runner, "_open_csv_reference_binary", observe_open)
    monkeypatch.setattr(store, "append_frame", observe_append)
    monkeypatch.setattr(store, "connect", observe_connect)
    result = unwrap(runner._csv_merge(merge_task(folder)))
    frame = result.head(200)
    assert frame["ID"].tolist() == [f"{number:06}" for number in range(121)]
    assert frame["Text"].tolist() == ["5,0"] * 121
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2] * 121
    assert len(opened) == 121 and set(opened.values()) == {1}
    assert writes[0] == 1 and sum(writes) == 121 and max(writes) <= 50 and len(writes) <= 5
    assert not any(" AS SELECT " in statement.upper() for statement in sql)
    assert sum(statement.lstrip().upper().startswith("ALTER TABLE") and " RENAME TO " in statement.upper()
               for statement in sql) == 1
