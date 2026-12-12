from threading import Event
from zipfile import ZipFile

import pymupdf
import pytest

from app import ocr_text_search
from app.core.execution import ScenarioCancelled
from app.models import new_scenario, new_step
from app.ocr_backends import OcrPage, TextLine
from app.ocr_progress import ocr_progress_summary
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.tasks import ocr_runtime


def _pdf(path, page_count):
    with pymupdf.open() as document:
        for index in range(page_count):
            page = document.new_page(width=140, height=100)
            page.insert_text((12, 30), f"Rechnung {index + 1}")
        document.save(path)


@pytest.fixture
def runtime(tmp_path):
    data = tmp_path / "data"
    sources = tmp_path / "sources"
    paths = AppPaths(tmp_path, data, data / "scenarios", data / "logs", True)
    for path in (sources, paths.scenarios_dir, paths.logs_dir):
        path.mkdir(parents=True)
    events = []
    runner = ScenarioRunner(
        ScenarioRepository(paths), paths, {"id": "ocr_progress", "steps": [], "options": {}},
        task_progress=lambda _index, current, total, label: events.append((current, total, label)),
    )
    try:
        yield runner, sources, events
    finally:
        runner.close()


def _search_step(sources, **settings):
    return new_step("ocr_text_search", {
        "source_directory": str(sources), "ocr_search_terms": "Rechnung", "ocr_text_mode": "native", **settings,
    })


def test_worker_coalesces_native_pdf_pages_before_signalling_ui(runtime, monkeypatch):
    from app import workers

    runner, sources, _events = runtime
    _pdf(sources / "mehrseitig.pdf", 500)
    scenario = new_scenario("Textschicht")
    search = _search_step(sources)
    search["output"] = "Text"
    export = new_step("csv_table_export", {"output_file_name": "Export.csv"})
    export["inputs"] = {"source": "Text"}
    scenario["steps"] = [search, export]
    worker = workers.ScenarioWorker(runner.repository, runner.paths, scenario)
    monkeypatch.setattr(workers, "monotonic", lambda: 1.0)

    def unexpected_ocr(*args, **kwargs):
        pytest.fail("PDF-Textschicht must not call the OCR engine")

    monkeypatch.setattr(ocr_runtime.LocalOcr, "recognize", unexpected_ocr)
    progress = []
    completed = []
    worker.task_progress.connect(lambda *event: progress.append(event))
    worker.completed.connect(completed.append)
    worker.run()

    result, = completed
    assert result["status"] == "success"
    assert result["steps"][0]["rows"] == 500
    assert result["steps"][0]["ocr_progress"]["pages_completed"] == 500
    assert [current for index, current, total, _label in progress if (index, total) == (0, 500)] == [0, 500]
    assert [label for index, _, _, label in progress if index == 0][-2:] == [
        "Textsuche: Ergebnisse werden gespeichert", "Textsuche abgeschlossen",
    ]


def test_worker_delivers_periodic_progress_and_flushes_latest_before_status(monkeypatch):
    from app import workers

    now = [1.0]
    monkeypatch.setattr(workers, "monotonic", lambda: now[0])
    worker = workers.ScenarioWorker(None, None, {"steps": [{"type": "ocr_text_search"}, {"type": "file_list"}]})
    events = []
    worker.task_progress.connect(lambda *event: events.append(event))
    worker.step_changed.connect(lambda *event: events.append(event))
    worker._dispatch_step_changed(0, "running")
    worker._dispatch_task_progress(0, 0, 0, "Dokument wird geöffnet")
    worker._dispatch_task_progress(0, 0, 0, "Seite 1")
    worker._dispatch_task_progress(0, 0, 0, workers.OCR_SAVING_LABEL)
    worker._dispatch_task_progress(0, 0, 8, "Vorbereitung")
    worker._dispatch_task_progress(0, 1, 8, "Seite 1")
    now[0] += 0.3
    worker._dispatch_task_progress(0, 2, 8, "Seite 2")
    worker._dispatch_task_progress(0, 3, 8, "Seite 3")
    worker._dispatch_step_changed(0, "cancelled")
    worker._dispatch_task_progress(1, 1, 2, "Datei 1")
    worker._dispatch_task_progress(1, 2, 2, "Datei 2")

    assert events == [
        (0, "running"),
        (0, 0, 0, "Dokument wird geöffnet"),
        (0, 0, 0, workers.OCR_SAVING_LABEL),
        (0, 0, 8, "Vorbereitung"),
        (0, 2, 8, "Seite 2"),
        (0, 3, 8, "Seite 3"),
        (0, "cancelled"),
        (1, 1, 2, "Datei 1"),
        (1, 2, 2, "Datei 2"),
    ]


