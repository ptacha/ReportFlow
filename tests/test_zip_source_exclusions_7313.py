"""ZIP source exclusions prune folders and files before opening archives."""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from app.core.execution import StepOutcome
from app.disk_table import DiskTableRef
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.source_exclusions import EXCLUDED_SCHEMA
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVNAME, ARCHIVPFAD, PFAD_IM_ARCHIV, VOLLSTAENDIGER_PFAD, ZIP_CONTENT_SCHEMA


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths, {
        "id": "zip_exclusions", "name": "ZIP exclusions", "steps": [], "options": {},
    }, run_id="zip_exclusions_run")
    # Keep ordering deterministic while retaining every archive and member.
    instance.preview_mode = True
    instance.full_file_references = True
    yield instance
    instance.close()


def write_zip(path, *members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for member in members or ("inside.txt",):
            archive.writestr(member, "fixture content")
    return path


def rules(*entries):
    return [{"type": kind, "path": str(path)} for kind, path in entries]


def step(source, exclusions=(), *, recursive=True, report=True, inputs=None):
    return {"output": "members", "inputs": inputs or {}, "settings": {
        "source_directory": str(source), "recursive": recursive,
        "include_hidden_files": False,
        "excluded_paths": list(exclusions), "excluded_output": "omitted" if report else "",
    }}


def frames(runner, outcome):
    assert isinstance(outcome, StepOutcome)
    assert set(outcome.extras) == {"omitted"}
    main = runner._store().head(outcome.value, 100)
    excluded = runner._store().head(outcome.extras["omitted"], 100)
    assert list(main.columns) == list(ZIP_CONTENT_SCHEMA)
    assert list(excluded.columns) == list(EXCLUDED_SCHEMA)
    return main, excluded


def observe_archive_opens(monkeypatch):
    opened = []
    original = zipfile.ZipFile

    def open_archive(path, *args, **kwargs):
        opened.append(Path(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(zipfile, "ZipFile", open_archive)
    return opened


def guard_directory_enumeration(monkeypatch, blocked):
    """Fail even if an excluded directory is scanned but its files are ignored."""
    original = os.scandir
    blocked = set(blocked)

    def scan(path):
        assert Path(path) not in blocked, "An excluded directory was enumerated"
        return original(path)

    monkeypatch.setattr(os, "scandir", scan)


def test_zip_scan_prunes_folder_and_exact_file_before_open_or_registration(tmp_path, runner, monkeypatch):
    source = tmp_path / "source"
    excluded_dir = source / "Archiv"
    (excluded_dir / "deep").mkdir(parents=True)
    (excluded_dir / "broken.zip").write_bytes(b"not a ZIP")
    (excluded_dir / "deep/broken.zip").write_bytes(b"not a ZIP")
    excluded_file = source / "skip.zip"
    excluded_file.write_bytes(b"not a ZIP")
    sibling = write_zip(source / "Archiv2026/keep.zip", "nested/a.xml")
    similar = write_zip(source / "skip.zip.more.zip", "b.csv")
    upper = write_zip(source / "UPPER.ZIP", "c.pdf")
    irrelevant = source / "not_an_archive.txt"
    irrelevant.write_bytes(b"also not a ZIP")
    opened = observe_archive_opens(monkeypatch)
    guard_directory_enumeration(monkeypatch, {excluded_dir, excluded_dir / "deep"})
    registered = []
    original_register = runner._register_source_file

    def register(path):
        registered.append(Path(path))
        assert Path(path) not in {excluded_file, excluded_dir / "broken.zip"}
        return original_register(path)

    monkeypatch.setattr(runner, "_register_source_file", register)
    main, excluded = frames(runner, runner._zip_content(step(source, rules(
        ("folder", excluded_dir), ("file", excluded_file), ("file", irrelevant),
    ))))
    assert set(main[ARCHIVNAME]) == {sibling.name, similar.name, upper.name}
    assert set(opened) == set(registered) == {sibling, similar, upper}
    assert set(excluded["_Service.Pfad"]) == {str(excluded_dir), str(excluded_file)}
    assert set(excluded["_Service.Typ"]) == {"Ordner", "Datei"}
    assert not any("broken.zip" in path for path in excluded["_Service.Pfad"])
    assert runner.warnings == []


@pytest.mark.parametrize("recursive", [False, True])
def test_excluded_root_is_not_probed_or_enumerated_and_has_stable_empty_schema(
    tmp_path, runner, monkeypatch, recursive,
):
    source = tmp_path / "excluded_source"
    # Excluded roots may be offline or gone; no stat/read request is necessary.
    original_stat = Path.stat

    def stat(path, *args, **kwargs):
        assert path != source, "Excluded root was probed"
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    guard_directory_enumeration(monkeypatch, {source})
    opened = observe_archive_opens(monkeypatch)
    main, excluded = frames(runner, runner._zip_content(step(
        source, rules(("folder", source)), recursive=recursive,
    )))
    assert main.empty and opened == []
    assert excluded.to_dict("records") == [{
        "_Service.Typ": "Ordner", "_Service.Pfad": str(source), "_Service.Ausschlussgrund": "Ordner ausgeschlossen",
    }]


@pytest.mark.parametrize("recursive", [False, True])
def test_recursion_and_automatic_hidden_archives_survive_exclusions(tmp_path, runner, recursive):
    source = tmp_path / "source"
    visible = write_zip(source / "root.zip")
    hidden = write_zip(source / ".hidden.zip", ".private/.hidden.xml")
    nested = write_zip(source / ".private/nested.zip", "nested.xml")
    skip = write_zip(source / "skip.zip")
    main, excluded = frames(runner, runner._zip_content(step(
        source, rules(("file", skip)), recursive=recursive,
    )))
    expected = {visible.name, hidden.name, nested.name} if recursive else {visible.name, hidden.name}
    assert set(main[ARCHIVNAME]) == expected
    assert ".private/.hidden.xml" in set(main[PFAD_IM_ARCHIV])
    assert excluded["_Service.Pfad"].tolist() == [str(skip)]


def test_file_rule_does_not_prune_a_directory_or_its_archives(tmp_path, runner):
    source = tmp_path / "source"
    folder = source / "archive_folder"
    archive = write_zip(folder / "included.zip")
    main, excluded = frames(runner, runner._zip_content(step(source, rules(("file", folder)))))
    assert main[ARCHIVNAME].tolist() == [archive.name]
    assert excluded.empty


@pytest.mark.parametrize("kind", ["dataframe", "disk", "list", "tuple"])
def test_prior_path_inputs_apply_outer_archive_exclusions_before_registration(
    tmp_path, runner, monkeypatch, kind,
):
    source = tmp_path / "source"
    good = write_zip(source / "included.zip")
    omitted_dir = source / "excluded"
    omitted_dir.mkdir()
    broken = omitted_dir / "unreadable.zip"
    broken.write_bytes(b"corrupt archive that must not be opened")
    deleted = source / "deleted.zip"
    values = [str(broken), str(deleted), str(good)]
    value = pd.DataFrame({VOLLSTAENDIGER_PFAD: values})
    if kind == "disk":
        value = runner._persist_tabular_value(value, "input_paths")
    elif kind == "list":
        value = values
    elif kind == "tuple":
        value = tuple(values)
    runner.values["paths"] = value
    opened = observe_archive_opens(monkeypatch)
    main, excluded = frames(runner, runner._zip_content(step(
        tmp_path / "unused_missing_source", rules(("folder", omitted_dir), ("file", deleted)),
        inputs={"source": "paths"},
    )))
    assert main[ARCHIVNAME].tolist() == [good.name]
    assert opened == [good]
    assert set(runner.source_fingerprints) == {good}
    assert set(excluded["_Service.Pfad"]) == {str(broken), str(deleted)}
    assert set(excluded["_Service.Typ"]) == {"Datei"}


@pytest.mark.parametrize("archive_column", [ARCHIVPFAD, "Archivpfad"])
def test_automatic_zip_input_prefers_archive_column(tmp_path, runner, monkeypatch, archive_column):
    archive = write_zip(tmp_path / "source.zip", "a.txt", "b.txt")
    other = write_zip(tmp_path / "different.zip", "other.txt")
    paths = pd.DataFrame({
        archive_column: [str(archive), str(archive)],
        VOLLSTAENDIGER_PFAD: [str(other), str(other)],
    })
    runner.values["paths"] = runner._persist_tabular_value(paths, "input_paths")
    opened = observe_archive_opens(monkeypatch)

    main, _ = frames(runner, runner._zip_content(step("", inputs={"source": "paths"})))

    assert main[PFAD_IM_ARCHIV].tolist() == ["a.txt", "b.txt"]
    assert opened == [archive]


def test_explicit_zip_input_skips_blank_non_zip_and_repeated_paths_in_preview(tmp_path, runner, monkeypatch):
    first = write_zip(tmp_path / "a.ZIP")
    second = write_zip(tmp_path / "b.zip")
    third = write_zip(tmp_path / "c.zip")
    excluded = tmp_path / "excluded.zip"
    column = "  ZIP-Datei  "
    paths = [
        None, "", "  ", str(tmp_path / "ignored.pdf"), str(excluded), str(excluded),
        str(first), first.name, str(first), str(second), str(third),
    ]
    runner.values["paths"] = pd.DataFrame({column: paths, ARCHIVPFAD: [str(third)] * len(paths)})
    runner.full_file_references = False
    runner.preview_file_limit = 2
    runner.preview_row_limit = 100
    config = step(tmp_path / "unused_folder", rules(("file", excluded)), inputs={"source": "paths"})
    config["settings"]["path_column"] = column
    opened = observe_archive_opens(monkeypatch)

    main, omitted = frames(runner, runner._zip_content(config))

    assert main[ARCHIVNAME].tolist() == [first.name, second.name]
    assert opened == [first, second]
    assert omitted["_Service.Pfad"].tolist() == [str(excluded)]


def test_missing_explicit_zip_input_column_does_not_fall_back(tmp_path, runner, monkeypatch):
    archive = write_zip(tmp_path / "source.zip")
    runner.values["paths"] = pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(archive)]})
    config = step("", inputs={"source": "paths"})
    config["settings"]["path_column"] = "Fehlende Spalte"
    opened = observe_archive_opens(monkeypatch)

    with pytest.raises(ValueError, match='Pfadspalte "Fehlende Spalte" fehlt'):
        runner._zip_content(config)

    assert opened == []


