"""XML discovery gets complete file references without running external writes."""
from __future__ import annotations

import copy
from io import BytesIO
from pathlib import Path
import zipfile

import pytest

from app.checkpoint_sources import checkpoint_file_references
from app.core.source_preview import source_preview_checkpoint, source_preview_snapshot
from app.paths import AppPaths
from app.preview_data import MAX_PREVIEW_ROWS
from app.runner import DEFAULT_PREVIEW_FILES, DEFAULT_PREVIEW_ROWS, ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEIENDUNG
from app.task_catalog import STEP_TEMPLATES


def task(kind, name, output, source="", **settings):
    return {"id": name, "name": name, "type": kind, "output": output,
            "inputs": {"source": source} if source else {},
            "settings": {**copy.deepcopy(STEP_TEMPLATES[kind]), **settings}}


def prepare_source(tmp_path, steps, reference, *, full_file_references=False):
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    paths.scenarios_dir.mkdir(parents=True, exist_ok=True)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    scenario = {"id": "xml-source-discovery", "name": "XML", "steps": steps, "options": {}}
    snapshot, target = source_preview_snapshot(scenario, reference)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, snapshot)
    try:
        result = runner.preview(target, row_limit=1000, full_file_references=full_file_references)
        assert runner.preview_mode, result
    finally:
        runner.close()
    assert result["status"] == "success", result
    checkpoint = source_preview_checkpoint(result, reference, reference)
    references = checkpoint_file_references(checkpoint["checkpoint_database"], checkpoint["checkpoint_table"],
                                          {".xml"}, allow_zip=True)
    assert len(result["preview_frame"]) <= MAX_PREVIEW_ROWS
    assert checkpoint["checkpoint_limited"] is not full_file_references
    return references, result


@pytest.mark.parametrize("full_file_references", [False, True])
def test_folder_source_discovery_sees_xml_beyond_file_and_row_samples(tmp_path, full_file_references):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    originals = {}
    for index in range(137):
        path = incoming / f"A{index:03d}.xml"
        path.write_text(f"<Root><Id>{index}</Id></Root>", encoding="utf-8")
        originals[path] = path.read_bytes()
    listing = task("file_list", "list", "files", source_directory=str(incoming), include_extensions=[".xml"])
    # The edited XML and a later export must never run during source preparation.
    xml = task("xml_read", "edited-xml", "xml", "files")
    output = tmp_path / "must-not-be-written.xlsx"
    export = task("excel_export", "later-export", "export", "xml", target_file=str(output))
    references, result = prepare_source(tmp_path, [listing, xml, export], "files",
                                        full_file_references=full_file_references)
    assert len(references) == (137 if full_file_references else DEFAULT_PREVIEW_FILES)
    if full_file_references:
        assert {Path(reference["path"]) for reference in references} == set(originals)
        assert result["preview_file_limit"] is None
        assert result["preview_row_limit"] is None
    else:
        assert result["preview_file_limit"] == DEFAULT_PREVIEW_FILES
        assert result["preview_row_limit"] == MAX_PREVIEW_ROWS
    assert all(path.read_bytes() == content for path, content in originals.items())
    assert not output.exists()
    assert not any("edited-xml" in message or "later-export" in message for message in result["log"])


@pytest.mark.parametrize("full_file_references", [False, True])
def test_zip_source_discovery_reads_archives_after_25_and_members_after_100(tmp_path, full_file_references):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    originals, expected = {}, set()
    for index in range(29):
        archive = incoming / f"A{index:03d}.zip"
        with zipfile.ZipFile(archive, "w") as handle:
            for member_index in range(5):
                member = f"docs/{member_index}.xml"
                handle.writestr(member, f"<Root><Id>{index}-{member_index}</Id></Root>")
                expected.add((str(archive), member))
        originals[archive] = archive.read_bytes()
    listing = task("file_list", "archives", "archive_files", source_directory=str(incoming),
                   include_extensions=[".zip"])
    members = task("zip_content", "members", "xml_files", "archive_files", source_directory=str(incoming))
    references, result = prepare_source(tmp_path, [listing, members], "xml_files",
                                        full_file_references=full_file_references)
    assert len(references) == (145 if full_file_references else MAX_PREVIEW_ROWS)
    if full_file_references:
        assert {(ref["archive_path"], ref["member_path"]) for ref in references} == expected
        assert len(result["preview_frame"]) == MAX_PREVIEW_ROWS
    assert all(path.read_bytes() == content for path, content in originals.items())