def test_single_document_reports_selected_pages_before_processing_and_finalization_before_writes(runtime, monkeypatch):
    runner, sources, events = runtime
    source = sources / "einzeln.pdf"
    _pdf(source, 4)
    source_lookup = runner._pdf_sources
    append = ocr_runtime._append_rows
    open_pdf = pymupdf.open
    openings = []

    def discover(*args, **kwargs):
        assert events == [(0, 0, "Dokumente für die Textsuche werden ermittelt")]
        return source_lookup(*args, **kwargs)

    def write(*args, create, **kwargs):
        if not create:
            assert events[-1] == (0, 0, "Textsuche: Ergebnisse werden gespeichert")
        return append(*args, create=create, **kwargs)

    def open_source(*args, **kwargs):
        if args and args[0] == source:
            openings.append(source)
        return open_pdf(*args, **kwargs)

    monkeypatch.setattr(runner, "_pdf_sources", discover)
    monkeypatch.setattr(ocr_runtime, "_append_rows", write)
    monkeypatch.setattr(pymupdf, "open", open_source)
    result = runner._execute_step(_search_step(sources, scan_scope="range", page_start=2, page_end=3))

    assert result.value.row_count == 2
    assert openings == [source]
    assert [current for current, total, _ in events if total == 2] == [0, 1, 2]
    assert any("Seiten 2 bis 3: Vorbereitung" in label for _, _, label in events)
    assert events[-1] == (1, 1, "Textsuche abgeschlossen")


def test_known_documents_keep_a_document_counter_and_preview_file_limit(runtime):
    runner, sources, events = runtime
    for index in range(3):
        _pdf(sources / f"datei-{index}.pdf", 2)
    runner.preview_mode = True
    runner.preview_file_limit = 2

    result = runner._execute_step(_search_step(sources))

    assert result.value.row_count == 4
    assert {total for _, total, _ in events if total} == {2}
    assert [current for current, _, label in events if label.endswith("Bearbeitung abgeschlossen")] == [1, 2]
    assert any(event[:2] == (1, 2) and "Dokument 2/2" in event[2] and "1/2 Seiten bearbeitet" in event[2]
               for event in events)


def test_whole_zip_keeps_unknown_document_total_while_reporting_member_pages(runtime):
    runner, sources, events = runtime
    _pdf(sources / "direkt.pdf", 1)
    member = sources.parent / "mitglied.pdf"
    _pdf(member, 2)
    with ZipFile(sources / "sammlung.zip", "w") as archive:
        archive.write(member, "intern/mitglied.pdf")

    result = runner._execute_step(_search_step(sources))

    assert result.value.row_count == 3
    assert all(total == 0 for _, total, _ in events[:-1])
    assert any("mitglied.pdf" in label and "2/2 Seiten bearbeitet" in label for _, _, label in events)
    assert events[-1] == (2, 2, "Textsuche abgeschlossen")


