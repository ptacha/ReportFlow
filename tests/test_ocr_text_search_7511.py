from __future__ import annotations

import os
from pathlib import Path
import struct
import sys
from zipfile import ZipFile

import pandas as pd
import pymupdf
import pytest

from app.core.execution import ScenarioCancelled, StepOutcome
from app.ocr_backends import LocalOcr, OcrPage, OcrUnavailable, TextLine, _run_ocr
from app.ocr_text_search import (
    ANZAHL_TREFFER, KATEGORIE, OCR_PAGE_TEXT_COLUMNS, OCR_PHRASE_LABEL, OCR_REGEX_LABEL, OCR_SEARCH_COLUMNS,
    OCR_SEARCH_MODES, SEITENTEXT,
    SUCHBEGRIFF, TEXTAUSSCHNITT, TEXTQUELLE, TREFFER_NR, SearchableText, make_rule, ocr_context_lengths, ocr_result_columns,
    page_text, read_document, validate_ocr_settings,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import LESESTATUS, SEITE, SEITENANZAHL, VOLLSTAENDIGER_PFAD


def _check():
    pass


def _write_pdf(path: Path, *page_lines: str) -> None:
    with pymupdf.open() as document:
        for text in page_lines:
            page = document.new_page()
            if text:
                page.insert_text((45, 70), text, fontsize=19)
        document.save(path)


def test_modes_normalize_text_preserve_matches_and_count_without_boundaries_for_substrings():
    searchable = SearchableText("Ihre Rechnung, Schlussrechnung und RE-00123.\nZah-\nlung innerhalb\nvon 30 Tagen.\nRechnung! Rechnung.")
    assert searchable.match(make_rule("Rechnung", "Ganzes Wort"), _check)[0] == 3
    assert searchable.match(make_rule("Rechnung", "substring"), _check)[0] == 4
    phrase = make_rule("Zahlung innerhalb von 30 Tagen", "phrase")
    assert searchable.match(phrase, _check)[0] == 1
    assert "Zah- lung" in searchable.match(phrase, _check)[1]
    assert searchable.match(make_rule(r"RE-\d{5}", "regex"), _check)[0] == 1
    assert searchable.match(make_rule("rechnung", "word", case_sensitive=True), _check)[0] == 0
    assert searchable.match(make_rule("(?=Rechnung)", "regex"), _check)[0] == 0
    assert SearchableText("Mu\u0308llerstraße").match(make_rule("Müllerstraße", "word"), _check)[0] == 1


@pytest.mark.parametrize("mode", ["phrase", "Wortgruppe", OCR_PHRASE_LABEL])
def test_phrase_requires_neighboring_words_in_order_with_whitespace_between_them(mode):
    searchable = SearchableText(
        "Zahlung sofort innerhalb von 30 Tagen.\n"
        "Innerhalb von 30 Tagen Zahlung.\n"
        "Anzahlung innerhalb von 30 Tagen.\n"
        "Zahlung, innerhalb von 30 Tagen.\n"
        "ZAHLUNG\ninnerhalb  von 30\tTagen."
    )
    rule = make_rule("Zahlung innerhalb von 30 Tagen", mode)

    assert OCR_SEARCH_MODES[rule.mode] == "Wortgruppe"
    assert searchable.match(rule, _check)[0] == 1


@pytest.mark.parametrize("mode", ["regex", "Regulärer Ausdruck", OCR_REGEX_LABEL])
def test_regex_mode_accepts_display_label_and_preserves_the_canonical_result(mode):
    rule = make_rule(r"\bRE-\d{5}\b", mode)

    assert OCR_SEARCH_MODES[rule.mode] == "Regulärer Ausdruck"
    assert SearchableText("RE-00123, re-00456, RE-001234").match(rule, _check)[0] == 2


def test_validation_rejects_invalid_regex_and_accepts_legacy_ocr_settings():
    with pytest.raises(ValueError, match="regulärer Ausdruck"):
        validate_ocr_settings({"ocr_search_terms": "[", "ocr_search_mode": "regex"})
    for engine in ("windows", "auto", "tesseract", "old-provider"):
        validate_ocr_settings({"ocr_engine": engine, "ocr_language": "deu+eng"}, rules_selected=True)
    with pytest.raises(ValueError, match="Ausgabemodus"):
        validate_ocr_settings({"ocr_result_mode": "unknown"}, rules_selected=True)


def test_occurrences_merge_native_and_unwrapped_matches_in_text_order():
    searchable = SearchableText("Erste Rechnung. " + "x" * 60 + "\nZweite Rech-\nnung. "
                               + "y" * 60 + "\nDritte Rechnung.")
    rule = make_rule("Rechnung", "word")
    snippets = list(searchable.matching_snippets(rule, _check))
    assert len(snippets) == 3
    assert "Erste Rechnung." in snippets[0]
    assert "Zweite Rech- nung." in snippets[1]
    assert "Dritte Rechnung." in snippets[2]
    assert searchable.match(rule, _check) == (3, snippets[0])
    assert list(searchable.matching_snippets(make_rule("(?=Rechnung)", "regex"), _check)) == []


def test_hit_context_defaults_to_50_and_preserves_full_match_with_configured_lengths():
    term = "X" * 350
    text = "a" * 60 + term + "b" * 60
    rule = make_rule(r"X{350}", "regex")

    assert ocr_context_lengths({}) == (50, 50)
    assert ocr_context_lengths({"ocr_context_after": 0}) == (50, 0)
    assert ocr_context_lengths({"ocr_context_before": 0, "ocr_context_after": 500}) == (0, 500)
    assert SearchableText(text).match(rule, _check) == (1, "a" * 50 + term + "b" * 50)
    assert SearchableText(text, context_before=1, context_after=0).match(rule, _check) == (1, "a" + term)
    assert list(SearchableText(text, context_before=0, context_after=0).matching_snippets(rule, _check)) == [term]


def test_hit_context_keeps_character_offsets_across_line_breaks_and_page_limits():
    rule = make_rule("Treffer", "word")
    searchable = SearchableText("Treffer\nAB\tC\nTreffer", context_before=3, context_after=2)
    assert list(searchable.matching_snippets(rule, _check)) == ["Treffer A", " C Treffer"]


@pytest.mark.parametrize("value", [-1, 501, True, 1.5, None, "abc"])
def test_ocr_context_validation_rejects_values_that_are_not_in_range(value):
    with pytest.raises(ValueError, match="Kontext"):
        validate_ocr_settings({"ocr_context_before": value}, rules_selected=True)


def test_folder_zip_and_rules_generate_page_rows_and_distinguish_unknown_from_no_hit(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    pdf = tmp_path / "akte.pdf"
    _write_pdf(pdf, "Rechnung RE-00123. Rechnung", "Inhaltsverzeichnis", "")
    with ZipFile(inputs / "belege.zip", "w") as archive:
        archive.write(pdf, "innen/akte.pdf")
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths, {"id": "ocr_text_test", "steps": [], "options": {}})
    runner.values["regeln"] = pd.DataFrame({"Suchbegriff": ["Rechnung", "RE-00123"],
                                           "Suchart": ["Ganzes Wort", "substring"], "Kategorie": ["Stichwort", "Kennung"]})
    step = {"type": "ocr_text_search", "output": "treffer", "inputs": {"rules": "regeln"},
            "settings": {"source_directory": str(inputs), "ocr_text_mode": "native", "ocr_include_page_text": True}}
    try:
        outcome = runner._execute_step(step)
        assert isinstance(outcome, StepOutcome)
        rows = outcome.value.iloc[:]
        texts = outcome.extras["treffer__Seitentext"].iloc[:]
    finally:
        runner.close()
    assert list(rows.columns) == list(OCR_SEARCH_COLUMNS)
    assert list(texts.columns) == list(OCR_PAGE_TEXT_COLUMNS)
    assert rows[SUCHBEGRIFF].tolist() == ["Rechnung", "RE-00123"] * 3
    assert rows[SEITE].tolist() == [1, 1, 2, 2, 3, 3]
    assert rows[SEITENANZAHL].tolist() == [3] * 6
    assert rows[KATEGORIE].tolist() == ["Stichwort", "Kennung"] * 3
    assert rows[ANZAHL_TREFFER].iloc[:4].tolist() == [2, 1, 0, 0]
    assert rows[ANZAHL_TREFFER].iloc[4:].isna().all()
    assert rows[LESESTATUS].tolist() == ["Treffer", "Treffer", "Kein Treffer", "Kein Treffer", "Nicht geprüft", "Nicht geprüft"]
    assert rows[TEXTQUELLE].iloc[0] == "PDF-Textschicht"
    assert all("belege.zip" in path and path.endswith("akte.pdf") for path in rows[VOLLSTAENDIGER_PFAD])
    assert texts[SEITENTEXT].tolist() == ["Rechnung RE-00123. Rechnung", "Inhaltsverzeichnis", ""]


def test_occurrence_rows_include_only_hits_and_preserve_page_text_and_warnings(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    _write_pdf(inputs / "akte.pdf", "Erste Rechnung.\nAbsatz ohne weitere Stichworte oder Kennungen.\n"
               "Zweite Rechnung Kennung.\nEin weiterer Absatz ohne relevantes Stichwort.\n"
               "Dritte Rechnung.", "Inhaltsverzeichnis", "", "Vierte Rechnung.")
    (inputs / "defekt.pdf").write_bytes(b"not a PDF")
    paths = AppPaths(tmp_path, tmp_path / "data", tmp_path / "data/scenarios", tmp_path / "logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir()
    runner = ScenarioRunner(ScenarioRepository(paths), paths, {"id": "ocr_occurrence_test", "steps": [], "options": {}})
    runner.chunk_size = 2
    runner.values["regeln"] = pd.DataFrame({"Suchbegriff": ["Rechnung", "Kennung"],
                                           "Kategorie": ["Stichwort", "Kennung"]})
    settings = {"source_directory": str(inputs), "ocr_text_mode": "native", "ocr_include_page_text": True,
                "ocr_context_before": 0, "ocr_context_after": 1}
    step = {"type": "ocr_text_search", "output": "treffer", "inputs": {"rules": "regeln"}}
    try:
        grouped_outcome = runner._execute_step({**step, "settings": settings})
        grouped = grouped_outcome.value.iloc[:]
        occurrence_settings = {**settings, "ocr_result_mode": "occurrence"}
        previous_warnings = len(runner.warnings)
        occurrence_outcome = runner._execute_step({**step, "settings": occurrence_settings})
        occurrences = occurrence_outcome.value.iloc[:]
        texts = occurrence_outcome.extras["treffer__Seitentext"].iloc[:]
        warnings = runner.warnings[previous_warnings:]
        text_only = runner._execute_step({**step, "inputs": {}, "settings": occurrence_settings})
        assert text_only.value.iloc[:].empty
        assert list(text_only.value.columns) == list(ocr_result_columns(occurrence_settings))
        assert text_only.extras["treffer__Seitentext"].iloc[:].equals(texts)
    finally:
        runner.close()

    assert list(grouped.columns) == list(OCR_SEARCH_COLUMNS)
    assert list(occurrences.columns) == list(ocr_result_columns(occurrence_settings))
    assert str(occurrences[TREFFER_NR].dtype) == "Int64"
    assert occurrences[TREFFER_NR].tolist() == [1, 2, 3, 1, 1]
    assert occurrences[SEITE].tolist() == [1, 1, 1, 1, 4]
    assert occurrences[SUCHBEGRIFF].tolist() == ["Rechnung", "Rechnung", "Rechnung", "Kennung", "Rechnung"]
    assert occurrences[ANZAHL_TREFFER].tolist() == [1] * 5
    assert occurrences[ANZAHL_TREFFER].sum() == grouped[ANZAHL_TREFFER].sum()
    assert occurrences[TEXTAUSSCHNITT].tolist() == ["Rechnung.", "Rechnung ", "Rechnung.", "Kennung.", "Rechnung."]
    assert grouped[TEXTAUSSCHNITT].iloc[0] == "Rechnung."
    assert occurrences[LESESTATUS].tolist() == ["Treffer"] * 5
    assert set(grouped[LESESTATUS]) == {"Treffer", "Kein Treffer", "Nicht geprüft", "Fehler"}
    assert set(texts[LESESTATUS]) == {"Geprüft", "Nicht geprüft", "Fehler"}
    assert any("defekt.pdf" in warning for warning in warnings)
    assert any("Keine brauchbare PDF-Textschicht" in warning for warning in warnings)


def _mixed_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "gemischt.pdf"
    with pymupdf.open() as source, pymupdf.open() as output:
        scan = source.new_page(width=540, height=600)
        scan.insert_text((46, 110), "Auftragsnummer und Rechnung", fontsize=23)
        page = output.new_page()
        page.insert_text((46, 60), "Pruefbericht", fontsize=18)
        page.insert_image(pymupdf.Rect(0, 80, 540, 680), pixmap=scan.get_pixmap(dpi=150))
        output.save(path)
    return path


def test_mixed_pdf_ocr_detects_body_and_deduplicates_native_header(tmp_path):
    path = _mixed_pdf(tmp_path)
    class Backend:
        max_side = 6000
        calls = 0
        def recognize(self, images):
            assert all(image.path.is_file() for image in images)
            self.calls += len(images)
            return [OcrPage((TextLine("Pruefbericht", (196, 194, 595, 251)),
                             TextLine("Auftragsnummer und Rechnung", (196, 705, 1190, 780))), "Windows OCR", "de-DE")
                    for _image in images]
    backend = Backend()
    native = list(read_document(path, ".pdf", {"ocr_text_mode": "native"}, backend, tmp_path, _check))[0]
    assert native.result.status == "Teilweise geprüft"
    assert page_text(native.result) == "Pruefbericht"
    assert backend.calls == 0
    auto = list(read_document(path, ".pdf", {}, backend, tmp_path, _check))[0]
    assert backend.calls == 1
    assert page_text(auto.result) == "Pruefbericht\nAuftragsnummer und Rechnung"
    assert auto.result.source == "PDF-Textschicht + Windows OCR"


def test_unavailable_ocr_preserves_native_header_and_never_looks_like_no_match(tmp_path):
    class MissingBackend:
        @property
        def max_side(self):
            raise OcrUnavailable("Sprachmodell fehlt")

        def recognize(self, images):
            assert not images
            return []

    backend = MissingBackend()
    path = _mixed_pdf(tmp_path)
    mixed = list(read_document(path, ".pdf", {}, backend, tmp_path, _check))[0].result
    assert mixed.status == "Teilweise geprüft"
    assert mixed.message == "Sprachmodell fehlt"
    assert page_text(mixed) == "Pruefbericht"
    scan = tmp_path / "scan.pdf"
    _write_pdf(scan, "")
    unavailable = list(read_document(scan, ".pdf", {}, backend, tmp_path, _check))[0].result
    assert unavailable.status == "OCR nicht verfügbar"
    assert not page_text(unavailable)


def _two_image_tiff(path: Path) -> None:
    """Two little-endian uncompressed greyscale strips, without a Pillow dependency."""
    width = height = 80
    tags = 9
    size = 2 + tags * 12 + 4
    offsets = (8, 8 + size)
    data = bytearray(struct.pack("<2sHI", b"II", 42, offsets[0]))
    for index in range(2):
        data += struct.pack("<H", tags)
        for tag, kind, value in ((256, 4, width), (257, 4, height), (258, 3, 8), (259, 3, 1),
                                 (262, 3, 1), (273, 4, 8 + size * 2 + index * width * height),
                                 (277, 3, 1), (278, 4, height), (279, 4, width * height)):
            data += struct.pack("<HHII", tag, kind, 1, value)
        data += struct.pack("<I", offsets[1] if index == 0 else 0)
    data += bytes([9]) * (width * height) + bytes([247]) * (width * height)
    path.write_bytes(data)


def test_multipage_tiff_uses_real_page_numbers_and_range(tmp_path):
    from PySide6.QtGui import QImage

    path = tmp_path / "stapel.tiff"
    _two_image_tiff(path)
    class Backend:
        max_side = 6000
        def recognize(self, images):
            results = []
            for image in images:
                loaded = QImage(str(image.path))
                assert not loaded.isNull()
                level = loaded.pixelColor(20, 20).red()
                results.append(OcrPage((TextLine(str(level), (0, 0, 20, 10)),), "Test OCR", "de-DE"))
            return results
    backend = Backend()
    pages = list(read_document(path, ".tiff", {}, backend, tmp_path, _check))
    assert [(page.number, page.page_count, page_text(page.result)) for page in pages] == [(1, 2, "9"), (2, 2, "247")]
    pages = list(read_document(path, ".tiff", {"scan_scope": "range", "page_start": 2, "page_end": 5},
                               backend, tmp_path, _check))
    assert [page.number for page in pages] == [2]
    assert "begrenzt" in pages[0].result.message


@pytest.mark.skipif(os.name != "nt", reason="Windows OCR requires Windows")
def test_local_windows_ocr_process_reads_a_synthetic_mixed_page(tmp_path):
    backend = LocalOcr(engine="windows", app_dir=tmp_path, work_dir=tmp_path, check=_check)
    try:
        backend.max_side
    except OcrUnavailable as exc:
        pytest.skip(str(exc))
    path = _mixed_pdf(tmp_path)
    result = list(read_document(path, ".pdf", {}, backend, tmp_path, _check))[0].result
    assert result.status == ""
    assert result.source == "PDF-Textschicht + Windows OCR"
    assert result.language.split("-")[0].lower() in {"de", "en"}
    assert page_text(result).count("Pruefbericht") == 1
    assert "Auftragsnummer und Rechnung" in page_text(result)


@pytest.mark.skipif(os.name != "nt", reason="Windows OCR requires Windows")
def test_windows_ocr_accepts_unicode_work_directory_and_preserves_identifier(tmp_path):
    work_dir = tmp_path / "Prüfung с пробелом"
    work_dir.mkdir()
    backend = LocalOcr(work_dir=work_dir, check=_check)
    try:
        backend.max_side
    except OcrUnavailable as exc:
        pytest.skip(str(exc))
    path = tmp_path / "brief.pdf"
    _write_pdf(path, "Rechnung RE-00123 und Shipping address")
    result = list(read_document(path, ".pdf", {"ocr_text_mode": "always"}, backend, work_dir, _check))[0].result
    assert result.source == "Windows OCR"
    assert result.language.split("-")[0].casefold() in {"de", "en"}
    assert "RE-00123" in page_text(result)
    assert "Shipping address" in page_text(result)


def test_ocr_child_is_interrupted_between_poll_operations():
    count = 0
    def cancel():
        nonlocal count
        count += 1
        if count > 2:
            raise ScenarioCancelled("angehalten")
    with pytest.raises(ScenarioCancelled, match="angehalten"):
        _run_ocr([sys.executable, "-c", "import time; time.sleep(60)"], 90, cancel)