@pytest.mark.parametrize("kind", [str, Path])
def test_single_excluded_archive_input_never_checks_file_existence(tmp_path, runner, monkeypatch, kind):
    missing = tmp_path / "offline/skip.zip"
    runner.values["path"] = kind(missing)
    opened = observe_archive_opens(monkeypatch)
    main, excluded = frames(runner, runner._zip_content(step(
        tmp_path / "unused", rules(("file", missing)), inputs={"source": "path"},
    )))
    assert main.empty and opened == [] and runner.source_fingerprints == {}
    assert excluded["_Service.Pfad"].tolist() == [str(missing)]


def test_exclusions_do_not_consume_preview_archive_limit(tmp_path, runner):
    source = tmp_path / "source"
    excluded = write_zip(source / "first.zip")
    included = write_zip(source / "second.zip")
    runner.full_file_references = False
    runner.preview_file_limit = 1
    runner.preview_row_limit = 100
    runner.values["paths"] = pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(excluded), str(included)]})
    main, omitted = frames(runner, runner._zip_content(step(
        source, rules(("file", excluded)), inputs={"source": "paths"},
    )))
    assert main[ARCHIVNAME].tolist() == [included.name]
    assert omitted["_Service.Pfad"].tolist() == [str(excluded)]


def test_report_is_optional_and_empty_enabled_report_has_stable_columns(tmp_path, runner):
    source = tmp_path / "source"
    archive = write_zip(source / "one.zip")
    result = runner._zip_content(step(source, rules(("file", archive)), report=False))
    assert isinstance(result, DiskTableRef)
    assert result.row_count == 0
    assert list(result.columns) == list(ZIP_CONTENT_SCHEMA)
    main, excluded = frames(runner, runner._zip_content(step(source)))
    assert main[ARCHIVNAME].tolist() == [archive.name]
    assert excluded.empty


