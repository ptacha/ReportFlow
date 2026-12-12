"""Hidden files are automatic list members; their metadata remains filterable."""
from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVNAME, DATEINAME, DATEINAME_IM_ARCHIV, DATEI_VERSTECKT, VOLLSTAENDIGER_PFAD


@pytest.fixture
def runner(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    instance = ScenarioRunner(
        ScenarioRepository(paths), paths,
        {"id": "hidden", "name": "Hidden", "steps": [], "options": {}}, run_id="hidden_test",
    )
    try:
        yield instance
    finally:
        instance.close()


@pytest.mark.parametrize("recursive", [False, True])
@pytest.mark.parametrize("windows_attributes", [False, True])
def test_file_list_always_includes_hidden_and_preserves_metadata(
    tmp_path: Path, runner, monkeypatch, recursive: bool, windows_attributes: bool,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    prefix = "" if windows_attributes else "."
    hidden_file = source / f"{prefix}hidden.pdf"
    hidden_folder = source / f"{prefix}private"
    hidden_folder.mkdir()
    hidden_child = hidden_folder / "nested.pdf"
    for path in (source / "normal.pdf", hidden_file, hidden_child):
        path.touch()

    if windows_attributes:
        original_stat = Path.stat

        def stat_with_hidden_attribute(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            fields = {name: getattr(result, name) for name in dir(result) if name.startswith("st_")}
            fields["st_file_attributes"] = 0x2 if path in {hidden_file, hidden_folder} else 0
            return SimpleNamespace(**fields)

        monkeypatch.setattr(Path, "stat", stat_with_hidden_attribute)

    ref = runner._file_list({"output": "files", "settings": {
        "source_directory": str(source), "recursive": recursive,
        "include_extensions": ["pdf"], "include_hidden_files": False,
    }})
    rows = runner._store().head(ref, 20)
    flags = {row[DATEINAME]: bool(row[DATEI_VERSTECKT]) for row in rows.to_dict("records")}
    expected = {"normal.pdf": False, hidden_file.name: True}
    if recursive:
        expected["nested.pdf"] = True
    assert flags == expected


def test_hidden_file_listing_still_respects_extensions_and_explicit_exclusions(tmp_path: Path, runner) -> None:
    source = tmp_path / "source"
    hidden_folder = source / ".private"
    hidden_folder.mkdir(parents=True)
    skipped_folder = source / ".skip"
    skipped_folder.mkdir()
    for path in (
        hidden_folder / "included.pdf", hidden_folder / "excluded.pdf", hidden_folder / "filtered.txt",
        skipped_folder / "nested.pdf", source / ".hidden.csv",
    ):
        path.touch()
    ref = runner._file_list({"output": "files", "settings": {
        "source_directory": str(source), "recursive": True, "include_hidden_files": False,
        "include_extensions": ["pdf", "csv"], "exclude_extensions": ["csv"],
        "excluded_paths": [
            {"type": "file", "path": str(hidden_folder / "excluded.pdf")},
            {"type": "folder", "path": str(skipped_folder)},
        ],
    }})
    rows = runner._store().head(ref, 20)
    assert rows[DATEINAME].tolist() == ["included.pdf"]
    assert bool(rows.iloc[0][DATEI_VERSTECKT]) is True


def _write_zip(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(".private/.hidden.xml", "<test/>")


@pytest.mark.parametrize("recursive", [False, True])
def test_zip_listing_always_includes_hidden_archives_and_members(tmp_path: Path, runner, recursive: bool) -> None:
    source = tmp_path / "source"
    root_zip = source / ".hidden.zip"
    nested_zip = source / ".private" / "nested.zip"
    _write_zip(root_zip)
    _write_zip(nested_zip)
    ref = runner._zip_content({"output": "members", "settings": {
        "source_directory": str(source), "recursive": recursive, "include_hidden_files": False,
    }})
    rows = runner._store().head(ref, 20)
    assert set(rows[ARCHIVNAME]) == ({root_zip.name, nested_zip.name} if recursive else {root_zip.name})
    assert set(rows[DATEINAME_IM_ARCHIV]) == {".hidden.xml"}


def test_zip_hidden_archive_input_list_is_preserved(tmp_path: Path, runner) -> None:
    archive_path = tmp_path / ".private" / ".hidden.zip"
    _write_zip(archive_path)
    runner.values["files"] = pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(archive_path)]})
    ref = runner._zip_content({
        "inputs": {"source": "files"}, "output": "members",
        "settings": {"source_directory": str(tmp_path / "nonexistent"), "include_hidden_files": False},
    })
    assert runner._store().head(ref, 20)[ARCHIVNAME].tolist() == [archive_path.name]


def test_shared_folder_reader_keeps_hidden_setting_for_other_task_types(tmp_path: Path, runner) -> None:
    source = tmp_path / "source"
    hidden_folder = source / ".private"
    hidden_folder.mkdir(parents=True)
    (source / "normal.xml").write_text("<test/>")
    (source / ".hidden.xml").write_text("<test/>")
    (hidden_folder / "nested.xml").write_text("<test/>")
    step = {"settings": {
        "source_directory": str(source), "recursive": True, "include_hidden_files": False,
    }}
    assert [path.name for path in runner._paths_from_input_or_settings(step, {".xml"})] == ["normal.xml"]
