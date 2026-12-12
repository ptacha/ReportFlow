"""Source metadata names must never replace imported business fields."""
from __future__ import annotations

import copy
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.provenance import drop_internal_provenance, visible_columns
from app.runner import ScenarioRunner
from app.schema import infer_step_schema
from app.storage import ScenarioRepository
from app.system_columns import QUELLBLATT, QUELLDATEI, QUELLPFAD, QUELLTABELLE
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "service_source_7313", "name": "Source metadata", "steps": [],
        "options": {"chunk_rows": 500},
    }, run_id="service_source_7313")
    yield instance
    instance.close()


def settings_for(kind, **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    if kind in {"csv_load", "csv_merge"}:
        settings.update(csv_format_mode="manual", encoding="utf-8-sig", delimiter=";", quote_character='"')
    settings.update(overrides)
    return settings


def step_for(kind, settings, output="result"):
    return {"type": kind, "inputs": {}, "output": output, "settings": settings}


def workbook_at(path, sheets):
    workbook = import_openpyxl().Workbook()
    workbook.remove(workbook.active)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    workbook.save(path)
    workbook.close()


def test_csv_plain_metadata_like_business_headers_stay_unchanged(runner, tmp_path):
    path = tmp_path / "business.csv"
    raw = ["ID", "Quelldatei", "Quellpfad"]
    path.write_text(";".join(raw) + "\n1;original.csv;business-path\n", encoding="utf-8")
    step = step_for("csv_load", settings_for("csv_load", file=str(path), discovered_columns=raw,
                    header_mode="first_row", add_source_file_column=True, add_source_path_column=True))
    result = drop_internal_provenance(runner._csv_load(step).head(10))
    assert result.columns.tolist() == infer_step_schema(step, {}) == [*raw, QUELLDATEI, QUELLPFAD]
    assert result.iloc[0].tolist() == ["1", "original.csv", "business-path", path.name, str(path)]


@pytest.mark.parametrize("header_mode", ["first_row", "no_header"])
def test_csv_collision_aliases_are_case_insensitive_and_stable_across_chunks(runner, tmp_path, header_mode):
    path = tmp_path / "chunked.csv"
    raw = ["ID", QUELLDATEI, "_service.quelldatei_2", "_SERVICE.QUELLPFAD"]
    records = [f"{index};business-{index};occupied-{index};path-{index}" for index in range(1101)]
    path.write_text((";".join(raw) + "\n" if header_mode == "first_row" else "") + "\n".join(records), encoding="utf-8")
    step = step_for("csv_load", settings_for("csv_load", file=str(path),
                    discovered_columns=raw if header_mode == "first_row" else [],
                    header_mode=header_mode, custom_columns=raw if header_mode == "no_header" else [],
                    add_source_file_column=True, add_source_path_column=True))
    ref = runner._csv_load(step)
    result = drop_internal_provenance(ref.head(1200))
    assert ref.row_count == 1101
    assert result.columns.tolist() == infer_step_schema(step, {}) == [*raw, QUELLDATEI + "_3", QUELLPFAD + "_2"]
    for index in (0, 499, 500, 999, 1100):
        assert result.iloc[index][QUELLDATEI] == f"business-{index}"
        assert result.iloc[index][QUELLDATEI + "_3"] == path.name
        assert result.iloc[index][QUELLPFAD + "_2"] == str(path)


def test_csv_merge_reserves_collision_from_later_file_before_first_chunk(runner, tmp_path):
    source = tmp_path / "sources"
    source.mkdir()
    (source / "a.csv").write_text("ID;Quelldatei\n" + "\n".join(f"{index};business-a" for index in range(510)), encoding="utf-8")
    (source / "b.csv").write_text("ID;Quelldatei;_service.quelldatei\nlast;business-b;reserved-b\n", encoding="utf-8")
    raw = ["ID", "Quelldatei", "_service.quelldatei"]
    step = step_for("csv_merge", settings_for("csv_merge", source_directory=str(source),
                    discovered_columns=raw, header_mode="each_file", column_structure_mode="flexible",
                    add_source_file_column=True))
    result = drop_internal_provenance(runner._csv_merge(step).head(600))
    assert result.columns.tolist() == infer_step_schema(step, {})
    assert result[QUELLDATEI + "_2"].tolist() == ["a.csv"] * 510 + ["b.csv"]
    assert result.iloc[510]["_service.quelldatei"] == "reserved-b"
    assert result["Quelldatei"].tolist() == ["business-a"] * 510 + ["business-b"]


def test_csv_merge_detects_new_source_collision_without_saved_discovery(runner, tmp_path):
    (tmp_path / "a.csv").write_text("ID\nfirst\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("ID;_Service.Quelldatei\nlast;business\n", encoding="utf-8")
    settings = settings_for("csv_merge", source_directory=str(tmp_path), discovered_columns=[],
                            header_mode="each_file", column_structure_mode="flexible", add_source_file_column=True)
    result = drop_internal_provenance(runner._csv_merge(step_for("csv_merge", settings)).head(10))
    assert result[QUELLDATEI + "_2"].tolist() == ["a.csv", "b.csv"]
    assert result.iloc[1][QUELLDATEI] == "business"


def test_csv_merge_selected_projection_keeps_alias_reserved_by_unselected_raw_column(runner, tmp_path):
    (tmp_path / "source.csv").write_text("ID;_Service.Quelldatei\n1;business\n", encoding="utf-8")
    settings = settings_for("csv_merge", source_directory=str(tmp_path), discovered_columns=["ID", QUELLDATEI],
                            selected_columns=["ID"], header_mode="each_file", add_source_file_column=True)
    step = step_for("csv_merge", settings)
    result = drop_internal_provenance(runner._csv_merge(step).head(10))
    assert result.columns.tolist() == infer_step_schema(step, {}) == ["ID", QUELLDATEI + "_2"]
    assert result.iloc[0][QUELLDATEI + "_2"] == "source.csv"


def test_csv_merge_legacy_header_mode_reads_each_header_and_preserves_custom_metadata(runner, tmp_path):
    raw = ["ID", QUELLDATEI]
    (tmp_path / "a.csv").write_text(";".join(raw) + "\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text(";".join(raw) + "\n1;business-first\n2;business-second\n", encoding="utf-8")
    settings = settings_for("csv_merge", source_directory=str(tmp_path), header_mode="first_file",
                            discovered_columns=raw, add_source_file_column=True)
    step = step_for("csv_merge", settings)
    result = drop_internal_provenance(runner._csv_merge(step).head(10))
    assert result.columns.tolist() == infer_step_schema(step, {}) == [*raw, QUELLDATEI + "_2"]
    assert result[QUELLDATEI].tolist() == ["business-first", "business-second"]
    assert result[QUELLDATEI + "_2"].tolist() == ["b.csv", "b.csv"]


def test_report_only_csv_merge_uses_same_collision_alias_as_schema(runner, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    excluded = source / "skip.csv"
    excluded.write_text("broken", encoding="utf-8")
    raw = ["ID", QUELLDATEI, "_SERVICE.QUELLPFAD"]
    settings = settings_for("csv_merge", source_directory=str(source), discovered_columns=raw,
                            selected_columns=["ID"], add_source_file_column=True, add_source_path_column=True,
                            excluded_paths=[{"type": "file", "path": str(excluded)}], excluded_output="omitted")
    step = step_for("csv_merge", settings)
    outcome = runner._csv_merge(step)
    assert outcome.value.row_count == 0
    assert visible_columns(outcome.value.columns) == infer_step_schema(step, {}) == ["ID", QUELLDATEI + "_2", QUELLPFAD + "_2"]
    assert outcome.extras["omitted"].row_count == 1


def test_excel_plain_metadata_like_business_headers_stay_unchanged(runner, tmp_path):
    path = tmp_path / "business.xlsx"
    raw = ["ID", "Quelldatei", "Quellpfad", "Quellblatt"]
    workbook_at(path, {"Data": [raw, [1, "business.csv", "business-path", "business-sheet"]]})
    step = step_for("excel_load", settings_for("excel_load", file=str(path), sheet="Data", discovered_columns=raw,
                    add_source_file_column=True, add_source_path_column=True, add_source_sheet_column=True))
    result = drop_internal_provenance(runner._excel_load(step).head(10))
    assert result.columns.tolist() == infer_step_schema(step, {}) == [*raw, QUELLDATEI, QUELLPFAD, QUELLBLATT]
    assert result.iloc[0].tolist() == ["1", "business.csv", "business-path", "business-sheet", path.name, str(path), "Data"]


@pytest.mark.parametrize("header_mode", ["first_row", "no_header"])
def test_excel_aliases_preserve_business_fields_and_chunks(runner, tmp_path, header_mode):
    path = tmp_path / "chunked.xlsx"
    raw = ["ID", QUELLDATEI, "_service.quelldatei_2", "_SERVICE.QUELLBLATT"]
    rows = [[index, f"business-{index}", "reserved", "business-sheet"] for index in range(1001)]
    workbook_at(path, {"Data": ([raw] if header_mode == "first_row" else []) + rows})
    step = step_for("excel_load", settings_for("excel_load", file=str(path), sheet="Data",
                    discovered_columns=raw if header_mode == "first_row" else [],
                    header_mode=header_mode, custom_columns=raw if header_mode == "no_header" else [],
                    add_source_file_column=True, add_source_sheet_column=True))
    ref = runner._excel_load(step)
    result = drop_internal_provenance(ref.head(1100))
    assert ref.row_count == 1001
    assert result.columns.tolist() == infer_step_schema(step, {}) == [*raw, QUELLDATEI + "_3", QUELLBLATT + "_2"]
    assert result[QUELLDATEI].tolist() == [f"business-{index}" for index in range(1001)]
    assert result[QUELLDATEI + "_3"].unique().tolist() == [path.name]
    assert result[QUELLBLATT + "_2"].unique().tolist() == ["Data"]


@pytest.mark.parametrize("discovered", [True, False])
def test_excel_all_sheets_reserve_later_collision_before_writing_first_sheet(runner, tmp_path, discovered):
    path = tmp_path / "sheets.xlsx"
    raw = ["ID", "_service.quellblatt"]
    workbook_at(path, {"First": [["ID"], *[[index] for index in range(510)]],
                       "Second": [raw, [999, "business-sheet"]]})
    step = step_for("excel_load", settings_for("excel_load", file=str(path), discovered_columns=raw if discovered else [],
                    all_sheets=True, all_sheets_structure_mode="flexible", add_source_sheet_column=True))
    result = drop_internal_provenance(runner._excel_load(step).head(600))
    assert result.columns.tolist() == [*raw, QUELLBLATT + "_2"]
    if discovered:
        assert result.columns.tolist() == infer_step_schema(step, {})
    assert result[QUELLBLATT + "_2"].tolist() == ["First"] * 510 + ["Second"]
    assert result.iloc[510]["_service.quellblatt"] == "business-sheet"


@pytest.mark.parametrize("kind,extension", [("csv_load", ".csv"), ("excel_load", ".xlsx")])
def test_header_only_sources_fail_clearly_instead_of_leaking_partial_metadata(runner, tmp_path, kind, extension):
    path = tmp_path / ("empty" + extension)
    raw = ["ID", QUELLDATEI]
    if kind == "csv_load":
        path.write_text(";".join(raw) + "\n", encoding="utf-8")
    else:
        workbook_at(path, {"Data": [raw]})
    settings = settings_for(kind, file=str(path), discovered_columns=raw, header_mode="first_row", add_source_file_column=True)
    with pytest.raises(ValueError, match="keine Datenzeilen"):
        getattr(runner, "_" + kind)(step_for(kind, settings))


def mdb_settings(path, **overrides):
    return settings_for("mdb_load", file=str(path), table="Business", add_source_file_column=True,
                        add_source_path_column=True, add_source_table_column=True, **overrides)


def test_mdb_reader_contract_preserves_raw_collisions_and_stable_chunk_aliases(runner, tmp_path):
    path = tmp_path / "source.mdb"
    path.write_bytes(b"reader-boundary-fixture")
    raw = ["ID", "Quelldatei", QUELLDATEI, "_service.quelldatei_2", "_SERVICE.QUELLTABELLE"]
    frame = pd.DataFrame([[index, "business-name", f"business-{index}", "reserved", "business-table"]
                          for index in range(1001)], columns=raw)
    def chunks(*_args, **_kwargs):
        for offset in range(0, len(frame), 500):
            yield frame.iloc[offset:offset + 500].copy()
    step = step_for("mdb_load", mdb_settings(path, discovered_columns=raw))
    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
            patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=chunks):
        ref = runner._mdb_load(step)
    result = drop_internal_provenance(ref.head(1100))
    assert ref.row_count == 1001
    assert result.columns.tolist() == infer_step_schema(step, {}) == [*raw, QUELLDATEI + "_3", QUELLPFAD, QUELLTABELLE + "_2"]
    assert result[QUELLDATEI].tolist() == [f"business-{index}" for index in range(1001)]
    assert result[QUELLDATEI + "_3"].unique().tolist() == [path.name]
    assert result[QUELLTABELLE + "_2"].unique().tolist() == ["Business"]


@pytest.mark.parametrize("empty", [False, True])
def test_mdb_selected_columns_and_empty_tables_reserve_full_discovered_schema(runner, tmp_path, empty):
    path = tmp_path / "source.mdb"
    path.write_bytes(b"reader-boundary-fixture")
    raw = ["ID", QUELLDATEI, "_service.quelltabelle"]
    step = step_for("mdb_load", mdb_settings(path, discovered_columns=raw, selected_columns=["ID"]))
    def chunks(*_args, **kwargs):
        assert kwargs["selected_columns"] == ["ID"]
        if not empty:
            yield pd.DataFrame({"ID": [42]})
    with patch("app.tasks.mdb_runtime.reader1_runtime_safe", return_value=True), \
            patch("app.tasks.mdb_runtime.iter_mdb_worker_chunks", side_effect=chunks):
        ref = runner._mdb_load(step)
    assert ref.row_count == (0 if empty else 1)
    assert visible_columns(ref.columns) == infer_step_schema(step, {}) == ["ID", QUELLDATEI + "_2", QUELLPFAD, QUELLTABELLE + "_2"]
    if not empty:
        assert drop_internal_provenance(ref.head(5)).iloc[0].tolist() == ["42", path.name, str(path), "Business"]
