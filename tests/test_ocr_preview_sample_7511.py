from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

import pymupdf
import pytest

from app import ocr_text_search
from app.models import new_scenario, new_step
from app.ocr_backends import OcrPage, TextLine
from app.ocr_text_search import TREFFER_NR
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import DATEINAME, SEITE, SEITENANZAHL
from app.tasks import ocr_runtime


def _make_pdf(path, pages):
    with pymupdf.open() as document:
        for _ in range(pages):
            page = document.new_page(width=100, height=100)
            page.insert_text((15, 30), "Rechnung")
        document.save(path)


@contextmanager
def _runtime(tmp_path, **settings):
    inputs = tmp_path / "sources"
    data = tmp_path / "data"
    paths = AppPaths(tmp_path, data, data / "scenarios", tmp_path / "logs", True)
    for directory in (inputs, paths.scenarios_dir, paths.logs_dir):
        directory.mkdir(parents=True)
    repository = ScenarioRepository(paths)
    scenario = new_scenario("OCR-Vorschau")
    step = new_step("ocr_text_search", {
        "source_directory": str(inputs),
        "ocr_text_mode": "always",
        "ocr_search_terms": "Rechnung",
        **settings,
    })
    step["output"] = "Suchergebnis"
    scenario["steps"] = [step]
    runner = ScenarioRunner(repository, paths, scenario)
    try:
        yield runner, inputs, step, repository.results_dir(scenario["id"])
    finally:
        runner.close()


def _record_ocr(monkeypatch, *, text="Andere Wörter"):
    raster_pages = []
    ocr_pages = []
    original_raster = ocr_text_search._pdf_raster

    def measure_raster(page, *args, **kwargs):
        raster_pages.append(page.number + 1)
        return original_raster(page, *args, **kwargs)

    class Engine:
        max_side = 6000

        def __init__(self, **_settings):
            pass

        def recognize(self, images):
            ocr_pages.extend(int(image.path.stem.rsplit("-", 1)[1]) for image in images)
            return [OcrPage((TextLine(text, (10, 10, 80, 20)),), "Test-OCR") for _image in images]

    monkeypatch.setattr(ocr_text_search, "_pdf_raster", measure_raster)
    monkeypatch.setattr(ocr_runtime, "LocalOcr", Engine)
    return raster_pages, ocr_pages


@pytest.mark.parametrize("archive_source", [False, True])
def test_ocr_preview_caps_actual_raster_pages_across_documents_without_hits(tmp_path, monkeypatch, archive_source):
    raster_pages, ocr_pages = _record_ocr(monkeypatch)
    with _runtime(
        tmp_path, ocr_result_mode="occurrence", ocr_page_text_mode="table",
        scan_scope="range", page_start=3, page_end=6,
    ) as (runner, inputs, step, results):
        source = tmp_path if archive_source else inputs
        files = [source / name for name in ("01.pdf", "02.pdf")]
        for path, page_count in zip(files, (6, 10), strict=True):
            _make_pdf(path, page_count)
        if archive_source:
            with ZipFile(inputs / "Quellen.zip", "w") as archive:
                for path in files:
                    archive.write(path, f"Dokumente/{path.name}")

        preview = runner.preview(step["id"])

        assert preview["status"] == "success", preview.get("error")
        assert preview["rows"] == 0
        assert raster_pages == ocr_pages == [3, 4, 5, 6, 3, 4]
        assert preview["ocr_preview_page_limit"] == 6
        text = runner.values["Suchergebnis__Seitentext"].iloc[:]
        assert list(text[[DATEINAME, SEITE, SEITENANZAHL]].itertuples(index=False, name=None)) == [
            ("01.pdf", 3, 6), ("01.pdf", 4, 6), ("01.pdf", 5, 6), ("01.pdf", 6, 6),
            ("02.pdf", 3, 10), ("02.pdf", 4, 10),
        ]
        assert not results.exists()


def test_ocr_preview_keeps_row_limit_and_does_not_publish_txt(tmp_path, monkeypatch):
    raster_pages, ocr_pages = _record_ocr(monkeypatch, text="Rechnung Rechnung Rechnung")
    with _runtime(tmp_path, ocr_result_mode="occurrence", ocr_page_text_mode="txt") as (
        runner, inputs, step, results,
    ):
        _make_pdf(inputs / "Bericht.pdf", 10)

        preview = runner.preview(step["id"], row_limit=2)

        assert preview["status"] == "success", preview.get("error")
        assert preview["ocr_preview_page_limit"] == 6
        assert preview["rows"] == 2
        rows = runner.values["Suchergebnis"].iloc[:]
        assert list(rows[[SEITE, TREFFER_NR]].itertuples(index=False, name=None)) == [(1, 1), (1, 2)]
        assert raster_pages == ocr_pages and len(ocr_pages) <= 6
        assert not results.exists()


@pytest.mark.parametrize("full_preview", [False, True])
def test_full_reference_preview_and_real_run_keep_all_selected_pages(tmp_path, monkeypatch, full_preview):
    raster_pages, ocr_pages = _record_ocr(monkeypatch, text="Rechnung")
    with _runtime(tmp_path, ocr_page_text_mode="txt") as (runner, inputs, step, results):
        _make_pdf(inputs / "Bericht.pdf", 8)

        if full_preview:
            result = runner.preview(step["id"], row_limit=2, full_file_references=True)
        else:
            result = runner.run()

        assert result["status"] == "success", result.get("error")
        assert not result.get("ocr_preview_page_limit")
        assert raster_pages == list(range(1, 9))
        assert sorted(ocr_pages) == list(range(1, 9))
        assert runner.values["Suchergebnis"].row_count == 8
        if full_preview:
            assert len(result["preview_frame"]) == 2
            assert not results.exists()
        else:
            output, = map(Path, result["result_files"])
            assert sorted(path.name for path in (output / "Bericht").glob("*.txt")) == [
                f"{number:04}.txt" for number in range(1, 9)
            ]


def test_native_text_preview_still_uses_the_normal_row_budget(tmp_path, monkeypatch):
    raster_pages, ocr_pages = _record_ocr(monkeypatch)
    with _runtime(tmp_path, ocr_text_mode="native") as (runner, inputs, step, _results):
        _make_pdf(inputs / "Bericht.pdf", 8)

        preview = runner.preview(step["id"], row_limit=7)

        assert preview["status"] == "success", preview.get("error")
        assert not preview.get("ocr_preview_page_limit")
        assert preview["rows"] == 7
        assert raster_pages == ocr_pages == []
