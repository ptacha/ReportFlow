"""One CSV source handle supplies both format sampling and every parsed byte."""
from __future__ import annotations

import codecs
from contextlib import contextmanager
import io

import pandas as pd
import pytest

from app.core.execution import ScenarioCancelled
from app.paths import AppPaths
from app.provenance import PROVENANCE_SOURCE_FILE, PROVENANCE_SOURCE_ROW, drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
import app.tasks.csv_profile_runtime as profiles


class ReadOnceBinary(io.BytesIO):
    def __init__(self, payload):
        super().__init__(payload)
        self.bytes_read = 0
        self.read_sizes = []
        self.source_close_calls = 0

    def read(self, size=-1):
        self.read_sizes.append(size)
        result = super().read(size)
        self.bytes_read += len(result)
        return result

    def seek(self, *args, **kwargs):
        pytest.fail("CSV streaming must never seek its network source")

    def close(self):
        if not self.closed:
            self.source_close_calls += 1
        super().close()


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    repository = ScenarioRepository(paths)
    instance = ScenarioRunner(repository, paths, repository.create_scenario("Single-pass reader"),
                              run_id="single_pass_reader")
    instance.chunk_size = 2
    try:
        yield instance
    finally:
        instance.close()


def settings(**extra):
    return {"csv_format_mode": "manual", "encoding": "utf-8", "delimiter": ";",
            "quote_character": '"', "header_mode": "each_file", "column_structure_mode": "strict", **extra}


def source(runner, monkeypatch, payload):
    handles = []

    @contextmanager
    def opened(reference):
        handle = ReadOnceBinary(payload)
        handles.append(handle)
        try:
            yield handle, "sample.csv", "sample.csv"
        finally:
            handle.close()

    monkeypatch.setattr(runner, "_open_csv_reference_binary", opened)
    return handles


def consume(runner, configuration, **arguments):
    with runner._stream_csv_reference_chunks({"kind": "file", "path": "sample.csv"}, configuration,
                                            arguments.pop("index", 0), **arguments) as item:
        chunks, name, path, columns, raw_columns = item
        frames = list(chunks)
        return frames, list(columns), list(raw_columns), name, path


@pytest.mark.parametrize("mode", ["manual", "automatic"])
@pytest.mark.parametrize("encoding,bom", [
    ("utf-8", b""), ("utf-8", codecs.BOM_UTF8),
    ("utf-16-le", codecs.BOM_UTF16_LE), ("utf-16-be", codecs.BOM_UTF16_BE),
])
def test_same_nonseekable_handle_replays_header_bom_and_unicode_once(runner, monkeypatch, mode, encoding, bom):
    text = 'ID;Text\r\n001;"Grüße; Москва 😀"\r\n002;"mehr\r\nZeilen"\r\n'
    payload = bom + text.encode(encoding)
    handles = source(runner, monkeypatch, payload)
    frames, columns, raw, name, path = consume(runner, settings(csv_format_mode=mode, encoding=encoding))
    frame = pd.concat(frames, ignore_index=True)
    assert drop_internal_provenance(frame).to_dict("records") == [
        {"ID": "001", "Text": "Grüße; Москва 😀"}, {"ID": "002", "Text": "mehr\r\nZeilen"},
    ]
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2, 3]
    assert columns == raw == ["ID", "Text"]
    assert name == path == "sample.csv"
    assert len(handles) == 1 and handles[0].bytes_read == len(payload)
    assert handles[0].closed and handles[0].source_close_calls == 1


@pytest.mark.parametrize("mode", ["manual", "automatic"])
def test_large_source_reads_prefix_and_remainder_exactly_once(runner, monkeypatch, mode):
    payload = ("ID;Text\n" + "0001;Grüße\n" * 26000).encode("utf-8")
    assert len(payload) > profiles.CSV_AUTO_SAMPLE_BYTES + 1
    runner.chunk_size = 5000
    handles = source(runner, monkeypatch, payload)
    frames, _, raw, _, _ = consume(runner, settings(csv_format_mode=mode))
    assert sum(len(frame) for frame in frames) == 26000
    assert all((frame["ID"] == "0001").all() for frame in frames)
    assert raw == ["ID", "Text"]
    assert len(handles) == 1
    assert handles[0].read_sizes[0] == profiles.CSV_AUTO_SAMPLE_BYTES + 1
    assert handles[0].bytes_read == len(payload)


