"""Automatisch/Manuell CSV parsing: multi-record profile shared by both loaders."""
from __future__ import annotations

import copy
import csv
from pathlib import Path

import pytest

from app.csv_auto_format import (
    CSV_AUTO_SAMPLE_RECORDS, csv_format_mode, detect_auto_csv_format,
)
from app.paths import AppPaths
from app.runner import ScenarioRunner, STEP_TEMPLATES
from app.storage import ScenarioRepository
from app.provenance import drop_internal_provenance


@pytest.fixture
def runner(tmp_path):
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    result = ScenarioRunner(ScenarioRepository(paths), paths, {'id': 'auto_csv', 'name': 'auto', 'steps': [], 'options': {}}, run_id='auto_csv')
    try:
        yield result
    finally:
        result.close()


def sample(delimiter: str = ';', quote: str = '"', *, no_header: bool = False, records: int = 5, value: str = 'München') -> str:
    from io import StringIO
    buffer = StringIO(newline='')
    kwargs = {'delimiter': delimiter, 'lineterminator': '\r\n'}
    if quote:
        kwargs.update(quotechar=quote, quoting=csv.QUOTE_ALL)
    else:
        kwargs.update(quoting=csv.QUOTE_NONE)
    writer = csv.writer(buffer, **kwargs)
    if not no_header:
        writer.writerow(['ID', 'Dateiname', 'Betrag'])
    for n in range(records):
        writer.writerow([f'{n+1:03}', f'{value}-{n}', f'{n+2}'])
    return buffer.getvalue()


def load(runner, path: Path, *, mode='automatic', **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES['csv_load'])
    settings.update({'csv_format_mode': mode, 'file': str(path), **overrides})
    return drop_internal_provenance(runner._csv_load({'inputs': {}, 'output': f'load_{path.stem}', 'settings': settings}).head(200))


def merge(runner, folder: Path, **overrides):
    settings = copy.deepcopy(STEP_TEMPLATES['csv_merge'])
    settings.update({'source_directory': str(folder), 'recursive': False, **overrides})
    return drop_internal_provenance(runner._csv_merge({'inputs': {}, 'output': 'merge_auto', 'settings': settings}).head(100))


def test_new_tasks_auto_but_legacy_scenarios_stay_manual():
    assert STEP_TEMPLATES['csv_load']['csv_format_mode'] == 'automatic'
    assert STEP_TEMPLATES['csv_merge']['csv_format_mode'] == 'automatic'
    assert csv_format_mode({}) == 'manual'
    assert csv_format_mode({'csv_format_mode':'manual'}) == 'manual'
    assert csv_format_mode({'csv_format_mode':'automatic', 'delimiter':';'}) == 'automatic'


@pytest.mark.parametrize('delimiter', [';', ',', '\t', '|'])
@pytest.mark.parametrize('quote', ['"', "'", ''])
def test_multi_record_detector_delimiter_quote_and_header(delimiter, quote):
    detected = detect_auto_csv_format(sample(delimiter, quote).encode('utf-8-sig'))
    assert detected.delimiter == delimiter
    assert detected.quote_character == (quote or '"')
    assert detected.header_mode == 'first_row'
    assert detected.sampled_records >= 5
    assert detected.columns == 3


@pytest.mark.parametrize('delimiter', [';', ',', '\t', '|'])
@pytest.mark.parametrize('quote', ['"', "'", ''])
def test_single_import_auto_ignores_inactive_manual_parameters(runner, tmp_path, delimiter, quote):
    path = tmp_path/'source.csv'
    path.write_bytes(sample(delimiter, quote).encode('utf-8-sig'))
    # Deliberately incorrect manual parameters must not affect auto detection.
    frame = load(runner, path, delimiter='?', quote_character="'" if quote != "'" else '"', header_mode='no_header', encoding='cp1251', custom_columns=['wrong'])
    assert list(frame.columns) == ['ID','Dateiname','Betrag']
    assert len(frame) == 5
    assert frame['ID'].iloc[0] == '001'
    assert frame['Dateiname'].iloc[0] == 'München-0'