@pytest.mark.parametrize("source_kind", ["directory", "zip", "single"])
def test_cancelled_parallel_ocr_preserves_completed_work_in_history(tmp_path, monkeypatch, source_kind):
    sources = tmp_path / "sources"
    sources.mkdir()
    filenames = [f"rechnung-{index}.pdf" for index in range(3)]
    if source_kind == "zip":
        with ZipFile(sources / "sammlung.zip", "w") as archive:
            for filename in filenames:
                pdf = tmp_path / filename
                _pdf(pdf, 1)
                archive.write(pdf, filename)
    elif source_kind == "single":
        _pdf(sources / filenames[0], 3)
    else:
        for filename in filenames:
            _pdf(sources / filename, 1)

    class Engine:
        max_side = 800

        def __init__(self, **settings):
            pass

        def recognize(self, images):
            return [OcrPage((TextLine("Rechnung", (10, 10, 70, 20)),)) for _ in images]

    monkeypatch.setattr(ocr_runtime, "LocalOcr", Engine)
    monkeypatch.setattr(ocr_runtime, "_PARALLEL_OCR_BATCH_SIZE", 1)
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    repo = ScenarioRepository(paths)
    scenario = new_scenario("OCR-Fortschritt")
    ocr = _search_step(sources, ocr_text_mode="always")
    ocr["output"] = "Text"
    export = new_step("csv_table_export", {"output_file_name": "Export.csv"})
    export["inputs"] = {"source": "Text"}
    scenario["steps"] = [ocr, export]
    stopped = Event()
    completed = []

    def report(_index, current, _total, label):
        if current and ("Dokumente bearbeitet |" in label or "Seiten bearbeitet" in label):
            completed.append(label)
            stopped.set()

    runner = ScenarioRunner(repo, paths, scenario, task_progress=report, cancel_check=stopped.is_set)
    try:
        result = runner.run()
        assert result["status"] == "cancelled"
        assert len(completed) == 1
        stored = repo.latest_run(scenario["id"])
        assert [step["status"] for step in stored["steps"]] == ["cancelled", "skipped"]
        progress = stored["steps"][0]["ocr_progress"]
        if source_kind == "single":
            assert progress == {
                "documents_completed": 0, "documents_total": 1, "last_document": "",
                "current_document": filenames[0], "pages_completed": 1, "pages_total": 3,
            }
            assert ocr_progress_summary(progress) == (
                f"Dokumente bearbeitet: 0/1 | Seiten bearbeitet: 1/3 | Dokument: {filenames[0]}"
            )
        else:
            last_document = completed[0].split(" | ")[-1]
            assert last_document in filenames
            expected_total = None if source_kind == "zip" else len(filenames)
            assert progress == {
                "documents_completed": 1, "documents_total": expected_total, "last_document": last_document,
            }
            count = "1" if source_kind == "zip" else "1/3"
            assert ocr_progress_summary(progress) == f"Dokumente bearbeitet: {count} | Zuletzt bearbeitet: {last_document}"
    finally:
        runner.close()


def test_raster_reader_reports_activity_before_work_and_checks_cancellation(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtGui")
    path = tmp_path / "raster.pdf"
    _pdf(path, 4)
    monkeypatch.setattr(ocr_text_search, "OCR_BATCH_SIZE", 2)
    events = []
    cancelling = False

    def report(total, activity):
        assert total == 3
        events.append(activity)

    def check():
        if cancelling and events and events[-1].endswith("Textausrichtung wird geprüft"):
            raise ScenarioCancelled("cancelled during orientation")

    class Engine:
        max_side = 6000

        def recognize(self, images):
            assert events[-1].endswith("OCR wird ausgeführt")
            return [OcrPage() for _ in images]

        def recognize_orientation(self, images):
            assert events[-1].endswith("Textausrichtung wird geprüft")
            assert not cancelling
            return [OcrPage() for _ in images]

    settings = {"ocr_text_mode": "always", "ocr_check_text_orientation": True,
                "scan_scope": "range", "page_start": 2, "page_end": 4}
    pages = list(ocr_text_search.read_document(path, ".pdf", settings, Engine(), tmp_path, check, progress=report))

    assert [page.number for page in pages] == [2, 3, 4]
    assert events == [
        "Seiten 2 bis 3: Vorbereitung", "Seiten 2 bis 3: OCR wird ausgeführt",
        "Seite 2: Textausrichtung wird geprüft", "Seite 3: Textausrichtung wird geprüft",
        "Seite 4: Vorbereitung", "Seite 4: OCR wird ausgeführt", "Seite 4: Textausrichtung wird geprüft",
    ]

    events.clear()
    cancelling = True
    with pytest.raises(ScenarioCancelled, match="during orientation"):
        list(ocr_text_search.read_document(path, ".pdf", settings, Engine(), tmp_path, check, progress=report))
