"""A manual CSV sample may end mid-character without changing strict file decoding."""
from __future__ import annotations

import copy

import pytest

from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
import app.tasks.csv_profile_runtime as profiles


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios",
                     tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    result = ScenarioRunner(repository, paths, repository.create_scenario("CSV sample boundary"),
                            run_id="csv_sample_boundary")
    try:
        yield result
    finally:
        result.close()


def read(runner, source, kind="csv_load", encoding="utf-8", *, legacy=False):
    settings = copy.deepcopy(STEP_TEMPLATES[kind])
    settings.update(csv_format_mode="manual", delimiter=";", encoding=encoding,
                    header_mode="each_file", discovered_columns=["I", "Text"])
    if legacy:
        settings.pop("csv_format_mode")
    if kind == "csv_merge":
        settings.update(source_directory=str(source.parent), recursive=False)
        method = runner._csv_merge
    else:
        settings["file"] = str(source)
        method = runner._csv_load
    return method({"inputs": {}, "output": "loaded", "settings": settings})


@pytest.mark.parametrize("kind", ["csv_load", "csv_merge"])
@pytest.mark.parametrize("legacy", [False, True])
def test_large_valid_utf8_is_not_rejected_or_redecoded_at_sample_boundary(
    runner, tmp_path, kind, legacy
):
    source = tmp_path / "valid.csv"
    payload = ("I;Text\n" + "1;Ж\n" * 60000).encode("utf-8")
    assert len(payload) == 300007
    # This is the original audit case: the old fixed four-byte trim ended
    # after the first byte of a complete UTF-8 character in the actual file.
    with pytest.raises(UnicodeDecodeError):
        payload[:profiles.CSV_AUTO_SAMPLE_BYTES - 4].decode("utf-8")
    source.write_bytes(payload)

    result = read(runner, source, kind, legacy=legacy)

    assert result.row_count == 60000
    observed = drop_internal_provenance(result.head(60001))
    assert observed["I"].tolist() == ["1"] * 60000
    assert observed["Text"].tolist() == ["Ж"] * 60000
    assert source.read_bytes() == payload


@pytest.mark.parametrize("encoding,limit", [("utf-8-sig", 63), ("utf-16", 61)])
def test_manual_incremental_sample_handles_utf8_bom_and_utf16_surrogate_tail(
    runner, tmp_path, monkeypatch, encoding, limit
):
    payload = ("I;Text\n" + "1;😀\n" * 30).encode(encoding)
    # Both cases really split a multibyte character, not just a CSV record.
    with pytest.raises(UnicodeDecodeError):
        payload[:limit].decode(encoding)
    monkeypatch.setattr(profiles, "CSV_AUTO_SAMPLE_BYTES", limit)
    source = tmp_path / "unicode.csv"
    source.write_bytes(payload)

    result = read(runner, source, encoding=encoding)

    assert result.row_count == 30
    assert result.head(31)["Text"].tolist() == ["😀"] * 30
    assert source.read_bytes() == payload


@pytest.mark.parametrize("payload,limit", [
    (b"I;Text\n1;bad\xffvalue\n" + b"2;ok\n" * 30, 64),
    (b"I;Text\n" + b"2;ok\n" * 30 + b"3;\xd0", 64),
    (b"I;Text\n1;\xd0", 64),
])
def test_manual_invalid_utf8_is_rejected_in_sample_or_full_file(
    runner, tmp_path, monkeypatch, payload, limit
):
    monkeypatch.setattr(profiles, "CSV_AUTO_SAMPLE_BYTES", limit)
    source = tmp_path / "invalid.csv"
    source.write_bytes(payload)

    with pytest.raises(UnicodeDecodeError):
        read(runner, source)

    assert source.read_bytes() == payload
