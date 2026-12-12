from pathlib import Path
from threading import Event
from zipfile import ZipFile

import pytest

from app.core.execution import ScenarioCancelled
from app.models import new_scenario, new_step
from app.ocr_backends import OcrPage, TextLine
from app.ocr_options import OCR_PAGE_TEXT_CELL_LIMIT
from app.ocr_text_search import DocumentPage, SEITENTEXT
from app.ocr_txt_output import OcrTextWriter
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.tasks import ocr_runtime


def _runtime(tmp_path, **settings):
    sources = tmp_path / "sources"
    sources.mkdir()
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    repo = ScenarioRepository(paths)
    scenario = new_scenario("OCR-Textexport")
    ocr = new_step("ocr_text_search", {
        "source_directory": str(sources), "ocr_text_mode": "native", "ocr_page_text_mode": "txt", **settings,
    })
    ocr["output"] = "Text"
    scenario["steps"] = [ocr]
    return ScenarioRunner(repo, paths, scenario), repo, scenario, sources, ocr


def _page(number, text):
    lines = tuple(TextLine(line, (10, 10, 70, 20)) for line in text.splitlines())
    return DocumentPage(number, 10, OcrPage(lines, "PDF-Textschicht"))


def test_txt_export_keeps_full_text_source_numbers_and_duplicate_names(tmp_path, monkeypatch):
    runner, repo, scenario, sources, _ocr = _runtime(tmp_path)
    (sources / "Bericht.pdf").touch()
    with ZipFile(sources / "Zip.pdf.zip", "w") as archive:
        archive.writestr("Pfad/BERICHT.pdf", "synthetic PDF")
    long_text = "Überweisung €\n" + "x" * (OCR_PAGE_TEXT_CELL_LIMIT + 10)

    def read(*_args, **_kwargs):
        yield _page(3, long_text)
        yield _page(6, "")

    monkeypatch.setattr(ocr_runtime, "read_document", read)
    try:
        run = runner.run()
        stored = repo.latest_run(scenario["id"])
        assert run["status"] == "success"
        record = stored["steps"][0]
        assert record["additional_outputs"] == []
        destination, = map(Path, stored["result_files"])
        assert destination.parent == repo.results_dir(scenario["id"])
        assert {path.name for path in destination.iterdir()} == {"Bericht", "BERICHT_2"}
        for directory in destination.iterdir():
            assert {path.name for path in directory.iterdir()} == {"0003.txt", "0006.txt"}
            assert (directory / "0003.txt").read_bytes() == long_text.encode("utf-8")
            assert (directory / "0006.txt").read_bytes() == b""
        assert [(item["name"], item["pages"], item["pdf_pages"], item["txt_pages"])
                for item in record["ocr_file_summaries"]] == [("Bericht.pdf", 2, 2, 2), ("BERICHT.pdf", 2, 2, 2)]
    finally:
        runner.close()


def test_txt_cancellation_keeps_published_document_only(tmp_path, monkeypatch):
    runner, repo, scenario, sources, _ocr = _runtime(tmp_path)
    (sources / "A.pdf").touch()
    (sources / "B.pdf").touch()

    def read(path, *_args, **_kwargs):
        yield _page(1, f"Text {path.stem}")
        if path.name == "B.pdf":
            raise ScenarioCancelled("Testabbruch")

    monkeypatch.setattr(ocr_runtime, "read_document", read)
    try:
        run = runner.run()
        stored = repo.latest_run(scenario["id"])
        assert run["status"] == "cancelled"
        destination, = map(Path, stored["result_files"])
        assert {path.name for path in destination.iterdir()} == {"A"}
        assert (destination / "A/0001.txt").read_text(encoding="utf-8") == "Text A"
        assert [item["name"] for item in stored["steps"][0]["ocr_file_summaries"]] == ["A.pdf"]
        assert list(destination.parent.iterdir()) == [destination]
    finally:
        runner.close()


def test_table_page_text_is_capped_but_txt_preview_writes_no_files(tmp_path, monkeypatch):
    runner, repo, scenario, sources, step = _runtime(tmp_path)
    (sources / "Bericht.pdf").touch()
    long_text = "x" * (OCR_PAGE_TEXT_CELL_LIMIT + 10)

    def read(*_args, **_kwargs):
        yield _page(1, long_text)

    monkeypatch.setattr(ocr_runtime, "read_document", read)
    try:
        runner.preview_mode = True
        txt = runner._execute_step(step)
        assert not txt.extras
        assert not repo.results_dir(scenario["id"]).exists()
        step["settings"].update(ocr_page_text_mode="table", ocr_search_terms="xxx", ocr_search_mode="substring")
        table = runner._execute_step(step)
        assert table.extras["Text__Seitentext"].iloc[0][SEITENTEXT] == "x" * OCR_PAGE_TEXT_CELL_LIMIT
    finally:
        runner.close()


def test_parallel_txt_reports_completion_only_after_publication(tmp_path, monkeypatch):
    runner, repo, scenario, sources, _ocr = _runtime(tmp_path, ocr_text_mode="always")
    (sources / "A.pdf").touch()
    (sources / "B.pdf").touch()
    cancellation = Event()
    receipts = []

    def prepare(path, *_args, **_kwargs):
        yield _page(1, path.name)

    def report(_step, current, total, label):
        if (current, total) != (1, 2):
            return
        destination, = repo.results_dir(scenario["id"]).glob("Seitentext_*")
        assert (destination / "A/0001.txt").read_text(encoding="utf-8") == "A.pdf"
        assert receipts and receipts[0]["name"] == "A.pdf" and len(receipts) == 1
        assert label.endswith("Bearbeitung abgeschlossen")
        cancellation.set()

    monkeypatch.setattr(ocr_runtime, "prepare_document", prepare)
    runner.ocr_file_summary_callback = lambda _step, receipt: receipts.append(receipt)
    runner.task_progress = report
    runner.cancel_check = cancellation.is_set
    try:
        run = runner.run()
        assert run["status"] == "cancelled"
        assert [entry["name"] for entry in run["steps"][0]["ocr_file_summaries"]] == ["A.pdf"]
        assert run["steps"][0]["ocr_progress"]["documents_completed"] == 1
    finally:
        runner.close()


def test_txt_writer_keeps_foreign_destination_untouched(tmp_path):
    target = tmp_path / "foreign"
    target.mkdir()
    staging = tmp_path / "staged"
    staging.mkdir()
    writer = OcrTextWriter(staging, target)
    writer.write_page(1, 1, "text")
    with pytest.raises(FileExistsError):
        writer.publish_document("A.pdf")
    assert list(target.iterdir()) == []
