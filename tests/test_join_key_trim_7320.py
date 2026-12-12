"""Optional JOIN-key trimming changes comparisons, never source or output cells."""
from __future__ import annotations

import copy
from datetime import date, datetime

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("JOIN trim"), run_id="join_trim")
    try:
        yield instance
    finally:
        instance.close()


def put(runner, label, frame):
    ref = runner._store().from_frame(frame, label)
    runner.values[label] = ref
    return ref


def keyed(runner, label, values):
    return put(runner, label, pd.DataFrame({"K": pd.Series(values, dtype="string"),
                                          label: [f"{label}{number}" for number in range(len(values))]}))


def join(runner, **overrides):
    settings = {"keys": [{"left_column": "K", "right_column": "K"}],
                "join_type": "left", "multiple_matches": "expand",
                "unmatched_output": "left_unmatched", "right_unmatched_output": "right_unmatched"}
    settings.update(overrides)
    return runner._data_join({"type": "data_join", "inputs": {"left": "L", "right": "R"},
                              "output": "joined", "settings": settings})


@pytest.mark.parametrize("enabled", [None, False, True])
def test_trimming_is_opt_in_and_applied_to_both_sides_without_changing_output(runner, enabled):
    left = keyed(runner, "L", [" A", "B ", " C "])
    right = keyed(runner, "R", ["A ", " B", "C"])
    before = left.head(10), right.head(10)
    outcome = join(runner, **({} if enabled is None else {"trim_strings": enabled}))
    result = outcome.value.head(10)
    assert result["R"].notna().sum() == (3 if enabled else 0)
    assert result["K"].tolist() == [" A", "B ", " C "]
    if enabled:
        assert result["K_right"].tolist() == ["A ", " B", "C"]
    assert outcome.extras["left_unmatched"].row_count == outcome.extras["right_unmatched"].row_count == (0 if enabled else 3)
    assert outcome.message == ("Übereinstimmung: 100.00%" if enabled else "Übereinstimmung: 0.00%")
    pd.testing.assert_frame_equal(left.head(10), before[0])
    pd.testing.assert_frame_equal(right.head(10), before[1])


def test_every_composite_key_part_is_trimmed_but_internal_spaces_stay_significant(runner):
    left = put(runner, "L", pd.DataFrame({"K": [" A ", " A "], "Second": [" X ", "X Y"], "L": ["match", "internal"]}))
    right = put(runner, "R", pd.DataFrame({"K": ["A", " A "], "Second": ["X", "XY"], "R": ["match", "different"]}))
    originals = left.head(10), right.head(10)
    outcome = join(runner, trim_strings=True, keys=[{"left_column": name, "right_column": name}
                                                   for name in ("K", "Second")])
    result = outcome.value.head(10)
    assert result.loc[result["L"] == "match", "R"].tolist() == ["match"]
    assert result.loc[result["L"] == "internal", "R"].isna().all()
    assert outcome.message == "Übereinstimmung: 50.00%"
    assert outcome.extras["left_unmatched"].head(10)["Second"].tolist() == ["X Y"]
    assert outcome.extras["right_unmatched"].head(10)["Second"].tolist() == ["XY"]
    pd.testing.assert_frame_equal(left.head(10), originals[0])
    pd.testing.assert_frame_equal(right.head(10), originals[1])


@pytest.mark.parametrize("mode,rows", [("inner", 1), ("left", 2), ("right", 2), ("outer", 3)])
def test_all_join_modes_share_trimmed_matching_unmatched_reports_and_percentage(runner, mode, rows):
    keyed(runner, "L", [" A ", " L "])
    keyed(runner, "R", ["A", " R "])
    outcome = join(runner, trim_strings=True, join_type=mode)
    assert outcome.value.row_count == rows
    matched = outcome.value.head(10).dropna(subset=["L", "R"])
    assert list(zip(matched["K"], matched["K_right"])) == [(" A ", "A")]
    assert outcome.extras["left_unmatched"].head(10)["K"].tolist() == [" L "]
    assert outcome.extras["right_unmatched"].head(10)["K"].tolist() == [" R "]
    assert outcome.message == "Übereinstimmung: 50.00%"


@pytest.mark.parametrize("multiple,expected", [("expand", {"R0", "R1"}), ("first", {"R0"}),
                                               ("last", {"R1"}), ("error", None)])
