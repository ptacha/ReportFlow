from dataclasses import replace
from pathlib import Path

import pytest

from app import ocr_backends
from app import ocr_text_search
from app.ocr_backends import LocalOcr, OcrImage, OcrPage, OcrUnavailable, TextLine


def test_windows_orientation_pass_adds_metadata_without_changing_search_text(tmp_path):
    calls = []

    class Windows:
        shares_orientation_ocr = True

        def recognize(self, images, *, orientation):
            calls.append(orientation)
            words = (TextLine("Rechnung", (1, 2, 21, 32)), TextLine("heute", (25, 2, 35, 32)))
            line = TextLine("Rechnung heute", (1, 2, 35, 32), words if orientation else ())
            return [OcrPage((line,), "Windows OCR", "de-DE", has_orientation_metadata=orientation)
                    for _image in images]

    engine = LocalOcr(work_dir=tmp_path, check=lambda: None)
    engine.backend = Windows()
    images = [OcrImage(Path("page.png"), 150)]
    search = engine.recognize(images)[0]
    metadata_search = engine.recognize_with_orientation_metadata(images)[0]
    orientation = engine.recognize_orientation(images)[0]

    assert calls == [False, True, True]
    assert metadata_search == orientation
    assert engine.windows_orientation_reader() is not None
    assert search.language == orientation.language == "de-DE"
    assert search.lines[0].text == orientation.lines[0].text == "Rechnung heute"
    assert search.lines[0].parts == ()
    assert [word.text for word in orientation.lines[0].parts] == ["Rechnung", "heute"]


def test_orientation_keeps_the_same_provider_when_one_angle_fails(tmp_path):
    class Backend:
        def recognize(self, images, *, orientation):
            assert orientation
            return [OcrPage(), OcrPage(status="Fehler")]

    engine = LocalOcr(engine="auto", app_dir=tmp_path, work_dir=tmp_path, check=lambda: None)
    backend = Backend()
    engine.backend = backend
    images = [OcrImage(Path("upright.png"), 150), OcrImage(Path("sideways.png"), 150)]

    assert [page.status for page in engine.recognize_orientation(images)] == ["", "Fehler"]
    assert engine.backend is backend


@pytest.mark.parametrize("engine_name", ["windows", "auto", "tesseract", "old-provider"])
def test_legacy_engine_option_uses_one_lazy_windows_probe(tmp_path, monkeypatch, engine_name):
    attempted = []

    def windows(*_args, **_kwargs):
        attempted.append("Windows OCR")
        raise OcrUnavailable("Kein deutsches oder englisches Sprachpaket")

    monkeypatch.setattr(ocr_backends, "_WindowsOcr", windows)
    images = [OcrImage(Path("page.png"), 150)]
    engine = LocalOcr(engine=engine_name, app_dir=tmp_path, work_dir=tmp_path, check=lambda: None)
    assert engine.recognize([]) == []
    assert attempted == []
    expected = OcrPage(status="OCR nicht verfügbar", message="Kein deutsches oder englisches Sprachpaket")
    assert engine.recognize(images) == [expected]
    assert engine.recognize(images) == [expected]
    assert attempted == ["Windows OCR"]


def _prepared_rasters(tmp_path):
    QImage = pytest.importorskip("PySide6.QtGui").QImage
    entries = []
    for number in (1, 2):
        path = tmp_path / f"document-{number}.png"
        image = QImage(10, 14, QImage.Format.Format_RGB32)
        image.fill(0xFFCCCCCC)
        assert image.save(str(path))
        entries.append(ocr_text_search._PreparedPage(number, image=OcrImage(path, 150)))
    return entries