def test_rules_apply_to_outer_archives_without_filtering_member_paths(tmp_path, runner):
    source = tmp_path / "source"
    archive = write_zip(source / "included.zip", "omit/inside.txt", "inside.txt")
    main, excluded = frames(runner, runner._zip_content(step(source, rules(
        ("folder", source / "omit"), ("file", source / "inside.txt"),
    ))))
    assert set(main[PFAD_IM_ARCHIV]) == {"omit/inside.txt", "inside.txt"}
    assert set(main[ARCHIVNAME]) == {archive.name}
    assert excluded.empty


def test_shared_windows_case_normalization_also_applies_to_zip_sources(tmp_path, runner, monkeypatch):
    from app import source_exclusions

    source = tmp_path / "source"
    skipped = write_zip(source / "MixedCase.zip")
    included = write_zip(source / "included.zip")
    # Emulate Windows' case-insensitive path comparison without changing os.name.
    monkeypatch.setattr(source_exclusions.os.path, "normcase", lambda value: str(value).casefold())
    main, excluded = frames(runner, runner._zip_content(step(source, rules(
        ("file", Path(str(skipped).swapcase())),
    ))))
    assert main[ARCHIVNAME].tolist() == [included.name]
    assert excluded["_Service.Pfad"].tolist() == [str(skipped)]


def test_unexcluded_corrupt_zip_still_warns_and_other_archives_are_read(tmp_path, runner):
    source = tmp_path / "source"
    good = write_zip(source / "good.zip")
    corrupt = source / "corrupt.zip"
    corrupt.write_bytes(b"not a ZIP")
    main, excluded = frames(runner, runner._zip_content(step(source)))
    assert main[ARCHIVNAME].tolist() == [good.name]
    assert excluded.empty
    assert any("Beschädigtes ZIP-Archiv" in warning and corrupt.name in warning for warning in runner.warnings)