def test_duplicates_created_by_trim_use_the_same_keys_as_matching(runner, multiple, expected):
    left = keyed(runner, "L", [" A "])
    right = keyed(runner, "R", [" A ", "A", " B "])
    originals = left.head(10), right.head(10)
    if multiple == "error":
        with pytest.raises(ValueError, match="Doppelte Schlüssel"):
            join(runner, trim_strings=True, multiple_matches=multiple)
    else:
        outcome = join(runner, trim_strings=True, multiple_matches=multiple)
        assert set(outcome.value.head(10)["R"]) == expected
        assert outcome.extras["left_unmatched"].row_count == 0
        assert outcome.extras["right_unmatched"].head(10)["K"].tolist() == [" B "]
        assert outcome.message == "Übereinstimmung: 100.00%"
    pd.testing.assert_frame_equal(left.head(10), originals[0])
    pd.testing.assert_frame_equal(right.head(10), originals[1])
    with runner._store().connect() as db:
        temporary = db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'join_left_stage%' "
                               "OR name LIKE 'join_right_stage%' OR name LIKE 'join_right_unique%'").fetchall()
    assert temporary == []


@pytest.mark.parametrize("left_value,left_dtype,right_value,right_dtype,matches", [
    (5, "Int64", " 5 ", "string", 0),
    (True, "boolean", 1, "Int64", 0),
    (date(2026, 10, 20), "object", " 2026-10-20 ", "string", 0),
    (5, "Int64", 5.0, "Float64", 0),
    (9007199254740993, "Int64", 9007199254740993, "Int64", 1),
    (date(2026, 10, 20), "object", date(2026, 10, 20), "object", 1),
    (datetime(2026, 10, 20, 12, 34, 56), "object", datetime(2026, 10, 20, 12, 34, 56), "object", 1),
    (False, "boolean", False, "boolean", 1),
])
def test_trim_does_not_convert_semantic_types_or_round_large_numbers(
    runner, left_value, left_dtype, right_value, right_dtype, matches,
):
    left = put(runner, "L", pd.DataFrame({"K": pd.Series([left_value], dtype=left_dtype), "L": ["left"]}))
    right = put(runner, "R", pd.DataFrame({"K": pd.Series([right_value], dtype=right_dtype), "R": ["right"]}))
    originals = left.head(10), right.head(10)
    outcome = join(runner, trim_strings=True, join_type="inner")
    assert outcome.value.row_count == matches
    assert outcome.extras["left_unmatched"].row_count == outcome.extras["right_unmatched"].row_count == 1 - matches
    assert outcome.value.logical_types["K"] == left.logical_types["K"]
    assert outcome.value.logical_types["K_right"] == right.logical_types["K"]
    pd.testing.assert_frame_equal(left.head(10), originals[0])
    pd.testing.assert_frame_equal(right.head(10), originals[1])


def test_zero_stays_valid_and_missing_space_only_and_non_ascii_keys_keep_existing_semantics(runner):
    keyed(runner, "L", ["0", None, "", "   ", " A ", "A B", "A\t", "\u00a0A\u00a0"])
    keyed(runner, "R", ["0", None, "", " ", "A", "AB"])
    outcome = join(runner, trim_strings=True, multiple_matches="error", join_type="outer")
    matched = outcome.value.head(30).dropna(subset=["L", "R"])
    assert set(zip(matched["L"], matched["R"])) == {("L0", "R0"), ("L4", "R4")}
    assert outcome.extras["left_unmatched"].head(20)["L"].tolist() == ["L1", "L2", "L3", "L5", "L6", "L7"]
    assert outcome.extras["right_unmatched"].head(20)["R"].tolist() == ["R1", "R2", "R3", "R5"]
    assert outcome.message == "Übereinstimmung: 25.00%"


def test_explicit_text_conversion_then_trim_matches_without_changing_numeric_output(runner):
    left = put(runner, "L", pd.DataFrame({"K": pd.Series([123], dtype="Int64"), "L": ["left"]}))
    right = keyed(runner, "R", [" 123 ", "00123"])
    outcome = join(runner, trim_strings=True, keys=[{
        "left_column": "K", "right_column": "K",
        "left_transformations": ["to_string"], "right_transformations": ["to_string"],
    }])
    assert outcome.value.head(10)["K"].tolist() == [123]
    assert outcome.value.head(10)["K_right"].tolist() == [" 123 "]
    assert outcome.value.logical_types["K"] == "integer"
    assert outcome.value.logical_types["K_right"] == "text"
    assert outcome.extras["right_unmatched"].head(10)["K"].tolist() == ["00123"]
    assert left.head(5)["K"].iloc[0] == 123 and right.head(5)["K"].tolist() == [" 123 ", "00123"]