@pytest.mark.parametrize('charset,expected', [('utf-8-sig','Grüße'),('utf-8','Grüße'),('cp1252','Grüße'),('cp1251','Москва'),('utf-16','Grüße')])
def test_encoding_auto_each_charset(runner, tmp_path, charset, expected):
    path = tmp_path/'enc.csv'
    path.write_bytes(sample(value=expected).encode(charset))
    frame = load(runner, path)
    assert frame['Dateiname'].iloc[0] == f'{expected}-0'


def test_no_header_inferred_from_repeated_numeric_columns(runner, tmp_path):
    path = tmp_path/'noheader.csv'
    path.write_text('0001;Alice;10\n0002;Bob;20\n0003;Eva;30\n', encoding='utf-8')
    frame = load(runner,path)
    assert list(frame.columns) == ['Spalte_1', 'Spalte_2', 'Spalte_3']
    assert frame['Spalte_1'].tolist() == ['0001', '0002', '0003']


def test_first_line_alone_cannot_define_structure():
    text = 'ID;Dateiname;Betrag\n001;Text, mit Komma;12\n002;Text, und mehr;15\n003;Text, überhaupt;20\n'
    detected = detect_auto_csv_format(text.encode('utf-8'))
    assert detected.delimiter == ';'
    assert detected.sampled_records == 4


def test_sample_uses_many_records_not_first_one():
    detected = detect_auto_csv_format(sample(records=250).encode('utf-8-sig'))
    assert detected.sampled_records == CSV_AUTO_SAMPLE_RECORDS


def test_auto_uses_explicit_sep_directive(runner, tmp_path):
    path = tmp_path/'sep.csv'
    path.write_text('\nsep=,\nID,Name\n1,Alice\n2,Bob\n', encoding='utf-8')
    result = load(runner, path, delimiter=';')
    assert list(result.columns) == ['ID','Name']
    assert result['Name'].tolist() == ['Alice','Bob']


def test_explicit_manual_never_sniffs_or_overrides_sep_directive(runner, tmp_path):
    path = tmp_path/'manual.csv'
    path.write_text('sep=,\nID,Name\n1,Alice\n2,Bob\n', encoding='utf-8')
    wrong = load(runner, path, mode='manual', delimiter=';', header_mode='first_row')
    assert list(wrong.columns) == ['ID,Name']
    correct = load(runner,path,mode='manual',delimiter=',',header_mode='first_row')
    assert list(correct.columns) == ['ID','Name']


def test_explicit_manual_wrong_encoding_fails_without_fallback(runner, tmp_path):
    path=tmp_path/'cp1252.csv'
    path.write_bytes(sample(value='München').encode('cp1252'))
    with pytest.raises(UnicodeDecodeError):
        load(runner,path,mode='manual',encoding='utf-8-sig')
    frame=load(runner,path,mode='manual',encoding='cp1252')
    assert frame['Dateiname'].iloc[0]=='München-0'


def test_auto_header_ambiguous_does_not_guess(runner,tmp_path):
    path=tmp_path/'ambiguous.csv'
    path.write_text('Alice;Berlin\nBob;Paris\nEva;Köln\n',encoding='utf-8')
    with pytest.raises(ValueError, match='Kopfzeile.*nicht sicher'):
        load(runner,path)
    frame=load(runner,path,mode='manual',header_mode='no_header',custom_columns=['Person','Ort'])
    assert frame['Person'].tolist()==['Alice','Bob','Eva']


def test_auto_insufficient_records_needs_manual(runner,tmp_path):
    path=tmp_path/'one.csv';path.write_text('ID;Name\n',encoding='utf-8')
    with pytest.raises(ValueError, match='nicht zuverlässig|einzigen'):
        load(runner,path)


def test_auto_merge_mixed_delimiters_quotes_and_encodings(runner,tmp_path):
    folder=tmp_path/'mix';folder.mkdir()
    (folder/'a.csv').write_bytes(sample(';','"',records=2,value='Grüße').encode('utf-8-sig'))
    (folder/'b.csv').write_bytes(sample(',',"'",records=2,value='Москва').encode('cp1251'))
    (folder/'c.csv').write_bytes(sample('\t','',records=2,value='Berlin').encode('cp1252'))
    frame=merge(runner,folder)
    assert len(frame)==6
    assert set(frame['Dateiname'])=={'Grüße-0','Grüße-1','Москва-0','Москва-1','Berlin-0','Berlin-1'}


