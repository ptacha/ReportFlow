"""GUI discovery reads each lazy CSV immediately and never exceeds its sample.

The filesystem/checkpoint iterator has separate direct tests. These integration
tests use real CSV parsing and SettingsPage discovery, with a guarded lazy
candidate boundary to detect over-fetching and a second header-only pass.
"""
from __future__ import annotations

import copy
import csv
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from app.csv_auto_format import CSV_AUTO_SAMPLE_RECORDS
from app.core import csv_structure_discovery
from app.excel_compat import preload_openpyxl
from app.provenance import PROVENANCE_SOURCE_ROW
from app.task_catalog import STEP_TEMPLATES
from app.ui import dialogs


@pytest.fixture(scope="module")
def application():
    preload_openpyxl()
    app = QApplication.instance() or QApplication(["csv-streaming-discovery-tests"])
    yield app
    app.processEvents()


@pytest.fixture
def page_factory(application, tmp_path):
    pages = []

    def create(**overrides):
        settings = copy.deepcopy(STEP_TEMPLATES["csv_merge"])
        settings.update(source_directory=str(tmp_path), recursive=True,
                        csv_format_mode="manual", encoding="utf-8-sig", delimiter=";",
                        quote_character='"', header_mode="each_file", column_structure_mode="flexible")
        settings.update(overrides)
        page = dialogs.SettingsPage("csv_merge", settings)
        pages.append(page)
        return page

    yield create
    for page in pages:
        page.close()
        page.deleteLater()
    application.processEvents()


def write_csv(path, rows, *, encoding="utf-8-sig", delimiter=";", quote='"'):
    with path.open("w", encoding=encoding, newline="") as stream:
        writer = csv.writer(stream, delimiter=delimiter, quotechar=quote, quoting=csv.QUOTE_ALL)
        writer.writerows(rows)
    return path


def install_trace(page, monkeypatch, paths, allowed_candidates):
    events, reads, factory_calls = [], [], []

    def candidates(*, complete=False, limit=None):
        factory_calls.append({"complete": complete, "limit": limit})
        assert not complete, "Sample discovery must not request a complete header scan"
        for number, path in enumerate(paths):
            assert number < allowed_candidates, "GUI fetched another CSV after reaching its sample limit"
            events.append(("candidate", path.name))
            yield {"kind": "file", "path": str(path)}

    original = page._read_csv_preview_columns

    def read(reference, *args, **kwargs):
        path = Path(reference["path"]) if isinstance(reference, dict) else Path(reference)
        events.append(("read", path.name))
        result = original(reference, *args, **kwargs)
        frame = result[3]
        reads.append({"name": path.name, "limit": kwargs["source_row_limit"],
                      "records": frame.attrs["source_records_read"], "frame": frame.copy()})
        events.append(("parsed", path.name))
        return result

    def old_eager_candidate_list(*args, **kwargs):
        raise AssertionError("GUI discovery must consume one lazy stream, never materialize an old candidate list")

    monkeypatch.setattr(page, "_iter_candidate_csv_structure_references", candidates, raising=False)
    monkeypatch.setattr(page, "_candidate_csv_structure_references", old_eager_candidate_list)
    monkeypatch.setattr(page, "_read_csv_preview_columns", read)
    return events, reads, factory_calls


def discover(page):
    return page._discover_columns("csv_merge", page.widgets["selected_columns"],
                                  show_preview=False, show_messages=False)


