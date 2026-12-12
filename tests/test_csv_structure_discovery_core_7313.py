"""Pure worker discovery preserves parser meaning, budgets and source identity."""
from __future__ import annotations

import copy
import csv
import json
import subprocess
import sys
import warnings
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from app.core import csv_structure_discovery as engine
from app.disk_table import RunTableStore
from app.provenance import PROVENANCE_SOURCE_ROW
from app.system_columns import VOLLSTAENDIGER_PFAD
from app.zip_member_identity import zip_member_references


def settings(**overrides):
    value = dict(csv_format_mode="manual", encoding="utf-8-sig", delimiter=";",
                 quote_character='"', header_mode="each_file", column_structure_mode="flexible")
    value.update(overrides)
    return value


def snapshot(folder, **overrides):
    return dict(step_type="csv_merge", base_directory=str(folder), selected_output=None,
                settings=settings(source_directory=str(folder), recursive=True, **overrides))


def write(path, rows, **kwargs):
    with path.open("w", encoding=kwargs.pop("encoding", "utf-8-sig"), newline="") as stream:
        csv.writer(stream, delimiter=kwargs.pop("delimiter", ";"), **kwargs).writerows(rows)
    return path


def references(monkeypatch, paths, allowed):
    seen = []
    def candidates(*_args):
        try:
            for index, path in enumerate(paths):
                assert index < allowed, "Another candidate was pulled after the admitted budget"
                seen.append(path.name)
                yield {"kind": "file", "path": str(path)}
        finally:
            seen.append("closed")
    monkeypatch.setattr(engine, "_candidate_references", candidates)
    return seen