@pytest.mark.parametrize("failed_decode", [False, True])
def test_windows_rotates_pdf_rasters_during_decode_with_file_fallback(tmp_path, failed_decode):
    calls = []

    class Windows:
        shares_orientation_ocr = True
        supports_bitmap_rotation = True

        def recognize(self, images, *, orientation, rotations=()):
            assert orientation
            assert all(image.path.is_file() for image in images)
            calls.append(([image.path.name for image in images], rotations))
            if rotations and failed_decode:
                return [OcrPage(status="Fehler") for _ in images]
            return [OcrPage(source="Windows OCR", language="de-DE", has_orientation_metadata=True)
                    for _ in images]

    entries = [replace(entry, image=replace(entry.image, pdf_raster=True)) for entry in _prepared_rasters(tmp_path)]
    batch = ocr_text_search.PreparedOcrBatch(entries, 2, 2, "", True, True)
    engine = LocalOcr(engine="windows", app_dir=tmp_path, work_dir=tmp_path, check=lambda: None)
    engine.backend = Windows()
    recognized = list(ocr_text_search.recognize_batch(batch, engine, lambda: None))

    assert all(page.result.source == page.orientation.source == "Windows OCR" for page in recognized)
    originals = ["document-1.png", "document-2.png"]
    assert calls[:2] == [(originals, ()), ([originals[0]] * 3 + [originals[1]] * 3, (90, 180, 270) * 2)]
    rotated_files = ["page-90.png", "page-180.png", "page-270.png"] * 2
    assert calls[2:] == ([(rotated_files, ())] if failed_decode else [])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fault", ["none", "request", "language"])
@pytest.mark.parametrize("parallel", [False, True])
def test_windows_batches_rotations_and_only_reuses_compatible_upright(tmp_path, monkeypatch, fault, parallel):
    calls = []

    class Windows:
        shares_orientation_ocr = True

        def recognize(self, images, *, orientation):
            assert orientation
            calls.append([image.path.name for image in images])
            assert all(image.path.is_file() for image in images)
            if len(calls) == 2 and fault == "request":
                raise RuntimeError("failed helper")
            language = "en-US" if fault == "language" and len(calls) >= 2 else "de-DE"
            return [
                OcrPage((TextLine(image.path.name, (0, 0, 10, 10)),), "Windows OCR", language,
                        has_orientation_metadata=True)
                for image in images
            ]

    entries = _prepared_rasters(tmp_path)
    entries[1] = ocr_text_search._PreparedPage(
        2, image=entries[1].image, result=OcrPage(source="PDF-Textschicht"),
    )
    batch = ocr_text_search.PreparedOcrBatch(entries, 2, 2, "", True, True)
    engine = LocalOcr(engine="windows", app_dir=tmp_path, work_dir=tmp_path, check=lambda: None, parallel=parallel)
    engine.backend = Windows()
    angle_reads = []

    def inspect_orientation(candidates):
        assert tuple(candidates) == (0, 90, 180, 270)
        assert len({candidate.language for candidate in candidates.values()}) == 1
        angle_reads.append(candidates)
        return ocr_text_search.OrientationFinding(0, "same provider")

    monkeypatch.setattr(ocr_text_search, "orientation_from_ocr", inspect_orientation)
    pages = list(ocr_text_search.recognize_batch(batch, engine, lambda: None))
    assert [page.number for page in pages] == [1, 2]
    assert [page.result.source for page in pages] == ["Windows OCR", "PDF-Textschicht"]
    assert [page.orientation.finding.rotation for page in pages] == [0, 0]
    assert calls[:2] == [
        ["document-1.png"],
        ["page-90.png", "page-180.png", "page-270.png",
         "document-2.png", "page-90.png", "page-180.png", "page-270.png"],
    ]
    if fault == "request":
        assert [len(call) for call in calls] == [1, 7, 4, 4]
    elif fault == "language":
        assert [len(call) for call in calls] == [1, 7, 4]
        assert angle_reads[0][0].language == "en-US"
    else:
        assert [len(call) for call in calls] == [1, 7]
        assert angle_reads[0][0] is pages[0].result
    assert list(tmp_path.iterdir()) == []


def test_unavailable_windows_metadata_preserves_primary_ocr_and_selected_provider(tmp_path):
    calls = []

    class Windows:
        shares_orientation_ocr = True

        def recognize(self, images, *, orientation):
            calls.append((len(images), orientation))
            second = OcrPage(status="Fehler") if orientation else OcrPage(source="Windows OCR", language="de-DE")
            if len(images) == 1:
                return [second]
            first = OcrPage(source="Windows OCR", language="de-DE", has_orientation_metadata=True)
            return [first, second]

    engine = LocalOcr(engine="auto", app_dir=tmp_path, work_dir=tmp_path, check=lambda: None)
    engine.backend = Windows()
    pages = engine.recognize_with_orientation_metadata([OcrImage(Path("page.png"), 150)] * 2)
    assert all(not page.status and page.source == "Windows OCR" for page in pages)
    assert [page.has_orientation_metadata for page in pages] == [True, False]
    assert calls == [(2, True), (1, False)]
    assert isinstance(engine.backend, Windows)