def test_early_row_limit_closes_handle_without_consuming_remainder(runner, monkeypatch):
    payload = b"ID;Text\n" + b"0001;value\n" * 40000
    handles = source(runner, monkeypatch, payload)
    frames, _, _, _, _ = consume(runner, settings(), row_limit=1)
    assert sum(len(frame) for frame in frames) == 1
    assert frames[0]["ID"].tolist() == ["0001"]
    assert handles[0].bytes_read == profiles.CSV_AUTO_SAMPLE_BYTES + 1 < len(payload)
    assert handles[0].closed and handles[0].source_close_calls == 1


def test_context_exit_closes_a_partially_consumed_generator(runner, monkeypatch):
    payload = b"ID;Text\n" + b"0001;value\n" * 40000
    handles = source(runner, monkeypatch, payload)
    with runner._stream_csv_reference_chunks({"kind": "file", "path": "sample.csv"}, settings(), 0) as item:
        chunks = item[0]
        assert len(next(chunks)) == 2
    assert handles[0].closed
    assert list(chunks) == []
    assert handles[0].bytes_read < len(payload)


@pytest.mark.parametrize("header_mode", ["each_file", "first_file"])
def test_header_only_source_and_later_source_both_use_their_own_header(runner, monkeypatch, header_mode):
    source(runner, monkeypatch, b"Code;Text\n")
    frames, columns, raw, _, _ = consume(runner, settings(header_mode=header_mode))
    assert frames == []
    assert columns == raw == ["Code", "Text"]
    handles = source(runner, monkeypatch, b"Code;Text\n001;first\n002;second\n")
    frames, columns, raw, _, _ = consume(runner, settings(header_mode=header_mode),
                                       index=1, common_columns=raw)
    assert pd.concat(frames, ignore_index=True)["Code"].tolist() == ["001", "002"]
    assert columns == raw == ["Code", "Text"]
    assert len(handles) == 1 and handles[0].closed


@pytest.mark.parametrize("index", [0, 1, 7])
@pytest.mark.parametrize("structure_mode", ["strict", "flexible"])
@pytest.mark.parametrize("header_mode", ["each_file", "first_file"])
def test_header_mode_reads_each_source_header_independently_of_position(
    runner, monkeypatch, index, structure_mode, header_mode,
):
    handles = source(runner, monkeypatch, b"Code;Text\n0002;6.0\n0003;5,0\n")
    frames, columns, raw, _, _ = consume(
        runner, settings(header_mode=header_mode, column_structure_mode=structure_mode),
        index=index, common_columns=["Code", "Text"],
    )
    frame = pd.concat(frames, ignore_index=True)
    assert columns == raw == ["Code", "Text"]
    assert drop_internal_provenance(frame).values.tolist() == [["0002", "6.0"], ["0003", "5,0"]]
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [2, 3]
    assert len(handles) == 1 and handles[0].source_close_calls == 1


@pytest.mark.parametrize("index", [0, 1, 7])
@pytest.mark.parametrize("structure_mode", ["strict", "flexible"])
@pytest.mark.parametrize("custom_columns", [[], ["Code", "Text"]])
def test_without_header_retains_first_record_at_every_position(
    runner, monkeypatch, index, structure_mode, custom_columns,
):
    handles = source(runner, monkeypatch, b"0002;6.0\n0003;5,0\n")
    frames, columns, raw, _, _ = consume(
        runner, settings(header_mode="no_header", custom_columns=custom_columns,
                         column_structure_mode=structure_mode),
        index=index, common_columns=["Unrelated", "Previous"],
    )
    frame = pd.concat(frames, ignore_index=True)
    assert columns == raw == (custom_columns or ["Spalte_1", "Spalte_2"])
    assert drop_internal_provenance(frame).values.tolist() == [["0002", "6.0"], ["0003", "5,0"]]
    assert frame[PROVENANCE_SOURCE_ROW].tolist() == [1, 2]
    assert len(handles) == 1 and handles[0].source_close_calls == 1


@pytest.mark.parametrize("format_mode", ["manual", "automatic"])
@pytest.mark.parametrize("entry", ["stream", "profile", "metadata", "merge", "load"])
def test_unknown_header_mode_fails_before_source_access(runner, monkeypatch, format_mode, entry):
    def forbidden(*_args, **_kwargs):
        pytest.fail("An invalid saved header mode must fail before source access")

    monkeypatch.setattr(runner, "_open_reference_binary", forbidden)
    monkeypatch.setattr(runner, "_csv_references", forbidden)
    monkeypatch.setattr(runner, "_table_references", forbidden)
    configuration = settings(header_mode="unknown", csv_format_mode=format_mode)
    reference = {"kind": "file", "path": "unread.csv"}
    with pytest.raises(ValueError, match='Kopfzeile "Vorhanden" oder "Nicht vorhanden"'):
        if entry == "stream":
            consume(runner, configuration)
        elif entry == "profile":
            runner._csv_reference_profile(reference, configuration)
        elif entry == "metadata":
            runner._csv_metadata_aliases([reference], configuration)
        else:
            getattr(runner, "_csv_" + entry)({"settings": configuration})


