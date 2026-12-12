from contextlib import closing

import pymupdf
import pytest

from app import ocr_pdf_renderer
from app.ocr_backends import LocalOcr, OcrRasterConfig, OcrUnavailable
from app.ocr_text_search import prepare_document


SETTINGS = {"ocr_text_mode": "always", "ocr_engine": "auto", "ocr_page_size": "a3",
            "scan_scope": "range", "page_start": 1, "page_end": 20, "ocr_pdf_dpi": 200,
            "ocr_check_text_margins": True, "ocr_check_text_orientation": True}
OVERSIZE = (1191, 1684)
SMALL = (101, 79)


def make_pdf(tmp_path, sizes):
    path = tmp_path / "source.pdf"
    with pymupdf.open() as document:
        for width, height in sizes:
            page = document.new_page(width=width, height=height)
            page.insert_text((24, 35), "Report Office")
        document.save(path)
    return path


def no_stop():
    pass


def plan(path, tmp_path, engine, monkeypatch, *, enabled=lambda: True):
    monkeypatch.setattr(ocr_pdf_renderer, "_fixed_local_drive", lambda _path: True)
    return list(ocr_pdf_renderer.defer_pdf_batches(
        path, SETTINGS, engine, 3, "planned", work_dir=tmp_path, check=no_stop, render_enabled=enabled,
    ))


class NoProbe:
    def __getattr__(self, name):
        raise AssertionError(f"Unexpected OCR probe: {name}")


class RasterEngine:
    max_side = 6000

    def __init__(self, *, prefers_bitmap_files=True):
        self.prefers_bitmap_files = prefers_bitmap_files
        self.selections = 0

    @property
    def raster_config(self):
        self.selections += 1
        return OcrRasterConfig(self.max_side, self.prefers_bitmap_files)


@pytest.mark.parametrize("with_logo", [False, True])
def test_profiled_auto_without_large_images_keeps_the_pdf_reader(tmp_path, monkeypatch, with_logo):
    settings = {**SETTINGS, "ocr_text_mode": "auto", "ocr_document_profile": "mixed", "scan_scope": "all"}
    path = tmp_path / "source.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=500)
        page.insert_text((35, 40), "The customer address is included in the invoice")
        if with_logo:
            logo = pymupdf.Pixmap(pymupdf.csGRAY, 64, 64, bytes([128]) * 64**2, False)
            page.insert_image(pymupdf.Rect(45, 70, 53, 78), pixmap=logo)
        document.save(path)
    monkeypatch.setattr(ocr_pdf_renderer, "_fixed_local_drive", lambda _path: True)
    (batch,) = list(ocr_pdf_renderer.defer_pdf_batches(
        path, settings, NoProbe(), 3, "planned", work_dir=tmp_path, check=no_stop, render_enabled=lambda: True,
    ))
    assert batch.pages[0].result.source == "PDF-Textschicht"
    assert batch.pages[0].image is None


def test_profiled_auto_can_defer_preparation_on_a_large_image(tmp_path, monkeypatch):
    settings = {**SETTINGS, "ocr_text_mode": "auto", "ocr_document_profile": "mixed", "scan_scope": "all"}
    path = tmp_path / "scan.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=500)
        image = pymupdf.Pixmap(pymupdf.csGRAY, 640, 800, bytes([240]) * (640 * 800), False)
        page.insert_image(page.rect, pixmap=image)
        document.save(path)
    monkeypatch.setattr(ocr_pdf_renderer, "_fixed_local_drive", lambda _path: True)
    engine = RasterEngine()
    (batch,) = list(ocr_pdf_renderer.defer_pdf_batches(
        path, settings, engine, 3, "planned", work_dir=tmp_path, check=no_stop, render_enabled=lambda: True,
    ))
    assert isinstance(batch, ocr_pdf_renderer.DeferredPdfBatch)
    assert batch.numbers == (1,)
    assert engine.selections == 1


def test_a3_all_selected_pages_skipped_without_starting_ocr(tmp_path, monkeypatch):
    path = make_pdf(tmp_path, [OVERSIZE] * 4)
    batches = plan(path, tmp_path, NoProbe(), monkeypatch)
    original = list(prepare_document(path, ".pdf", SETTINGS, NoProbe(), tmp_path, no_stop,
                                     batch_size=3, raster_prefix="legacy"))
    assert batches == original
    assert all(page.size_skipped and page.image is None for batch in batches for page in batch.pages)
    assert not list(tmp_path.glob("planned*"))