def test_auto_merge_header_and_no_header_detected_per_file(runner,tmp_path):
    folder=tmp_path/'mix';folder.mkdir()
    (folder/'a.csv').write_text('ID;Name\n1;Alice\n2;Bob\n',encoding='utf-8')
    (folder/'b.csv').write_text('3;Clara\n4;Dennis\n',encoding='utf-8')
    frame=merge(runner,folder)
    assert len(frame)==4
    assert frame['ID'].iloc[0] == '1'
    # The headerless file uses generated Spalte_* column names, not the first file's header.
    assert list(frame.columns)==['ID','Name','Spalte_1','Spalte_2']


def test_csv_auto_ui_mode_widget_and_disabled_fields():
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage
    app = QApplication.instance() or QApplication([])
    for task in ('csv_load', 'csv_merge'):
        page=SettingsPage(task, copy.deepcopy(STEP_TEMPLATES[task]))
        assert page.widgets['csv_format_mode'].currentData() == 'automatic'
        for key in ('encoding','delimiter','quote_character','header_mode','custom_columns'):
            assert not page.widgets[key].isEnabled(), (task,key)
        mode=page.widgets['csv_format_mode']
        mode.setCurrentIndex(mode.findData('manual'))
        for key in ('encoding','delimiter','quote_character','header_mode'):
            assert page.widgets[key].isEnabled(), (task,key)
        assert not page.widgets['custom_columns'].isEnabled()
        page.close()


def test_ambiguous_legacy_encoding_requires_explicit_manual_selection(runner, tmp_path):
    path=tmp_path/'ambiguous_encoding.csv'
    path.write_bytes(sample(value='ÄÖÜ').encode('cp1252'))
    with pytest.raises(ValueError, match='CP1251 oder Windows-1252'):
        load(runner,path)
    frame=load(runner,path,mode='manual',encoding='cp1252')
    assert frame['Dateiname'].iloc[0]=='ÄÖÜ-0'


@pytest.mark.parametrize('delimiter,quote', [(';','"'), (',','"'), ('\t', "'"), ('|', "'")])
def test_quoted_delimiters_and_quotes_are_preserved(runner,tmp_path,delimiter,quote):
    path=tmp_path/'escaped.csv'
    with path.open('w',newline='',encoding='utf-8-sig') as stream:
        writer=csv.writer(stream,delimiter=delimiter,quotechar=quote,quoting=csv.QUOTE_ALL)
        writer.writerow(['ID','Text','Dateiname'])
        writer.writerows([
            ['001',f'Berlin{delimiter} Mitte',r'C:\Scan\Äpfel.pdf'],
            ['002',f'Wert {quote} innen',r'\\server\pfad\x.pdf'],
            ['003','Zeile 3',r'C:\Scan\Datei.pdf'],
        ])
    frame=load(runner,path)
    assert frame['Text'].tolist()==[f'Berlin{delimiter} Mitte',f'Wert {quote} innen','Zeile 3']
    assert frame['Dateiname'].iloc[0] == r'C:\Scan\Äpfel.pdf'


def test_auto_mode_supports_export_then_merge_round_trip(runner,tmp_path):
    source=tmp_path/'input.csv'
    source.write_text('"ID";"Text"\n"A01";"Berlin; Mitte"\n"A02";"C:\\Scan\\Äpfel.pdf"\n"A03";"Grüße"\n',encoding='utf-8-sig')
    loaded=load(runner,source)
    assert loaded['Text'].tolist()==['Berlin; Mitte',r'C:\Scan\Äpfel.pdf','Grüße']
    settings=copy.deepcopy(STEP_TEMPLATES['csv_load']);settings.update(file=str(source),csv_format_mode='automatic')
    runner.values['original']=runner._csv_load({'inputs':{},'output':'original','settings':settings})
    step={'id':'save','name':'save','type':'csv_row_export','inputs':{'source':'original'},'output':'out',
          'settings':{'filename_column':'ID','selected_columns':['ID','Text'],'selected_columns_order':['ID','Text'],
                      'delimiter_mode':'semicolon','quote_character':'"','duplicate_names':'number'}}
    folder=runner._csv_row_export(step).result_file
    imported=merge(runner,folder)
    assert sorted(imported[['ID','Text']].values.tolist())==sorted(loaded[['ID','Text']].values.tolist())


