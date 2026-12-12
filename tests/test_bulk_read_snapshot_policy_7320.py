"""Completed XML/ZIP/PDF results need no further access to their originals."""
from __future__ import annotations

from pathlib import Path
import zipfile

import pytest
from pypdf import PdfWriter

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME_IM_ARCHIV, PDF_TITEL, SEITENANZAHL


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    value = ScenarioRunner(repository, paths, repository.create_scenario("Read input snapshot"), run_id="snapshot")
    value.parallel_workers = 1
    value.chunk_size = 4096
    try:
        yield value
    finally:
        value.close()


def write(path, kind, value):
    if kind == "xml":
        path.write_text(f"<Root><Id>{value:06}</Id><Value>5,0</Value></Root>", encoding="utf-8")
    elif kind == "zip":
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(f"{value:06}.csv", "ID;Value\n000001;5,0\n")
    else:
        writer = PdfWriter()
        for _ in range(value % 3 + 1):
            writer.add_blank_page(width=72, height=72)
        writer.add_metadata({"/Title": f"{value:06}"})
        with path.open("wb") as stream:
            writer.write(stream)


def execute(runner, folder, kind, output):
    settings = {"source_directory": str(folder), "recursive": False}
    if kind == "xml":
        settings.update(structure_mode="strict", multiple_mode="separate", prefix_to_remove="Root")
        outcome = runner._xml_read({"type": "xml_read", "output": output, "settings": settings})
    elif kind == "zip":
        outcome = runner._zip_content({"type": "zip_content", "output": output, "settings": settings})
    else:
        settings["pdf_analysis_depth"] = 1
        outcome = runner._pdf_page_count({"type": "pdf_page_count", "output": output, "settings": settings})
    return outcome.value if hasattr(outcome, "value") else outcome


@pytest.mark.parametrize("kind", ["xml", "zip", "pdf"])
@pytest.mark.parametrize("action", ["replace", "delete"])
def test_128_read_inputs_have_no_postread_metadata_or_content_pass(tmp_path, runner, monkeypatch, kind, action):
    folder = tmp_path / "incoming"
    folder.mkdir()
    originals = [folder / f"{index:04}.{kind}" for index in range(128)]
    for index, path in enumerate(originals):
        write(path, kind, index)
    original_paths = set(originals)
    after_read = False
    source_stat, source_open = Path.stat, Path.open
    append_frame = runner._store().append_frame

    def append(*args, **kwargs):
        nonlocal after_read
        append_frame(*args, **kwargs)
        if not after_read:
            for path in originals:
                if action == "delete":
                    path.unlink()
                else:
                    path.write_bytes(b"original replaced after all requested data was read")
            after_read = True

    def stat(path, *args, **kwargs):
        if after_read and path in original_paths:
            pytest.fail(f"Redundant post-read source metadata access: {path}")
        return source_stat(path, *args, **kwargs)

    def opened(path, *args, **kwargs):
        if after_read and path in original_paths:
            pytest.fail(f"Redundant post-read source content access: {path}")
        return source_open(path, *args, **kwargs)

    def postcheck():
        pytest.fail("A completed data import must not invoke a source re-verification pass")

    monkeypatch.setattr(runner._store(), "append_frame", append)
    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", opened)
    monkeypatch.setattr(runner, "_assert_sources_unchanged", postcheck, raising=False)
    result = execute(runner, folder, kind, "snapshot")
    assert after_read and result.row_count == 128
    frame = result.head(129)
    if kind == "xml":
        assert frame["Id"].tolist() == [f"{i:06}" for i in range(128)]
        assert frame["Value"].tolist() == ["5,0"] * 128
        assert set(result.logical_types.values()) == {"text"}
    elif kind == "zip":
        assert frame[DATEINAME_IM_ARCHIV].tolist() == [f"{i:06}.csv" for i in range(128)]
    else:
        assert frame[PDF_TITEL].tolist() == [f"{i:06}" for i in range(128)]
        assert frame[SEITENANZAHL].tolist() == [i % 3 + 1 for i in range(128)]
        assert result.logical_types[SEITENANZAHL] == "integer"
    assert len(runner.source_fingerprints) == 128
    with pytest.raises(PermissionError, match="Quelldatei"):
        runner._assert_output_is_not_source(originals[0])


@pytest.mark.parametrize("kind", ["xml", "zip", "pdf"])
def test_a_new_explicit_read_uses_the_current_file_not_an_old_snapshot(tmp_path, runner, kind):
    folder = tmp_path / "incoming"
    folder.mkdir()
    path = folder / f"input.{kind}"
    write(path, kind, 0)
    first = execute(runner, folder, kind, "first")
    write(path, kind, 2)
    second = execute(runner, folder, kind, "second")
    assert first.row_count == second.row_count == 1
    if kind == "xml":
        assert first.head(1)["Id"].tolist() == ["000000"]
        assert second.head(1)["Id"].tolist() == ["000002"]
    elif kind == "zip":
        assert first.head(1)[DATEINAME_IM_ARCHIV].tolist() == ["000000.csv"]
        assert second.head(1)[DATEINAME_IM_ARCHIV].tolist() == ["000002.csv"]
    else:
        assert first.head(1)[SEITENANZAHL].tolist() == [1]
        assert second.head(1)[SEITENANZAHL].tolist() == [3]
