"""Offline qpdf/Poppler integration and detached PDF/A metadata are independent."""
from __future__ import annotations

from io import BytesIO
import sys
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from app.pdf_analysis_levels import PDF_ATTACHMENT_COLUMNS, pdf_attachment_output, pdf_depth, pdf_result_columns
from app.pdf_embedded_inspection import analyse_attachments
from app.pdf_external_tools import (
    _font_counts, _image_dpi, _info_values, _run, examine_pdf_externally,
    find_pdf_tool, selected_pdf_tools,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import infer_step_schema, output_schemas_for_step, recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.system_columns import service_column_name
from app.texts_de import task_output_values
from app.core.execution import StepOutcome
from app.tasks.pdf_runtime import _pdf_analysis_worker


def _pdf_with_xmp(profile_part: int = 2, conformance: str = "U") -> bytes:
    doc = PdfWriter()
    doc.add_blank_page(width=260, height=180)
    xml = (f'<?xml version="1.0"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
           f'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           f'<rdf:Description rdf:about="" xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/" '
           f'pdfaid:part="{profile_part}" pdfaid:conformance="{conformance}"/>'
           f'</rdf:RDF></x:xmpmeta>').encode()
    metadata = DecodedStreamObject()
    metadata.set_data(xml)
    metadata.update({NameObject('/Type'): NameObject('/Metadata'), NameObject('/Subtype'): NameObject('/XML')})
    doc._root_object[NameObject('/Metadata')] = doc._add_object(metadata)
    buf = BytesIO()
    doc.write(buf)
    return buf.getvalue()


def _host_pdf(path: Path) -> None:
    host = PdfWriter()
    host.add_blank_page(width=260, height=180)
    host.add_attachment("Eingebettete-Rechnung.pdf", _pdf_with_xmp(2, "U"))
    host.add_attachment("Import.xml", b'<?xml version="1.0"?><root/>')
    host.write(path)


def test_inspection_levels_keep_legacy_results_at_standard_depth():
    step = {"type": "pdf_page_count", "output": "pdfcheck", "settings": {"pdf_analysis_depth": 5}}
    assert pdf_depth({}) == 1
    assert len(pdf_result_columns({})) < len(pdf_result_columns(step["settings"]))
    assert pdf_attachment_output(step) == "pdfcheck__Anlagen"
    step["settings"]["pdf_analysis_depth"] = 3
    assert pdf_attachment_output(step) == ""
    assert service_column_name("Seitenanzahl") in infer_step_schema(step, {})
    assert service_column_name("QPDF-Prüfstatus") in infer_step_schema(step, {})
    step["settings"]["pdf_analysis_depth"] = 5
    assert output_schemas_for_step(step, infer_step_schema(step, {}), {})["pdfcheck__Anlagen"] == list(PDF_ATTACHMENT_COLUMNS)


def test_pdf_card_outputs_match_actual_result_tables():
    settings = {"pdf_analysis_depth": 5}
    assert task_output_values("pdf_page_count", settings, result_text="PDF-Hauptdokumente") == [
        "PDF-Hauptdokumente", "PDF-Anlagen",
    ]
    settings["pdf_analysis_depth"] = 4
    assert task_output_values("pdf_page_count", settings, result_text="PDF-Hauptdokumente") == [
        "PDF-Hauptdokumente",
    ]


def test_missing_qpdf_and_pdfsig_statuses_are_in_every_failed_pdf_row(tmp_path):
    missing_pdf = tmp_path / "bad.pdf"
    missing_pdf.write_bytes(b"not a PDF")
    row, success, warning, attachments = _pdf_analysis_worker((
        str(missing_pdf),
        {"pdf_analysis_depth": 5, "_resolved_tools": {"qpdf": "", "pdfsig": ""}},
    ))
    assert not success and warning
    assert not attachments
    assert row[service_column_name("QPDF-Prüfstatus")] == "Nicht verfügbar"
    assert row[service_column_name("Signaturprüfung")] == "Nicht verfügbar"
    assert row[service_column_name("Lesestatus")] == "Fehler"


def test_qpdf_present_but_base_reader_failed_is_not_reported_as_ok(tmp_path):
    missing_pdf = tmp_path / "bad.pdf"
    missing_pdf.write_bytes(b"not a PDF")
    row, success, warning, attachments = _pdf_analysis_worker((
        str(missing_pdf),
        {"pdf_analysis_depth": 2, "_resolved_tools": {"qpdf": "/tools/qpdf.exe"}},
    ))
    assert not attachments
    assert not success and warning
    assert row[service_column_name("QPDF-Prüfstatus")] == "Nicht durchgeführt"


def test_pdf_with_embedded_pdf_reports_parent_and_child_profiles_separately(tmp_path):
    path = tmp_path / "Hauptdokument.pdf"
    _host_pdf(path)
    worker_settings = {"pdf_analysis_depth": 5, "_resolved_tools": {"qpdf": "", "pdfinfo": "", "pdffonts": "", "pdfimages": "", "pdfsig": ""}}
    row, success, warning, attachments = _pdf_analysis_worker((str(path), worker_settings))
    assert success and not warning
    assert row[service_column_name("PDF/A-Hauptdokument laut XMP")] == ""
    assert row[service_column_name("QPDF-Prüfstatus")] == "Nicht verfügbar"
    assert row[service_column_name("Poppler-Prüfstatus")] == "Nicht verfügbar"
    assert row[service_column_name("PDF/A-Anlagen laut XMP")] == "PDF/A-2u"
    assert row[service_column_name("Anzahl PDF-Anlagen")] == 1
    assert len(attachments) == 2
    assert all(item[service_column_name("Vollständiger Pfad Hauptdokument")] == str(path) for item in attachments)
    child = next(item for item in attachments if item[service_column_name("Dateityp")] == "PDF")
    assert child[service_column_name("PDF/A-Profil Anlage laut XMP")] == "PDF/A-2u"
    assert child[service_column_name("PDF-Version Anlage")].startswith("1.")
    assert child[service_column_name("Anlagenstatus")] == "Deklaration gelesen"
    assert next(item for item in attachments if item[service_column_name("Dateityp")] == "XML")[service_column_name("Anlagenstatus")] == "Typ erkannt"


def test_main_document_with_xmp_may_claim_profile_without_validation(tmp_path):
    path = tmp_path / "claim.pdf"
    path.write_bytes(_pdf_with_xmp(3, "B"))
    row, success, warning, attachments = _pdf_analysis_worker((str(path), {"pdf_analysis_depth": 5, "_resolved_tools": {}}))
    assert success and not warning and not attachments
    assert row[service_column_name("PDF/A-Hauptdokument laut XMP")] == "PDF/A-3b"
    assert "Konform" not in str(row)
    assert row[service_column_name("Anlagen-Prüfstatus")] == "Keine Anlagen"


def test_optional_external_tools_unavailable_never_break_standard_pdf(tmp_path):
    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(_pdf_with_xmp())
    row, success, warning = _pdf_analysis_worker(str(pdf))
    assert success and not warning
    assert row[service_column_name("Deklarierter PDF-Standard")] == "PDF/A-2u"
    assert service_column_name("QPDF-Prüfstatus") not in row


def test_tool_resolution_prefers_local_portable_tools_and_manual_path(tmp_path, monkeypatch):
    tools = tmp_path / "Tools" / "qpdf" / "bin"
    tools.mkdir(parents=True)
    local = tools / "qpdf.exe"
    local.write_bytes(b"offline")
    monkeypatch.setattr("app.pdf_external_tools._install_roots", lambda: [tmp_path])
    monkeypatch.setattr("app.pdf_external_tools.shutil.which", lambda _name: None)
    assert find_pdf_tool("qpdf") == local
    assert find_pdf_tool("qpdf", "manual", str(tools)) == local
    assert find_pdf_tool("qpdf", "manual", str(tmp_path / "missing")) is None
    assert selected_pdf_tools({"pdf_analysis_depth": 1}) == {}
    assert selected_pdf_tools({"pdf_analysis_depth": 2, "qpdf_mode": "manual", "qpdf_path": str(tools)}) == {"qpdf": str(local)}


def test_qpdf_poppler_exit_codes_and_information_parsing(tmp_path):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF-1.7\n")
    fonts = """name      type   encoding    emb sub uni object ID
----------------------
Arial TrueType WinAnsi no no no 5 0
Fake Type1 WinAnsi yes yes yes 6 0
"""
    images = """page num type width height color comp bpc enc interp objectID x-ppi y-ppi size ratio
 1 0 image 300 300 rgb 3 8 jpeg no 12 0 150 300 120K 4%
"""
    assert _font_counts(fonts) == (2, 1, 1)
    assert _image_dpi(images) == (1, 150, 300)
    assert _info_values("Tagged: yes\nForm: AcroForm\nJavaScript: no\n") == {
        "tagged": "yes", "form": "AcroForm", "javascript": "no",
    }

    def fake_run(_path, args, seconds=90):
        _ = seconds
        key = _path.split("/")[-1]
        return {
            "qpdf.exe": ("File is not linearized", "xref warning", 3),
            "pdfinfo.exe": ("Tagged: yes\nForm: AcroForm\nJavaScript: no", "", 0),
            "pdffonts.exe": (fonts, "", 0),
            "pdfimages.exe": (images, "", 0),
            "pdfsig.exe": ("Signature #1:\nSignature #2:", "", 0),
        }[key]

    with patch("app.pdf_external_tools._run", side_effect=fake_run):
        results = examine_pdf_externally(path, {
            "pdf_analysis_depth": 5,
            "_resolved_tools": {name: f"/tools/{name}.exe" for name in ("qpdf", "pdfinfo", "pdffonts", "pdfimages", "pdfsig")},
        })
    assert results[service_column_name("QPDF-Prüfstatus")] == "Warnung"
    assert results[service_column_name("QPDF-Meldungen")] == "xref warning"
    assert results[service_column_name("QPDF-linearisiert")] == "Nein"
    assert results[service_column_name("Poppler-Prüfstatus")] == "OK"
    assert results[service_column_name("Anzahl Schriftarten")] == 2
    assert results[service_column_name("Nicht eingebettete Schriftarten")] == 1
    assert results[service_column_name("Minimale Bildauflösung (DPI)")] == 150
    assert results[service_column_name("Maximale Bildauflösung (DPI)")] == 300
    assert results[service_column_name("Anzahl Signaturen")] == 2


def test_advanced_analysis_produces_real_related_table_without_duplicate_parent(tmp_path):
    pdf = tmp_path / "Haupt.pdf"
    _host_pdf(pdf)
    root = tmp_path / "scenario"
    paths = AppPaths(root, root / "data", root / "data/scenarios", root / "data/logs", True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    step = {
        "id": "s1", "name": "Analyse", "type": "pdf_page_count", "output": "haupt",
        "inputs": {},
        "settings": {"source_directory": str(tmp_path), "recursive": False,
                     "pdf_analysis_depth": 5, "qpdf_mode": "manual", "qpdf_path": str(tmp_path / "missing"),
                     "poppler_mode": "manual", "poppler_path": str(tmp_path / "missing")},
    }
    scenario = {"id": "pdf7302", "name": "Dokument", "steps": [step], "options": {}}
    recalculate_scenario_schemas(scenario)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, scenario, run_id="pdf7302")
    try:
        result = runner._pdf_page_count(step)
        assert isinstance(result, StepOutcome)
        assert result.value.row_count == 1
        assert list(result.extras) == ["haupt__Anlagen"]
        assert result.extras["haupt__Anlagen"].row_count == 2
        parent = runner._table_head(result.value, 10)
        assert len(parent) == 1
        assert parent.iloc[0][service_column_name("PDF/A-Anlagen laut XMP")] == "PDF/A-2u"
        annex = runner._table_head(result.extras["haupt__Anlagen"], 10)
        assert len(annex) == 2
        assert service_column_name("Anlage") in annex.columns
        assert "Konform" not in str(annex)
    finally:
        runner.close()


def test_external_tool_output_is_bounded_and_streamed_to_temporary_files():
    stdout, stderr, status = _run(sys.executable, ["-c", "print('Tagged: yes')"], 20)
    assert status == 0 and "Tagged: yes" in stdout and not stderr
    large = "import os; os.write(1, b'x' * (8 * 1024 * 1024 + 1))"
    stdout, stderr, status = _run(sys.executable, ["-c", large], 20)
    assert status is None and not stdout
    assert "8 MiB" in stderr
