"""PDF public result names share the service namespace across every depth."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter

from app.barcode_pdf import BarcodePageResult, BarcodeScanResult
from app.core.execution import StepOutcome
from app.paths import AppPaths
from app.pdf_analysis_levels import (
    PDF_ATTACHMENT_COLUMNS, PDF_EXTENDED_COLUMNS, PDF_EXTENDED_INTEGER_TYPES,
    PDF_IMAGE_CM_SIZE, PDF_IMAGE_DPI, PDF_IMAGE_PIXEL_SIZE, PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT,
    pdf_result_columns,
)
from app.pdf_external_tools import _info_values, examine_pdf_externally
from app.runner import ScenarioRunner
from app.schema import infer_step_schema, output_schemas_for_step
from app.storage import ScenarioRepository
from app.system_columns import (
    ANZAHL_BARCODES, BARCODE_WERT, DATEINAME, FEHLERMELDUNG, LESESTATUS,
    PDF_BARCODE_SCHEMA, SEITENANZAHL, VOLLSTAENDIGER_PFAD, service_column_name,
)
from app.tasks.pdf_runtime import _pdf_analysis_worker


def make_pdf(path: Path, *, attachments: bool = False) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=240, height=160)
    writer.add_metadata({'/Title': 'Business title', '/Author': 'Business author'})
    if attachments:
        child = PdfWriter()
        child.add_blank_page(width=120, height=100)
        buf = BytesIO()
        child.write(buf)
        writer.add_attachment('child.pdf', buf.getvalue())
        writer.add_attachment('payload.xml', b'<record>business value</record>')
    writer.write(path)


@pytest.fixture
def runner(tmp_path):
    root = tmp_path/'scenario'
    paths = AppPaths(root, root/'data', root/'data/scenarios', root/'logs', True)
    instance = ScenarioRunner(ScenarioRepository(paths), paths,
                              {'id': 'service_pdf', 'name': 'PDF', 'steps': [], 'options': {}},
                              run_id='service_pdf')
    instance.preview_mode = True
    instance.full_file_references = True
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def external_tools(monkeypatch):
    tools = {name: f'/tools/{name}' for name in ('qpdf', 'pdfinfo', 'pdffonts', 'pdfimages', 'pdfsig')}
    outputs = {
        'qpdf': ('File is linearized', '', 0),
        'pdfinfo': ('Tagged: yes\nForm: AcroForm\nJavaScript: no\n', '', 0),
        'pdffonts': ('Arial TrueType WinAnsi no no no 5 0\n', '', 0),
        'pdfimages': ('1 0 image 300 300 rgb 3 8 jpeg no 12 0 150 300 120K 4%\n', '', 0),
        'pdfsig': ('Signature #1:\n - Signature Validation: Signature is Valid.\n', '', 0),
    }
    monkeypatch.setattr('app.tasks.pdf_runtime.selected_pdf_tools', lambda _settings: tools)
    monkeypatch.setattr('app.pdf_external_tools._run', lambda command, _args, seconds=90: outputs[Path(command).name])
    return tools


@pytest.mark.parametrize('depth', [1, 2, 3, 4, 5])
def test_analysis_depths_match_prefixed_schema_and_preserve_values(runner, tmp_path, external_tools, depth):
    path = tmp_path/'main.pdf'
    make_pdf(path, attachments=depth == 5)
    step = {'id': 'pdf', 'type': 'pdf_page_count', 'output': 'pdf_result', 'inputs': {},
            'settings': {'source_directory': str(tmp_path), 'recursive': False, 'pdf_analysis_depth': depth}}
    result = runner._pdf_page_count(step)
    ref = result.value if isinstance(result, StepOutcome) else result
    frame = runner._store().head(ref, 10)
    assert list(frame.columns) == pdf_result_columns(step['settings']) == infer_step_schema(step, {})
    assert all(column.startswith('_Service.') for column in frame.columns)
    assert frame.loc[0, DATEINAME] == 'main.pdf'
    assert frame.loc[0, VOLLSTAENDIGER_PFAD] == str(path)
    assert frame.loc[0, LESESTATUS] == 'Erfolgreich'
    assert frame.loc[0, SEITENANZAHL] == 1
    assert ref.logical_types[SEITENANZAHL] == 'integer'
    assert frame.loc[0, service_column_name('Titel')] == 'Business title'
    if depth > 1:
        assert frame.loc[0, service_column_name('QPDF-Prüfstatus')] == 'OK'
        assert all(column.startswith('_Service.') for column in PDF_EXTENDED_COLUMNS)
        assert all(column in frame.columns for column in PDF_EXTENDED_INTEGER_TYPES)
    if depth >= 3:
        assert frame.loc[0, service_column_name('Anzahl Schriftarten')] == 1
        assert frame.loc[0, service_column_name('Minimale Bildauflösung (DPI)')] == 150
    if depth >= 4:
        assert frame.loc[0, service_column_name('Anzahl Signaturen')] == 1
    if depth == 5:
        assert list(result.extras) == ['pdf_result__Anlagen']
        child_ref = result.extras['pdf_result__Anlagen']
        children = runner._store().head(child_ref, 10)
        assert list(children.columns) == list(PDF_ATTACHMENT_COLUMNS)
        assert output_schemas_for_step(step, list(frame.columns), {})['pdf_result__Anlagen'] == list(children.columns)
        assert all(column.startswith('_Service.') for column in children.columns)
        assert set(children[service_column_name('Anlage')]) == {'child.pdf', 'payload.xml'}
        assert set(children[service_column_name('Hauptdokument')]) == {'main.pdf'}
        assert set(children[service_column_name('Vollständiger Pfad Hauptdokument')]) == {str(path)}
        assert child_ref.logical_types[service_column_name('Dateigröße in Bytes')] == 'integer'
        assert (children[service_column_name('Dateigröße in Bytes')] > 0).all()


def test_cli_parser_internal_names_stay_plain_but_results_are_services(external_tools, tmp_path):
    assert _info_values('Tagged: yes\nForm: AcroForm\n') == {'tagged': 'yes', 'form': 'AcroForm'}
    result = examine_pdf_externally(tmp_path/'main.pdf', {'pdf_analysis_depth': 5, '_resolved_tools': external_tools})
    assert result
    assert all(column.startswith('_Service.') for column in result)
    assert result[service_column_name('Tagged PDF')] == 'Ja'
    assert result[service_column_name('Formular')] == 'AcroForm'
    assert result[service_column_name('JavaScript vorhanden')] == 'Nein'
    assert result[service_column_name('Signaturprüfung')] == 'Integrität gültig (Zertifikat separat prüfen)'


def test_failed_pdf_uses_prefixed_status_and_error_columns(tmp_path):
    source = tmp_path/'broken.pdf'
    source.write_bytes(b'not a PDF')
    row, ok, warning, children = _pdf_analysis_worker((str(source), {
        'pdf_analysis_depth': 5, '_resolved_tools': {'qpdf': '', 'pdfsig': ''},
    }))
    assert not ok and warning and not children
    assert all(column.startswith('_Service.') for column in row)
    assert row[LESESTATUS] == 'Fehler' and row[FEHLERMELDUNG]
    assert row[service_column_name('QPDF-Prüfstatus')] == 'Nicht verfügbar'


def test_barcode_rows_keep_value_and_integer_types_under_service_names(runner, tmp_path, monkeypatch):
    path = tmp_path/'barcode.pdf'
    make_pdf(path)
    monkeypatch.setattr('app.tasks.pdf_runtime.scan_pdf_barcodes', lambda *_args: BarcodeScanResult(
        page_count=1, pages=[BarcodePageResult(1, [{'type': 'Code39', 'value': '00123'}])],
    ))
    ref = runner._pdf_barcode_scan({'type': 'pdf_barcode_scan', 'output': 'codes', 'inputs': {},
        'settings': {'source_directory': str(tmp_path), 'recursive': False, 'barcode_code39': True}})
    frame = runner._store().head(ref, 10)
    assert list(frame.columns) == [*PDF_BARCODE_SCHEMA, PDF_PAGE_CM_SIZE, PDF_PAGE_FORMAT, PDF_IMAGE_PIXEL_SIZE,
                                   PDF_IMAGE_DPI, PDF_IMAGE_CM_SIZE]
    assert all(column.startswith('_Service.') for column in frame.columns)
    assert frame.loc[0, BARCODE_WERT] == '00123'
    assert frame.loc[0, ANZAHL_BARCODES] == 1
    assert ref.logical_types[ANZAHL_BARCODES] == 'integer'