def test_a3_mixed_batch_keeps_original_geometry_and_size_skip(tmp_path, monkeypatch):
    path = make_pdf(tmp_path, [OVERSIZE] * 4 + [SMALL, OVERSIZE])
    monkeypatch.setattr(ocr_pdf_renderer, "_fixed_local_drive", lambda _path: True)
    planner = RasterEngine()
    batches = ocr_pdf_renderer.defer_pdf_batches(
        path, SETTINGS, planner, 3, "planned", work_dir=tmp_path, check=no_stop, render_enabled=lambda: True,
    )
    with closing(batches):
        skipped = next(batches)
        assert planner.selections == 0
        deferred = next(batches)
        assert planner.selections == 1
    assert all(page.size_skipped for page in skipped.pages)
    assert isinstance(deferred, ocr_pdf_renderer.DeferredPdfBatch)
    config = OcrRasterConfig(6000, True)
    actual = ocr_pdf_renderer.prepare_pdf_batch(deferred, SETTINGS, config, tmp_path, no_stop)
    original = list(prepare_document(path, ".pdf", SETTINGS, config, tmp_path, no_stop,
                                     batch_size=3, raster_prefix="legacy"))[-1]
    assert (actual.page_count, actual.selected, actual.warning, actual.last) == (
        original.page_count, original.selected, original.warning, original.last,
    )
    for left, right in zip(actual.pages, original.pages, strict=True):
        assert (left.number, left.size_skipped, left.result, left.margin_geometry, left.page_size) == (
            right.number, right.size_skipped, right.result, right.margin_geometry, right.page_size,
        )
        if left.image is not None:
            assert left.image.path.read_bytes() == right.image.path.read_bytes()

    class Unavailable(LocalOcr):
        def _select(self):
            raise OcrUnavailable("Test provider unavailable")

    engine = Unavailable(engine="windows", app_dir=tmp_path, work_dir=tmp_path, check=no_stop)
    with ocr_pdf_renderer.PdfRenderPool(SETTINGS, tmp_path, no_stop) as pool:
        with pytest.raises(ocr_pdf_renderer.PdfRendererUnavailable):
            pool.render(deferred, engine)
        assert not pool.enabled
    failed = ocr_pdf_renderer.prepare_pdf_batch(deferred, SETTINGS, engine, tmp_path, no_stop)
    assert [page.result.status for page in failed.pages] == ["Nicht geprüft", "OCR nicht verfügbar", "Nicht geprüft"]


def test_raster_configuration_is_selected_once(tmp_path, monkeypatch):
    engine = LocalOcr(engine="auto", app_dir=tmp_path, work_dir=tmp_path, check=no_stop)
    selections = iter((OcrRasterConfig(4800, True), OcrRasterConfig(6000, False)))
    monkeypatch.setattr(engine, "_select", lambda: next(selections))
    assert engine.raster_config == OcrRasterConfig(4800, True)
    assert engine.raster_config == OcrRasterConfig(6000, False)


def test_first_bridge_failure_disables_spawn_for_the_run(tmp_path, monkeypatch):
    path = make_pdf(tmp_path, [SMALL] * 4)
    engine = RasterEngine()
    jobs = plan(path, tmp_path, engine, monkeypatch)
    starts = []

    def fail_start(_settings, work_dir):
        starts.append(True)
        (work_dir / "planned-process-1.bmp").write_text("partial")
        raise OSError("Broken renderer")

    monkeypatch.setattr(ocr_pdf_renderer, "_RenderClient", fail_start)

    with ocr_pdf_renderer.PdfRenderPool(SETTINGS, tmp_path, no_stop) as pool:
        for job in jobs:
            with pytest.raises(ocr_pdf_renderer.PdfRendererUnavailable):
                pool.render(job, engine)
        assert len(starts) == 1
        assert not list(tmp_path.glob("*-process-*"))
        fallback = plan(path, tmp_path, engine, monkeypatch, enabled=lambda: pool.enabled)
        assert all(page.image.path.is_file() for batch in fallback for page in batch.pages)


def test_backend_without_raster_capability_prepares_batches_on_scheduler(tmp_path, monkeypatch):
    path = make_pdf(tmp_path, [OVERSIZE] * 3 + [SMALL] * 4)
    engine = RasterEngine(prefers_bitmap_files=False)
    batches = plan(path, tmp_path, engine, monkeypatch)
    assert not any(isinstance(batch, ocr_pdf_renderer.DeferredPdfBatch) for batch in batches)
    assert engine.selections == 1
    assert all(page.size_skipped for page in batches[0].pages)
    assert all(page.image.path.is_file() for batch in batches[1:] for page in batch.pages)


def test_backend_is_selected_after_acquiring_renderer_lease(tmp_path, monkeypatch):
    path = make_pdf(tmp_path, [SMALL])
    engine = RasterEngine()
    (job,) = plan(path, tmp_path, engine, monkeypatch)

    def unexpected_spawn(*_args):
        pytest.fail("An unsupported renderer backend must use the scheduler")

    monkeypatch.setattr(ocr_pdf_renderer, "_RenderClient", unexpected_spawn)
    with ocr_pdf_renderer.PdfRenderPool(SETTINGS, tmp_path, no_stop) as pool:
        get = pool.clients.get

        def acquire_after_fallback(*args, **kwargs):
            client = get(*args, **kwargs)
            engine.prefers_bitmap_files = False
            return client

        monkeypatch.setattr(pool.clients, "get", acquire_after_fallback)
        with pytest.raises(ocr_pdf_renderer.PdfRendererUnavailable):
            pool.render(job, engine)
        assert not pool.enabled


@pytest.mark.parametrize("change", ["backend", "disabled"])
def test_spawn_rechecks_renderer_and_backend_before_dispatch(tmp_path, monkeypatch, change):
    path = make_pdf(tmp_path, [SMALL])
    engine = RasterEngine()
    (job,) = plan(path, tmp_path, engine, monkeypatch)
    closed = []
    with ocr_pdf_renderer.PdfRenderPool(SETTINGS, tmp_path, no_stop) as pool:
        class Spawned:
            def __init__(self, *_args):
                if change == "backend":
                    engine.prefers_bitmap_files = False
                else:
                    pool._disabled.set()

            def render(self, *_args):
                pytest.fail("An invalid renderer cannot receive PDF work")

            def close(self, *, interrupt):
                closed.append(interrupt)

        monkeypatch.setattr(ocr_pdf_renderer, "_RenderClient", Spawned)
        with pytest.raises(ocr_pdf_renderer.PdfRendererUnavailable):
            pool.render(job, engine)
        assert closed == [True] and not pool.enabled