@pytest.mark.parametrize("header_mode", ["each_file", "no_header"])
@pytest.mark.parametrize("structure_mode", ["flexible", "strict"])
def test_first_100_source_records_stop_without_fetching_next_csv(page_factory, monkeypatch, tmp_path, header_mode, structure_mode):
    page = page_factory(header_mode=header_mode, custom_columns=["ID", "Text"], column_structure_mode=structure_mode)
    rows = ([["ID", "Text"]] if header_mode == "each_file" else [])
    rows += [[f"{number:03d}", "first"] for number in range(100 - len(rows))]
    # A wider 101st source record must not change discovered structure.
    rows.append(["AFTER_LIMIT", "late", "must not be discovered"])
    first = write_csv(tmp_path / "first.csv", rows)
    second = write_csv(tmp_path / "second.csv", [["SHOULD", "NOT", "OPEN"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second], 1)

    assert discover(page)
    assert [item["limit"] for item in reads] == [100]
    assert [item["records"] for item in reads] == [100]
    assert events == [("candidate", "first.csv"), ("read", "first.csv"), ("parsed", "first.csv")]
    assert len(factories) == 1
    assert page._discovered_columns == ["ID", "Text"]


@pytest.mark.parametrize("structure_mode", ["flexible", "strict"])
def test_blank_source_records_count_toward_100_record_limit(page_factory, monkeypatch, tmp_path, structure_mode):
    page = page_factory(column_structure_mode=structure_mode)
    # Empty records are skipped as business rows, but still consume the source
    # sample. The wider 101st record must never reach either parser.
    first = write_csv(tmp_path / "blank_records.csv", [["ID", "Text"]] + [[] for _ in range(99)]
                      + [["LATE", "RECORD", "AFTER_LIMIT"]])
    second = write_csv(tmp_path / "not_requested.csv", [["OTHER", "HEADER"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second], 1)

    assert discover(page)
    assert reads[0]["records"] == 100
    assert reads[0]["frame"].empty
    assert page._discovered_columns == ["ID", "Text"]
    assert events == [(kind, first.name) for kind in ["candidate", "read", "parsed"]]
    assert len(factories) == 1


def test_25_header_only_files_are_read_before_next_candidate_and_file26_is_not_requested(page_factory, monkeypatch, tmp_path):
    page = page_factory()
    paths = [write_csv(tmp_path / f"{number:02d}.csv", [["ID", "Text"]]) for number in range(26)]
    events, reads, factories = install_trace(page, monkeypatch, paths, 25)

    assert discover(page)
    assert len(reads) == 25
    assert [item["records"] for item in reads] == [1] * 25  # Headers are source records too.
    assert [item["limit"] for item in reads] == list(range(100, 75, -1))
    assert events == [event for path in paths[:25] for event in
                      [("candidate", path.name), ("read", path.name), ("parsed", path.name)]]
    assert len(factories) == 1
    assert page._discovered_columns == ["ID", "Text"]


@pytest.mark.parametrize("header_mode", ["each_file", "no_header"])
def test_actual_consumed_records_not_frame_display_size_determine_remaining_budget(page_factory, monkeypatch, tmp_path, header_mode):
    page = page_factory(header_mode=header_mode, custom_columns=["ID", "Text"])
    header = [["ID", "Text"]] if header_mode == "each_file" else []
    first = write_csv(tmp_path / "first.csv", header + [[str(i), "first"] for i in range(60 - len(header))])
    second = write_csv(tmp_path / "second.csv", header + [[str(i), "second"] for i in range(80 - len(header))])
    third = write_csv(tmp_path / "third.csv", [["TOO", "LATE", "WIDE"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second, third], 2)

    assert discover(page)
    assert [item["limit"] for item in reads] == [100, 40]
    assert [item["records"] for item in reads] == [60, 40]
    assert sum(item["records"] for item in reads) == 100
    assert events == [(kind, path.name) for path in [first, second] for kind in ["candidate", "read", "parsed"]]
    assert len(factories) == 1


def test_automatic_60_plus_40_budget_is_forwarded_to_format_detector(page_factory, monkeypatch, tmp_path):
    page = page_factory(csv_format_mode="automatic")
    header = [["ID", "Dateiname", "Betrag"]]
    # UTF16 plus embedded newlines must still consume logical CSV records,
    # rather than bytes, physical lines or the 50-row display cap.
    first = write_csv(tmp_path / "first.csv", header +
                      [[f"{i:03d}", f"München\nDatei-{i}", str(i + 1)] for i in range(59)], encoding="utf-16")
    second = write_csv(tmp_path / "second.csv", header +
                       [[f"{i:03d}", f"Berlin-{i}", str(i + 1)] for i in range(59)])
    third = write_csv(tmp_path / "not_requested.csv", [["OTHER", "HEADER"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second, third], 2)
    detector_calls = []
    original = csv_structure_discovery.detect_auto_csv_format

    def detect(*args, **kwargs):
        result = original(*args, **kwargs)
        detector_calls.append((kwargs["max_records"], result.sampled_records))
        return result

    monkeypatch.setattr(csv_structure_discovery, "detect_auto_csv_format", detect)
    assert discover(page)
    assert detector_calls == [(100, min(60, CSV_AUTO_SAMPLE_RECORDS)),
                              (40, min(40, CSV_AUTO_SAMPLE_RECORDS))]
    assert [item["limit"] for item in reads] == [100, 40]
    assert [item["records"] for item in reads] == [60, 40]
    assert reads[0]["frame"].iloc[0].tolist() == ["000", "München\nDatei-0", "1"]
    assert events == [(kind, path.name) for path in [first, second] for kind in ["candidate", "read", "parsed"]]
    assert page._discovered_columns == ["ID", "Dateiname", "Betrag"]
    assert len(factories) == 1


def test_automatic_99_source_records_stop_before_fetching_candidate_with_one_record_remaining(page_factory, monkeypatch, tmp_path):
    page = page_factory(csv_format_mode="automatic")
    first = write_csv(tmp_path / "first.csv", [["ID", "Dateiname", "Betrag"]] +
                      [[f"{i:03d}", f"Datei-{i}", str(i + 1)] for i in range(98)])
    second = write_csv(tmp_path / "not_requested.csv", [["OTHER", "HEADER"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second], 1)
    detector_calls = []
    original = csv_structure_discovery.detect_auto_csv_format

    def detect(*args, **kwargs):
        result = original(*args, **kwargs)
        detector_calls.append((kwargs["max_records"], result.sampled_records))
        return result

    monkeypatch.setattr(csv_structure_discovery, "detect_auto_csv_format", detect)
    assert discover(page)
    assert detector_calls == [(100, min(99, CSV_AUTO_SAMPLE_RECORDS))]
    assert [item["records"] for item in reads] == [99]
    assert events == [(kind, first.name) for kind in ["candidate", "read", "parsed"]]
    assert page._discovered_columns == ["ID", "Dateiname", "Betrag"]
    assert len(factories) == 1


@pytest.mark.parametrize("encoding,header_mode", [("cp1251", "no_header"), ("utf-16", "each_file")])
def test_streaming_discovery_obeys_and_preserves_explicit_manual_csv_settings(page_factory, monkeypatch, tmp_path, encoding, header_mode):
    page = page_factory(encoding=encoding, delimiter="|", quote_character="'", header_mode=header_mode,
                        custom_columns=["Nummer", "Inhalt"])
    rows = ([["Nummer", "Inhalt"]] if header_mode == "each_file" else [])
    rows += [["001", "Москва|строка"], ["002", "Text;with;semicolons"]]
    path = write_csv(tmp_path / "manual.csv", rows, encoding=encoding, delimiter="|", quote="'")
    events, reads, factories = install_trace(page, monkeypatch, [path], 1)
    before = page.value()

    def no_auto_detection(*args, **kwargs):
        raise AssertionError("Explicit manual CSV settings must not be replaced by automatic detection")

    monkeypatch.setattr(csv_structure_discovery, "detect_auto_csv_format", no_auto_detection)
    assert discover(page)
    assert reads[0]["records"] == len(rows)
    assert reads[0]["frame"].values.tolist() == [["001", "Москва|строка"], ["002", "Text;with;semicolons"]]
    assert page._discovered_columns == ["Nummer", "Inhalt"]
    after = page.value()
    for key in ("csv_format_mode", "encoding", "delimiter", "quote_character", "header_mode", "custom_columns"):
        assert after[key] == before[key]
    assert len(factories) == 1


def test_private_source_header_never_triggers_a_second_complete_scan(page_factory, monkeypatch, tmp_path):
    page = page_factory()
    private = PROVENANCE_SOURCE_ROW
    literal = "Quelle_" + private
    first = write_csv(tmp_path / "private.csv", [["ID", private]] + [[str(i), "00123"] for i in range(59)])
    second = write_csv(tmp_path / "literal.csv", [["ID", literal]] + [[str(i), "literal"] for i in range(39)])
    forbidden = write_csv(tmp_path / "after_budget.csv", [["OTHER", "HEADER"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second, forbidden], 2)

    assert discover(page)
    assert sum(item["records"] for item in reads) == 100
    assert [item["limit"] for item in reads] == [100, 40]
    assert len(factories) == 1
    assert not factories[0]["complete"]
    assert page._discovered_columns == ["ID", literal + "_2", literal]
    assert [event[1] for event in events if event[0] == "read"] == ["private.csv", "literal.csv"]


def test_failed_read_with_unknown_record_count_exhausts_conservative_budget(page_factory, monkeypatch, tmp_path):
    page = page_factory()
    first = write_csv(tmp_path / "bad.csv", [["bad"]])
    second = write_csv(tmp_path / "not_requested.csv", [["ID", "Text"]])
    events, reads, factories = install_trace(page, monkeypatch, [first, second], 1)

    def malformed(reference, *args, **kwargs):
        assert kwargs["source_row_limit"] == 100
        raise ValueError("Malformed sample; parsed record count unavailable")

    monkeypatch.setattr(page, "_read_csv_preview_columns", malformed)
    assert not discover(page)
    assert events == [("candidate", "bad.csv")]
    assert len(factories) == 1
    assert page.widgets["csv_structure_status"].property("csvStructureError")


def test_25_decode_failures_count_as_attempts_without_fetching_file26(page_factory, monkeypatch, tmp_path):
    page = page_factory(encoding="utf-8-sig")
    paths = [tmp_path / f"invalid_{number:02d}.csv" for number in range(26)]
    for path in paths:
        path.write_bytes(b"ID;Text\n1;\xff\n")
    events, reads, factories = install_trace(page, monkeypatch, paths, 25)

    assert not discover(page)
    assert reads == []
    assert events == [event for path in paths[:25] for event in
                      [("candidate", path.name), ("read", path.name)]]
    assert len(factories) == 1
    assert page.widgets["csv_structure_status"].property("csvStructureError")


def test_lazy_checkpoint_pending_is_a_loading_state_not_a_parse_error(page_factory, monkeypatch):
    page = page_factory()

    def pending(*args, **kwargs):
        raise dialogs.SourcePreviewPending("upstream file list pending")
        yield  # Keep the failure deferred until the first next(), as a real lazy source does.

    monkeypatch.setattr(page, "_iter_candidate_csv_structure_references", pending, raising=False)
    assert not discover(page)
    assert not page.structure_ready()
    status = page.widgets["csv_structure_status"]
    assert not status.property("csvStructureError")
    assert "Vorschau" in status.text()


def test_noheader_inference_reads_only_first_candidate_and_closes_iterator(page_factory, monkeypatch, tmp_path):
    page = page_factory(header_mode="no_header", custom_columns=[])
    page._discovered_columns = []
    first = write_csv(tmp_path / "first.csv", [["001", "first"], ["002", "second"]])
    events = []
    original = page._read_csv_preview_columns

    def candidates(*, complete=False, limit=None):
        try:
            events.append("candidate")
            yield {"kind": "file", "path": str(first)}
            events.append("forbidden_next")
            raise AssertionError("No-header inference requested a second candidate")
        finally:
            events.append("closed")

    def read(reference, *args, **kwargs):
        events.append("read")
        assert kwargs["source_row_limit"] == 1
        result = original(reference, *args, **kwargs)
        assert result[3].attrs["source_records_read"] == 1
        assert result[3].values.tolist() == [["001", "first"]]
        events.append("parsed")
        return result

    def forbid_eager(*args, **kwargs):
        raise AssertionError("No-header inference must not use the eager list wrapper")

    monkeypatch.setattr(page, "_iter_candidate_csv_structure_references", candidates)
    monkeypatch.setattr(page, "_candidate_csv_structure_references", forbid_eager)
    monkeypatch.setattr(page, "_read_csv_preview_columns", read)

    assert page._infer_automatic_no_header_columns() == ["Spalte_1", "Spalte_2"]
    assert events == ["candidate", "closed", "read", "parsed"]