def test_zip_filter_and_xml_previews_reach_members_beyond_zip_preview_sample(tmp_path):
    from pypdf import PdfWriter

    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    pdf_data = BytesIO()
    pdf.write(pdf_data)
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    with zipfile.ZipFile(incoming / "mixed.zip", "w") as archive:
        archive.writestr("report.pdf", pdf_data.getvalue())
        for index in range(DEFAULT_PREVIEW_ROWS - 1):
            archive.writestr(f"extras/{index}.txt", "not an XML")
        for index in range(DEFAULT_PREVIEW_FILES):
            archive.writestr(f"xml/{index}.xml", f"<Root><Id>{index}</Id></Root>")
        archive.writestr("xml/beyond-preview.xml", "malformed XML")
        archive.writestr("beyond-preview.pdf", pdf_data.getvalue())

    listing = task("zip_content", "list", "members", source_directory=str(incoming))
    pdf_step = task("pdf_page_count", "pdf", "pdf_results", "members")
    filter_step = task("filter_rows", "filter", "filtered", "members", conditions=[
        {"column": DATEIENDUNG, "operator": "equals", "value": ".xml"},
    ])
    xml_step = task("xml_read", "xml", "xml_results", "members",
                    xml_structure_checked=True, discovered_xml_paths=["Root.Id"])
    filtered_xml = task("xml_read", "xml_filtered", "xml_filtered_results", "filtered",
                        xml_structure_checked=True, discovered_xml_paths=["Root.Id"])
    scenario = {
        "id": "mixed-zip-preview", "name": "Mixed ZIP", "options": {},
        "steps": [listing, pdf_step, filter_step, xml_step, filtered_xml],
    }
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    repository = ScenarioRepository(paths)

    def preview(target):
        runner = ScenarioRunner(repository, paths, scenario)
        try:
            return runner.preview(target)
        finally:
            runner.close()

    pdf_result = preview("pdf")
    assert pdf_result["status"] == "success", pdf_result
    assert pdf_result["rows"] == 1

    filter_result = preview("filter")
    assert filter_result["status"] == "success", filter_result
    assert filter_result["rows"] == DEFAULT_PREVIEW_FILES + 1
    assert filter_result["preview_frame"][DATEIENDUNG].tolist() == [".xml"] * (DEFAULT_PREVIEW_FILES + 1)

    for target in ("xml", "xml_filtered"):
        xml_result = preview(target)
        assert xml_result["status"] == "success", xml_result
        assert xml_result["rows"] == DEFAULT_PREVIEW_FILES
        assert xml_result["preview_file_limit"] == DEFAULT_PREVIEW_FILES
        assert not xml_result["full_file_references"]


def test_controller_preserves_full_discovery_flag_when_request_is_queued():
    from tests.test_editor_regressions_7311 import controller_logic

    controller, workers, messages, _idle = controller_logic()
    scenario = {"steps": [task("file_list", "list", "files")]}
    controller.request("csv", "files", scenario)
    assert workers[0].kwargs["full_file_references"] is False
    controller.request("xml", "files", scenario, full_file_references=True)
    workers[0].completed.emit({"status": "cancelled"})
    workers[0].finished.emit()
    assert workers[1].kwargs["full_file_references"] is True
    workers[1].completed.emit({"status": "success", "full_file_references": True})
    workers[1].finished.emit()
    assert messages == [("xml", "files", {"status": "success", "full_file_references": True})]


def test_worker_forwards_full_discovery_to_readonly_preview(monkeypatch):
    from app import workers

    calls = []

    class Runner:
        def __init__(self, **kwargs):
            pass

        def preview(self, target, rows, *, full_file_references=False):
            calls.append((target, rows, full_file_references))
            return {"status": "success", "full_file_references": full_file_references}

        def close(self):
            calls.append("close")

    monkeypatch.setattr(workers, "ScenarioRunner", Runner)
    worker = workers.ScenarioWorker(None, None, {"id": "test"}, mode="preview", target_step_id="files",
                                    full_file_references=True)
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert calls == [("files", 100, True), "close"]
    assert results[0]["full_file_references"] is True


def test_checkpoint_only_trusts_explicit_full_reference_result():
    result = {"status": "success", "pipeline_database": "db", "checkpoint_table": "files"}
    assert source_preview_checkpoint(result, "files", "files")["checkpoint_limited"]
    assert source_preview_checkpoint({**result, "preview_limited": False}, "files", "files")["checkpoint_limited"]
    assert not source_preview_checkpoint({**result, "full_file_references": True}, "files", "files")["checkpoint_limited"]