def test_trim_happens_before_the_selected_remove_leading_zeros_transformation(runner):
    keyed(runner, "L", [" 00123 "])
    keyed(runner, "R", ["123"])
    keys = [{"left_column": "K", "right_column": "K",
             "left_transformations": ["remove_leading_zeros"], "right_transformations": ["remove_leading_zeros"]}]
    unchanged = join(runner, keys=keys, trim_strings=False)
    trimmed = join(runner, keys=keys, trim_strings=True)
    assert unchanged.value.head(5)["R"].isna().all()
    assert trimmed.value.head(5)["R"].tolist() == ["R0"]
    assert trimmed.value.head(5)["K"].tolist() == [" 00123 "]


def test_csv_conversion_join_excel_chain_keeps_original_keys_types_and_complete_ledger(tmp_path):
    left_path, right_path = tmp_path / "left.csv", tmp_path / "right.csv"
    left_path.write_text("K;ID;L\n A ;5,0;main\n Q ;7;orphan\n", encoding="utf-8-sig")
    right_path.write_text("K;ID;R\nA ;5.0;lookup\nR;8;right-only\n", encoding="utf-8-sig")
    originals = {path: path.read_bytes() for path in (left_path, right_path)}
    output = tmp_path / "joined.xlsx"

    def task(kind, name, inputs=None, **settings):
        options = copy.deepcopy(STEP_TEMPLATES[kind])
        options.update(settings)
        return {"id": name, "name": name, "type": kind, "output": name, "inputs": inputs or {}, "settings": options}

    steps = [
        task("csv_load", "left", file=str(left_path), csv_format_mode="manual", encoding="utf-8-sig",
             delimiter=";", header_mode="first_row", discovered_columns=["K", "ID", "L"], selected_columns=["K", "ID", "L"]),
        task("csv_load", "right", file=str(right_path), csv_format_mode="manual", encoding="utf-8-sig",
             delimiter=";", header_mode="first_row", discovered_columns=["K", "ID", "R"], selected_columns=["K", "ID", "R"]),
        task("convert_data_type", "left_int", {"source": "left"}, decimal_separator=",",
             rules=[{"column": "ID", "operations": ["to_integer"]}]),
        task("convert_data_type", "right_int", {"source": "right"}, decimal_separator=".",
             rules=[{"column": "ID", "operations": ["to_integer"]}]),
        task("data_join", "joined", {"left": "left_int", "right": "right_int"}, trim_strings=True,
             keys=[{"left_column": name, "right_column": name} for name in ("K", "ID")],
             join_type="left", multiple_matches="error", unmatched_output="left_missing", right_unmatched_output="right_missing"),
        task("excel_export", "excel", {"source": "joined", "sheet_2": "left_missing", "sheet_3": "right_missing"},
             output_file_name=str(output), overwrite=True, include_run_info=False,
             sheets=[{"input": "source", "sheet_name": "Joined", "selected_columns": ["K", "ID", "L", "K_right", "R"], "rename_columns": {}},
                     {"input": "sheet_2", "sheet_name": "LeftMissing", "selected_columns": ["K", "ID", "L"], "rename_columns": {}},
                     {"input": "sheet_3", "sheet_name": "RightMissing", "selected_columns": ["K", "ID", "R"], "rename_columns": {}}]),
    ]
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    scenario = repository.create_scenario("Trimmed JOIN pipeline")
    scenario["steps"] = steps
    instance = ScenarioRunner(repository, paths, scenario, run_id="join_trim_pipeline")
    try:
        result = instance.run()
        assert result["status"] == "warning", result
        ledger = result["datensatzbilanz"]
        assert ledger["status"] == "OK" and ledger["exports"], ledger
        assert all(item["status"] == "OK" and item["unexplained"] == 0 for item in ledger["exports"])
        assert instance.values["joined"].logical_types["ID"] == "integer"
        assert instance.values["joined"].head(5)["K"].tolist() == [" A ", " Q "]
        assert instance.values["left_missing"].head(5)["K"].tolist() == [" Q "]
        assert instance.values["right_missing"].head(5)["K"].tolist() == ["R"]
        workbook = import_openpyxl().load_workbook(output, read_only=True, data_only=True)
        try:
            assert list(workbook["Joined"].iter_rows(values_only=True)) == [
                ("K", "ID", "L", "K_right", "R"), (" A ", 5, "main", "A ", "lookup"), (" Q ", 7, "orphan", None, None)]
            assert list(workbook["LeftMissing"].iter_rows(values_only=True)) == [("K", "ID", "L"), (" Q ", 7, "orphan")]
            assert list(workbook["RightMissing"].iter_rows(values_only=True)) == [("K", "ID", "R"), ("R", 8, "right-only")]
        finally:
            workbook.close()
        assert all(path.read_bytes() == content for path, content in originals.items())
    finally:
        instance.close()