def test_import_does_not_load_Qt():
    done = subprocess.run([sys.executable, "-c", "import sys; import app.core.csv_structure_discovery; "
                           "assert not any(x.startswith(('PySide6', 'app.ui')) for x in sys.modules)"],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("structure", ["flexible", "strict"])
def test_exact_100_record_prefix_ignores_wider_malformed_tail_and_next_file(tmp_path, monkeypatch, structure):
    first = write(tmp_path / "first.csv", [["ID", "Text"], *[[str(i), "valid"] for i in range(99)],
                                          ["late", "wider", "not admitted"]])
    late = write(tmp_path / "later.csv", [["NOT", "READ"]])
    seen = references(monkeypatch, [first, late], 1)
    before = first.read_bytes()
    result = engine.discover_csv_structure(snapshot(tmp_path, column_structure_mode=structure))
    assert result["status"] == "ok", result
    assert (result["files"], result["records"], result["columns"]) == (1, 100, ["ID", "Text"])
    assert result["preview"]["rows"][0] == ["0", "valid"]
    assert result["preview"]["rows"][-1] == ["9", "valid"]
    assert len(result["preview"]["rows"]) == 10
    assert seen == ["first.csv", "closed"]
    assert first.read_bytes() == before


@pytest.mark.parametrize("structure", ["flexible", "strict"])
def test_blank_records_and_multiline_fields_count_as_logical_records(tmp_path, structure):
    path = tmp_path / "records.csv"
    path.write_text('ID;Text\n001;"two\nphysical lines"\n' + '\n' * 98 + 'late;outside\n', encoding="utf-8-sig")
    columns, _enc, delimiter, frame = engine.read_csv_preview_columns(path, settings(column_structure_mode=structure),
                                                                    source_row_limit=100)
    assert columns == ["ID", "Text"] and delimiter == ";"
    assert frame.values.tolist() == [["001", "two\nphysical lines"]]
    assert frame.attrs["source_records_read"] == 100


def test_25_real_short_csv_files_stop_before_26_and_report_folder(tmp_path):
    for i in range(26):
        write(tmp_path / f"{i:02d}.csv", [["ID", "Text"]])
    events = []
    request = snapshot(tmp_path)
    original = copy.deepcopy(request)
    result = engine.discover_csv_structure(request, events.append)
    assert result["status"] == "ok", result
    assert (result["files"], result["records"], result["folders"]) == (25, 25, 1)
    assert result["columns"] == ["ID", "Text"] and result["preview"]["rows"] == []
    assert request == original
    assert any(event["phase"] == "folder_open" for event in events)
    assert sum(event["phase"] == "file_open" for event in events) == 25
    assert events[-1]["files"] == 25 and events[-1]["records"] == 25


def test_automatic_remaining_budget_caps_detector_and_stops_before_third_file(tmp_path, monkeypatch):
    first = write(tmp_path / "first.csv", [["ID", "Text"], *[[str(i), "one"] for i in range(59)]])
    second = write(tmp_path / "second.csv", [["ID", "Text"], *[[str(i), "two"] for i in range(39)],
                                            ["outside", "sample", "wider"]])
    seen = references(monkeypatch, [first, second, tmp_path / "third.csv"], 2)
    result = engine.discover_csv_structure(snapshot(tmp_path, csv_format_mode="automatic"))
    assert result["status"] == "ok", result
    assert (result["files"], result["records"]) == (2, 100)
    assert result["columns"] == ["ID", "Text"]
    assert seen == ["first.csv", "second.csv", "closed"]


@pytest.mark.parametrize("header_mode", ["each_file", "first_file"])
def test_each_source_header_case_aliases_and_private_collision_are_preserved(tmp_path, monkeypatch, header_mode):
    first = write(tmp_path / "first.csv", [["ID", PROVENANCE_SOURCE_ROW], ["001", "source"]])
    second = write(tmp_path / "second.csv", [["ID", PROVENANCE_SOURCE_ROW], ["002", "source2"]])
    references(monkeypatch, [first, second], 2)
    result = engine.discover_csv_structure(snapshot(tmp_path, header_mode=header_mode))
    assert result["status"] == "ok", result
    assert result["raw_columns"] == ["ID", PROVENANCE_SOURCE_ROW]
    assert result["columns"] == ["ID", "Quelle_" + PROVENANCE_SOURCE_ROW]
    assert result["preview"]["rows"] == [["001", "source"], ["002", "source2"]]
    second = write(second, [["id", "Name"], ["003", "Ä"]])
    references(monkeypatch, [write(first, [["ID", "Name"], ["001", "B"]]), second], 2)
    result = engine.discover_csv_structure(snapshot(tmp_path, column_name_comparison="case_insensitive"))
    assert result["status"] == "ok", result
    assert result["columns"] == ["ID", "Name"]
    assert result["preview"]["rows"] == [["001", "B"], ["003", "Ä"]]


@pytest.mark.parametrize("structure", ["strict", "flexible"])
@pytest.mark.parametrize("header_mode", ["each_file", "no_header", "first_file"])
@pytest.mark.parametrize("reverse", [False, True])
def test_discovery_header_choice_does_not_depend_on_file_order(tmp_path, monkeypatch, structure, header_mode, reverse):
    with_header = header_mode != "no_header"
    header = [["ID", "Value"]] if with_header else []
    first = write(tmp_path / "a.csv", [*header, ["0001", "5,0"]])
    second = write(tmp_path / "b.csv", [*header, ["0002", "6.0"]])
    paths = [second, first] if reverse else [first, second]
    references(monkeypatch, paths, 2)
    result = engine.discover_csv_structure(snapshot(tmp_path, header_mode=header_mode,
                                                   column_structure_mode=structure,
                                                   custom_columns=[] if with_header else ["ID", "Value"]))
    assert result["status"] == "ok", result
    assert result["columns"] == ["ID", "Value"]
    expected = [["0002", "6.0"], ["0001", "5,0"]] if reverse else [["0001", "5,0"], ["0002", "6.0"]]
    assert result["preview"]["rows"] == expected
    assert result["records"] == (4 if with_header else 2)


@pytest.mark.parametrize("format_mode", ["manual", "automatic"])
@pytest.mark.parametrize("entry", ["discover", "read", "decode"])
def test_unknown_header_mode_fails_before_discovery_source_access(tmp_path, monkeypatch, format_mode, entry):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Invalid saved header mode must fail before source access")

    monkeypatch.setattr(engine, "_candidate_references", forbidden)
    path = tmp_path / "unread.csv"
    configuration = settings(header_mode="unknown", csv_format_mode=format_mode)
    message = 'Kopfzeile "Vorhanden" oder "Nicht vorhanden"'
    if entry == "discover":
        result = engine.discover_csv_structure(snapshot(tmp_path, **configuration))
        assert result["status"] == "error" and result["files"] == result["records"] == 0
        assert message in result["message"]
    else:
        with pytest.raises(ValueError, match=message):
            if entry == "read":
                engine.read_csv_preview_columns(path, configuration)
            else:
                engine.decode_csv_preview(path, configuration)


def test_manual_encoding_delimiter_quotes_and_sep_directive_remain_authoritative(tmp_path):
    path = tmp_path / "latin.csv"
    path.write_bytes("sep=,\nID;Text\n001;'ä;z'\n".encode("cp1252"))
    columns, encoding, delimiter, frame = engine.read_csv_preview_columns(
        path, settings(encoding="cp1252", delimiter=";", quote_character="'"))
    assert (columns, encoding, delimiter) == (["ID", "Text"], "cp1252", ";")
    assert frame.values.tolist() == [["001", "ä;z"]]
    path.write_bytes(b"ID;Text\n1;\xff\n")
    with pytest.raises(UnicodeDecodeError):
        engine.read_csv_preview_columns(path, settings(encoding="utf-8-sig"))


def test_duplicate_zip_member_identity_is_not_collapsed(tmp_path):
    path = tmp_path / "members.zip"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("same.csv", "ID;Text\n001;FIRST\n")
            archive.writestr("same.csv", "ID;Text\n002;SECOND\n")
    with zipfile.ZipFile(path) as archive:
        members = [member for _info, member in zip_member_references(archive)]
    actual = []
    for member in members:
        source = {"kind": "zip", "archive_path": str(path), "member_path": member}
        actual.extend(engine.read_csv_preview_columns(source, settings())[3].values.tolist())
    assert actual == [["001", "FIRST"], ["002", "SECOND"]]


def test_checkpoint_is_lazy_and_excluded_paths_do_not_spend_file_budget(tmp_path):
    excluded = write(tmp_path / "excluded.csv", [["BAD"]])
    valid = write(tmp_path / "valid.csv", [["ID", "Text"], ["001", "kept"]])
    store = RunTableStore(tmp_path / "paths.sqlite")
    try:
        name = store.new_name("files")
        store.append_frame(name, pd.DataFrame({VOLLSTAENDIGER_PFAD: [str(excluded), str(valid)]}))
    finally:
        store.close()
    request = snapshot(tmp_path, excluded_paths=[{"type": "file", "path": str(excluded)}])
    request["selected_output"] = {"checkpoint_database": str(tmp_path / "paths.sqlite"), "checkpoint_table": name}
    result = engine.discover_csv_structure(request)
    assert result["status"] == "ok", result
    assert (result["files"], result["records"], result["preview"]["rows"]) == (1, 2, [["001", "kept"]])
    (tmp_path / "paths.sqlite").unlink()


def test_reconciliation_happens_in_worker_and_returns_original_rule_positions(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    write(blocked / "bad.csv", [["BAD"]])
    write(tmp_path / "good.csv", [["ID", "Text"], ["001", "ok"]])
    request = snapshot(tmp_path, excluded_paths=[{"type": "file", "path": str(blocked)}])
    before = copy.deepcopy(request)
    result = engine.discover_csv_structure(request)
    assert result["status"] == "ok", result
    assert result["exclusion_corrections"] == [(0, "file", "folder", str(blocked))]
    assert result["files"] == 1 and result["columns"] == ["ID", "Text"]
    assert request == before
    json.dumps(result)


def test_automatic_failure_reserves_remaining_records_while_manual_decode_failure_does_not(tmp_path, monkeypatch):
    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"x\n")
    seen = references(monkeypatch, [bad, tmp_path / "never.csv"], 1)
    result = engine.discover_csv_structure(snapshot(tmp_path, csv_format_mode="automatic"))
    assert result["status"] == "error" and result["files"] == 1 and result["records"] == 100
    assert seen == ["bad.csv", "closed"]
    bad.write_bytes(b"ID;Text\n1;\xff\n")
    valid = write(tmp_path / "valid.csv", [["ID", "Text"], ["001", "yes"]])
    references(monkeypatch, [bad, valid], 2)
    result = engine.discover_csv_structure(snapshot(tmp_path))
    assert result["status"] == "ok" and (result["files"], result["records"]) == (2, 2)
    assert len(result["errors"]) == 1


def test_missing_checkpoint_is_reported_without_silent_folder_fallback(tmp_path):
    write(tmp_path / "unrelated.csv", [["WRONG"]])
    request = snapshot(tmp_path)
    request["selected_output"] = {"value": "selected", "checkpoint_database": str(tmp_path / "missing.sqlite"),
                                  "checkpoint_table": "files"}
    result = engine.discover_csv_structure(request)
    assert result["status"] == "error" and result["files"] == 0
    assert "Dateiliste" in result["message"]


def test_missing_checkpoint_executes_only_saved_upstream_and_returns_reusable_checkpoint(tmp_path):
    from app.task_catalog import STEP_TEMPLATES
    source = tmp_path / "source"
    source.mkdir()
    write(source / "data.csv", [["ID", "Text"], ["001", "native upstream"]])
    data = tmp_path / "data"
    (data / "scenarios").mkdir(parents=True)
    (data / "logs").mkdir()
    source_settings = copy.deepcopy(STEP_TEMPLATES["file_list"])
    source_settings.update(source_directory=str(source), recursive=True, owner_mode="never")
    scenario = {"id": "discovery_upstream", "name": "Worker source", "options": {"parallel_workers": 1}, "steps": [
        {"id": "saved_list", "name": "Saved file list", "type": "file_list", "inputs": {},
         "output": "selected_files", "settings": source_settings},
        {"id": "unused", "name": "Unrelated broken CSV", "type": "csv_load", "inputs": {}, "output": "wrong",
         "settings": {**copy.deepcopy(STEP_TEMPLATES["csv_load"]), "file": str(tmp_path / "never.csv")}},
    ]}
    request = snapshot(tmp_path)
    request["selected_output"] = {"value": "selected_files"}
    request["upstream"] = {"reference": "selected_files", "scenario": scenario, "paths": {
        "app_dir": str(tmp_path), "data_dir": str(data), "scenarios_dir": str(data / "scenarios"),
        "logs_dir": str(data / "logs"), "portable_mode": True,
    }}
    before = copy.deepcopy(request)
    events = []
    result = engine.discover_csv_structure(request, events.append)
    assert result["status"] == "ok", result
    assert result["columns"] == ["ID", "Text"]
    assert result["preview"]["rows"] == [["001", "native upstream"]]
    assert (result["files"], result["records"]) == (1, 2)
    assert request == before
    checkpoint = result["selected_output_checkpoint"]
    assert Path(checkpoint["checkpoint_database"]).is_file() and checkpoint["checkpoint_table"]
    assert checkpoint["checkpoint_limited"] is False
    repeated = {**before, "selected_output": {**before["selected_output"], **checkpoint}}
    repeated.pop("upstream")
    assert engine.discover_csv_structure(repeated)["preview"] == result["preview"]
    assert all(event["path"] == "selected_files" for event in events if event["phase"] == "upstream_log")


def test_cross_file_reserved_header_alias_is_allocated_against_complete_sample(tmp_path, monkeypatch):
    private = PROVENANCE_SOURCE_ROW
    public = "Quelle_" + private
    one = write(tmp_path / "one.csv", [[private], ["private source"]])
    two = write(tmp_path / "two.csv", [[public], ["literal public"]])
    references(monkeypatch, [one, two], 2)
    result = engine.discover_csv_structure(snapshot(tmp_path))
    assert result["status"] == "ok", result
    assert result["raw_columns"] == [private, public]
    assert result["columns"] == [public + "_2", public]
    assert result["preview"]["rows"] == [["private source", ""], ["", "literal public"]]


def test_post_parse_failure_does_not_charge_records_twice(tmp_path, monkeypatch):
    source = write(tmp_path / "data.csv", [["ID"], ["1"], ["2"]])
    references(monkeypatch, [source, tmp_path / "never.csv"], 1)
    def malformed(*_args, **_kwargs):
        frame = pd.DataFrame({"ID": ["1", "2"]})
        frame.attrs.update(source_records_read=3, source_raw_columns=None)
        return ["ID"], "utf-8-sig", ";", frame
    monkeypatch.setattr(engine, "read_csv_preview_columns", malformed)
    result = engine.discover_csv_structure(snapshot(tmp_path))
    assert result["status"] == "error" and result["files"] == 1
    assert result["records"] == 100