@pytest.mark.parametrize("legacy", [False, True])
def test_blank_prefix_and_sep_directive_keep_manual_or_legacy_contract(runner, monkeypatch, legacy):
    delimiter = "," if legacy else ";"
    payload = ("\n\r\nsep=,\nID" + delimiter + "Text\n001" + delimiter + "ok\n").encode()
    handles = source(runner, monkeypatch, payload)
    configuration = settings()
    if legacy:
        configuration.pop("csv_format_mode")
    frames, columns, raw, _, _ = consume(runner, configuration)
    assert drop_internal_provenance(frames[0]).to_dict("records") == [{"ID": "001", "Text": "ok"}]
    assert frames[0][PROVENANCE_SOURCE_ROW].tolist() == [5]
    assert columns == raw == ["ID", "Text"]
    assert len(handles) == 1 and handles[0].bytes_read == len(payload)


def test_staging_mapper_precedes_provenance_attachment(runner, monkeypatch):
    raw_name = PROVENANCE_SOURCE_FILE
    handles = source(runner, monkeypatch, (raw_name + ";Text\nuser-value;001\n").encode())
    calls = []

    def mapper(raw, configuration, common, path):
        calls.append(list(raw))
        return ["__ReportFlow_Herkunft_CSV_Source_0", "__ReportFlow_Herkunft_CSV_Source_1"]

    frames, columns, raw, _, _ = consume(runner, settings(), column_normalizer=mapper)
    assert frames[0][columns[0]].tolist() == ["user-value"]
    assert frames[0][PROVENANCE_SOURCE_FILE].tolist() == ["sample.csv"]
    assert raw == [raw_name, "Text"] and calls == [[raw_name, "Text"]]
    assert len(handles) == 1 and handles[0].closed


def test_flexible_width_preserves_chunks_and_reports_source_names(runner, monkeypatch):
    runner.chunk_size = 1
    source(runner, monkeypatch, b"Code\n001\n002;new\n")
    warnings = []
    monkeypatch.setattr(runner, "_warn", warnings.append)

    def mapper(raw, configuration, common, path):
        return [f"__ReportFlow_Herkunft_CSV_Source_{i}" for i in range(len(raw))]

    frames, columns, raw, _, _ = consume(runner, settings(column_structure_mode="flexible"),
                                       column_normalizer=mapper)
    assert frames[0][columns[0]].tolist() == ["001"]
    assert frames[1][columns[1]].tolist() == ["new"]
    assert raw == ["Code", "Spalte_2"]
    assert len(warnings) == 1 and "Spalte_2" in warnings[0]
    assert "CSV_Source" not in warnings[0]


def test_invalid_byte_after_prefix_fails_and_closes_source(runner, monkeypatch):
    payload = b"ID;Text\n" + b"001;ok\n" * 40000 + b"002;bad\xff\n"
    handles = source(runner, monkeypatch, payload)
    with pytest.raises(UnicodeDecodeError):
        consume(runner, settings())
    assert len(handles) == 1 and handles[0].closed


def test_cancellation_after_sample_closes_source(runner, monkeypatch):
    handles = source(runner, monkeypatch, b"ID;Text\n001;ok\n")
    checks = []

    def cancel():
        checks.append(True)
        if len(checks) == 2:
            raise ScenarioCancelled("cancel after sample")

    monkeypatch.setattr(runner, "_check_cancelled", cancel)
    with pytest.raises(ScenarioCancelled, match="cancel after sample"):
        consume(runner, settings())
    assert len(handles) == 1 and handles[0].closed


def test_network_session_branch_owns_its_single_source_context(runner, monkeypatch):
    handle = ReadOnceBinary(b"ID;Text\n001;ok\n")

    class Session:
        def __init__(self):
            self.opens = 0

        def handles(self, reference):
            return reference["path"] == "network.csv"

        @contextmanager
        def open_reference(self, reference):
            self.opens += 1
            try:
                yield handle, "network.csv", "network.csv"
            finally:
                handle.close()

    session = Session()
    monkeypatch.setattr(runner, "_csv_single_pass_network", session, raising=False)
    monkeypatch.setattr(runner, "_register_source_file", lambda value: pytest.fail("Parent must delegate network registration"))
    with runner._stream_csv_reference_chunks({"kind": "file", "path": "network.csv"}, settings(), 0) as item:
        frames = list(item[0])
    assert frames[0]["ID"].tolist() == ["001"]
    assert session.opens == 1 and handle.closed