@pytest.mark.parametrize("task", ["csv_load", "csv_merge"])
def test_numbered_header_sample_imports_one_text_record(runner, tmp_path, task):
    # Реальный проблемный пример пользователя; файл намеренно без BOM и последнего CRLF.
    content = b'"Header 1";"Header 2";"Header 3"\r\n"Wert 1";"Wert 2";"Wert 3"'
    folder = tmp_path / "numbered_headers"
    folder.mkdir()
    path = folder / "test.csv"
    path.write_bytes(content)
    fmt = detect_auto_csv_format(content)
    assert fmt.delimiter == ";" and fmt.quote_character == '"'
    assert fmt.header_mode == "first_row" and fmt.sampled_records == 2
    table = load(runner, path) if task == "csv_load" else merge(runner, folder)
    assert table.head(5)[["Header 1", "Header 2", "Header 3"]].to_dict("records") == [
        {"Header 1": "Wert 1", "Header 2": "Wert 2", "Header 3": "Wert 3"}
    ]
    assert path.read_bytes() == content


@pytest.mark.parametrize('encoding', ['utf-8-sig', 'utf-8', 'utf-16', 'utf-32'])
@pytest.mark.parametrize('offset', range(4))
def test_auto_large_unicode_sample_does_not_switch_to_single_byte_encoding(encoding, offset):
    from app.csv_auto_format import CSV_AUTO_SAMPLE_BYTES
    text = 'ID;Name\r\n' + ''.join(f'{i:06};日本語\r\n' for i in range(20000))
    raw = text.encode(encoding)
    result = detect_auto_csv_format(raw[:CSV_AUTO_SAMPLE_BYTES + offset], truncated=True)
    assert result.encoding in ({'utf-8', 'utf-8-sig'} if encoding.startswith('utf-8') else {encoding})
    assert result.delimiter == ';' and result.header_mode == 'first_row'
    assert result.sampled_records == 50


@pytest.mark.parametrize('task', ['csv_load', 'csv_merge'])
@pytest.mark.parametrize('encoding', ['utf-8-sig', 'utf-8', 'utf-16', 'utf-32'])
def test_large_unicode_auto_import_and_merge_preserve_values(runner, tmp_path, task, encoding):
    folder = tmp_path / 'unicode_source'
    folder.mkdir()
    path = folder / 'large.csv'
    text = 'ID;Name\r\n' + ''.join(f'{i:06};日本語\r\n' for i in range(15000))
    path.write_bytes(text.encode(encoding))
    settings = copy.deepcopy(STEP_TEMPLATES[task])
    settings.update(file=str(path), source_directory=str(folder), recursive=False)
    operation = runner._csv_load if task == 'csv_load' else runner._csv_merge
    table = operation({'inputs': {}, 'output': 'large_unicode', 'settings': settings})
    assert table.row_count == 15000
    assert table.head(50)['Name'].tolist() == ['日本語'] * 50
    assert path.read_bytes() == text.encode(encoding)


def test_partial_sample_does_not_misread_multiline_quoted_record():
    from app.csv_auto_format import CSV_AUTO_SAMPLE_BYTES
    text = '"ID";"Text"\r\n"001";"First"\r\n"002";"' + ('日本語\n' * 60000) + '"\r\n'
    fmt = detect_auto_csv_format(text.encode('utf-8-sig')[:CSV_AUTO_SAMPLE_BYTES], truncated=True)
    assert fmt.encoding == 'utf-8-sig'
    assert fmt.delimiter == ';' and fmt.quote_character == '"'
    assert fmt.header_mode == 'first_row' and fmt.sampled_records == 2
