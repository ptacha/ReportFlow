"""Duplicate ZIP names retain physical identity through every input adapter."""
from __future__ import annotations

import copy
import io
import os
from pathlib import Path
import warnings
import zipfile

import pandas as pd
import pytest

from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.provenance import PROVENANCE_ARCHIVE_MEMBER
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVPFAD, DATEINAME_IM_ARCHIV, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD
from app.task_catalog import STEP_TEMPLATES
from app.xml_sources import read_xml_source
from app.zip_member_identity import select_zip_member, zip_member_name, zip_member_references, zip_member_reference_from_virtual
from app.zip_pdf_source import materialized_pdf_source, virtual_zip_path


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("ZIP identity"), run_id="zip_identity")
    instance.parallel_workers = 1
    try:
        yield instance
    finally:
        instance.close()


def archive_with_duplicates(tmp_path, member, payloads):
    incoming = tmp_path / "incoming"
    incoming.mkdir(exist_ok=True)
    path = incoming / "same.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path, "w") as archive:
            for payload in payloads:
                archive.writestr(member, payload)
    return path


def listing(runner, path, *, path_only=False):
    outcome = runner._zip_content({"type": "zip_content", "output": "members", "inputs": {},
                                   "settings": {"source_directory": str(path.parent), "recursive": False}})
    ref = outcome.value if hasattr(outcome, "value") else outcome
    if path_only:
        ref = runner._store().from_frame(ref.head(20)[[VOLLSTAENDIGER_PFAD]], "path_only")
    runner.values["members"] = ref
    return ref


@pytest.mark.parametrize("path_only", [False, True])
def test_duplicate_csv_payloads_both_reach_merge_and_keep_real_member_metadata(tmp_path, runner, path_only):
    archive = archive_with_duplicates(tmp_path, "docs/same.csv", ["ID;Value\nFIRST;one\n", "ID;Value\nSECOND;two\n"])
    original = archive.read_bytes()
    source = listing(runner, archive, path_only=path_only)
    assert source.row_count == 2
    assert len(set(source.head(10)[VOLLSTAENDIGER_PFAD])) == 2
    if not path_only:
        assert source.head(10)[PFAD_IM_ARCHIV].tolist() == ["docs/same.csv", "docs/same.csv"]
        assert source.head(10)[DATEINAME_IM_ARCHIV].tolist() == ["same.csv", "same.csv"]
    settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
    settings.update(csv_format_mode="manual", encoding="utf-8", delimiter=";", header_mode="each_file")

    result = runner._csv_merge({"type": "csv_merge", "output": "merged", "inputs": {"source": "members"}, "settings": settings})
    result = result.value if hasattr(result, "value") else result

    assert sorted(result.head(10)["ID"].tolist()) == ["FIRST", "SECOND"]
    assert result.head(10)[PROVENANCE_ARCHIVE_MEMBER].tolist() == ["docs/same.csv", "docs/same.csv"]
    assert archive.read_bytes() == original


def workbook_bytes(value):
    workbook = import_openpyxl().Workbook()
    workbook.active.title = "Data"
    workbook.active.append(["ID"])
    workbook.active.append([value])
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


@pytest.mark.parametrize("preview", [False, True])
def test_duplicate_excel_payloads_reach_import_and_preview_individually(tmp_path, runner, preview, monkeypatch):
    archive = archive_with_duplicates(tmp_path, "docs/same.xlsx", [workbook_bytes("FIRST"), workbook_bytes("SECOND")])
    original = archive.read_bytes()
    listing(runner, archive)
    runner.preview_mode = preview
    settings = copy.deepcopy(STEP_TEMPLATES["excel_load"])
    settings.update(sheet="Data", add_source_sheet_column=False)
    references = runner._table_references({"inputs": {"source": "members"}}, {".xlsx"})
    observed = []
    # The public Excel task still accepts one direct file. Exercise its shared
    # ZIP reader branch one reference at a time, without widening that contract.
    for reference in references:
        monkeypatch.setattr(runner, "_table_references", lambda *_args, selected=reference: [selected])
        result = runner._excel_load({"type": "excel_load", "output": "imported", "inputs": {}, "settings": settings})
        observed.extend(result.head(10)["ID"].tolist())
        assert result.head(10)[PROVENANCE_ARCHIVE_MEMBER].tolist() == ["docs/same.xlsx"]
    assert sorted(observed) == ["FIRST", "SECOND"]
    assert archive.read_bytes() == original


def test_duplicate_xml_members_stay_distinct_and_read_their_own_trees(tmp_path, runner):
    archive = archive_with_duplicates(tmp_path, "docs/same.xml", ["<Root><ID>FIRST</ID></Root>", "<Root><ID>SECOND</ID></Root>"])
    listing(runner, archive)
    step = {"type": "xml_read", "output": "xml", "inputs": {"source": "members"},
            "settings": copy.deepcopy(STEP_TEMPLATES["xml_read"])}

    sources = runner._xml_sources(step)

    assert len(sources) == len(set(sources)) == 2
    assert sorted(read_xml_source(source).findtext("ID") for source in sources) == ["FIRST", "SECOND"]
    assert all(source.member == "docs/same.xml" and source.name == "same.xml" for source in sources)
    outcome = runner._xml_read(step)
    assert outcome.value.row_count == 2
    assert outcome.value.head(10)["Root.ID"].tolist() == ["FIRST", "SECOND"]


@pytest.mark.parametrize("path_only", [False, True])
def test_duplicate_pdf_members_materialize_their_own_bytes(tmp_path, runner, path_only):
    payloads = [b"%PDF-1.4\nFIRST\n%%EOF", b"%PDF-1.4\nSECOND\n%%EOF"]
    archive = archive_with_duplicates(tmp_path, "docs/same.pdf", payloads)
    original = archive.read_bytes()
    listing(runner, archive, path_only=path_only)

    sources = runner._pdf_sources({"inputs": {"source": "members"}, "settings": {}})

    assert len(sources) == len(set(sources)) == 2
    observed = []
    temporary_paths = []
    for source in sources:
        assert source.member == "docs/same.pdf" and source.name == "same.pdf"
        with materialized_pdf_source(source) as path:
            observed.append(path.read_bytes())
            temporary_paths.append(path)
    assert observed == payloads
    assert all(not path.exists() for path in temporary_paths)
    assert archive.read_bytes() == original


def test_resolver_rejects_ambiguous_legacy_name_and_stale_member_identity(tmp_path):
    path = archive_with_duplicates(tmp_path, "same.csv", ["FIRST", "SECOND"])
    with zipfile.ZipFile(path) as archive:
        infos = zip_member_references(archive)
        first_info, first_reference = infos[0]
        assert archive.read(select_zip_member(archive, first_reference)) == b"FIRST"
        with pytest.raises(ValueError, match="gleichnamige ZIP-Einträge"):
            select_zip_member(archive, "same.csv")
        wrong_crc = first_info.CRC ^ 1
        stale = f"__ReportFlow_ZIP_Entry_{first_info.header_offset:x}_{wrong_crc:08x}_0__/same.csv"
        with pytest.raises(FileNotFoundError, match="geändert"):
            select_zip_member(archive, stale)
        with pytest.raises(ValueError, match="unterschiedliche Einträge"):
            zip_member_reference_from_virtual(str(path), "different.csv", virtual_zip_path(path, first_reference))


def test_unique_names_and_real_selector_shaped_names_are_preserved(tmp_path):
    path = tmp_path / "normal.zip"
    natural_name = "__ReportFlow_ZIP_Entry_0_00000000_0__/real.csv"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("normal.csv", "NORMAL")
        archive.writestr(natural_name, "REAL")
    with zipfile.ZipFile(path) as archive:
        references = zip_member_references(archive)
        assert references[0][1] == "normal.csv"
        escaped = references[1][1]
        assert escaped != natural_name
        assert zip_member_name(escaped) == natural_name
        assert archive.read(select_zip_member(archive, escaped)) == b"REAL"
        assert zip_member_reference_from_virtual(str(path), natural_name, virtual_zip_path(path, escaped)) == escaped
        with pytest.raises(FileNotFoundError, match="geändert"):
            select_zip_member(archive, natural_name)


def test_generated_selectors_cannot_collide_with_literal_entries_in_the_same_archive(tmp_path):
    path = archive_with_duplicates(tmp_path, "same.csv", ["FIRST", "SECOND"])
    with zipfile.ZipFile(path, "a") as archive:
        first = archive.infolist()[0]
        literal_collision = f"__ReportFlow_ZIP_Entry_{first.header_offset:x}_{first.CRC:08x}_0__/same.csv"
        archive.writestr(literal_collision, "LITERAL")
    with zipfile.ZipFile(path) as archive:
        references = zip_member_references(archive)
        assert len({reference for _info, reference in references}) == 3
        assert references[0][1] != literal_collision
        assert references[2][1] != literal_collision
        assert [archive.read(select_zip_member(archive, reference)) for _info, reference in references] == [
            b"FIRST", b"SECOND", b"LITERAL",
        ]
        assert zip_member_name(references[2][1]) == literal_collision


@pytest.mark.parametrize("task_type,extension,payload", [
    ("zip_content", ".zip", None), ("csv_merge", ".csv", "ID\nSIBLING\n"),
    ("xml_read", ".xml", "<Root><ID>SIBLING</ID></Root>"),
])
def test_unreadable_subfolder_warns_and_keeps_accessible_siblings(tmp_path, runner, monkeypatch, task_type, extension, payload):
    source = tmp_path / "source"
    blocked = source / "blocked"
    sibling = source / "readable"
    blocked.mkdir(parents=True)
    sibling.mkdir()
    if task_type == "zip_content":
        with zipfile.ZipFile(sibling / "good.zip", "w") as archive:
            archive.writestr("inside.txt", "SIBLING")
    else:
        (sibling / f"good{extension}").write_text(payload, encoding="utf-8")
    original_scandir = os.scandir

    def denied(path):
        if Path(path) == blocked:
            raise PermissionError(13, "simulated access denied", str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    settings = copy.deepcopy(STEP_TEMPLATES[task_type])
    settings.update(source_directory=str(source), recursive=True)
    if task_type == "csv_merge":
        settings.update(csv_format_mode="manual", encoding="utf-8")
    result = getattr(runner, f"_{task_type}")({"type": task_type, "output": "result", "inputs": {}, "settings": settings})
    result = result.value if hasattr(result, "value") else result

    assert result.row_count == 1
    assert any(str(blocked) in warning and "übersprungen" in warning for warning in runner.warnings)
