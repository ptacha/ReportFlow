"""Regression checks: no custom separator field in CSV import editors."""
from __future__ import annotations

import csv
from pathlib import Path
from io import StringIO

import pytest

from app.task_catalog import STEP_TEMPLATES
from app.csv_auto_format import detect_auto_csv_format
from app.paths import AppPaths
from app.provenance import drop_internal_provenance
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository

BASE = Path(__file__).resolve().parents[1]
UI_SOURCE = (BASE / 'app/ui/dialogs.py').read_text(encoding='utf-8')


def part(start: str, end: str) -> str:
    return UI_SOURCE[UI_SOURCE.index(start):UI_SOURCE.index(end, UI_SOURCE.index(start))]


def test_gui_sources_share_four_preset_options_only():
    definitions = UI_SOURCE.split('DELIMITER_ITEMS = ', 1)[1].split('\n', 1)[0]
    assert '"Semikolon ( ; )"' in definitions
    assert '"Komma ( , )"' in definitions
    assert '"Tabulator"' in definitions
    assert '"Senkrechter Strich ( | )"' in definitions
    assert 'Benutzerdefiniert' not in definitions
    assert '__custom__' not in definitions
    selector = part('    def _csv_delimiter_selector(', '    def _csv_common(')
    single = part('    def _build_csv_load(', '    def _build_excel_load(')
    merge = part('    def _csv_common(', '    def _file_loader_source(')
    assert '_csv_delimiter_selector(format_form)' in single
    assert '_csv_delimiter_selector(format_form)' in merge
    assert 'delimiter_custom' not in single + merge + selector
    assert 'custom_delimiter' not in single + merge + selector
    for kind in ('csv_load', 'csv_merge'):
        assert 'delimiter_custom' not in STEP_TEMPLATES[kind]
        assert STEP_TEMPLATES[kind]['csv_format_mode'] == 'automatic'
        assert STEP_TEMPLATES[kind]['delimiter'] == ';'


def test_runtime_still_accepts_legacy_nonstandard_separator_without_new_editor_choice(tmp_path):
    # Old saved JSON does not gain csv_format_mode; it is still interpreted as manual.
    path = tmp_path / 'legacy.csv'
    path.write_text('ID~Name\n1~Anna\n2~Berta\n', encoding='utf-8-sig')
    paths = AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'data/logs', True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    runner = ScenarioRunner(ScenarioRepository(paths), paths, {'id':'legacy','name':'legacy','steps':[],'options':{}},run_id='legacy')
    try:
        settings = {key: val for key,val in STEP_TEMPLATES['csv_load'].items() if key != 'csv_format_mode'}
        settings.update(file=str(path), delimiter='~')
        loaded = runner._csv_load({'inputs':{},'output':'loaded','settings':settings})
        frame = drop_internal_provenance(loaded.head(10))
        assert frame['Name'].tolist() == ['Anna', 'Berta']
        folder = tmp_path / 'merging';folder.mkdir()
        (folder/'legacy.csv').write_bytes(path.read_bytes())
        settings = {key: val for key,val in STEP_TEMPLATES['csv_merge'].items() if key != 'csv_format_mode'}
        settings.update(source_directory=str(folder), delimiter='~', recursive=False)
        result = runner._csv_merge({'inputs':{},'output':'merged','settings':settings})
        assert drop_internal_provenance(result.head(10))['Name'].tolist() == ['Anna','Berta']
    finally:
        runner.close()


@pytest.mark.parametrize('delimiter', [';', ',', '\t', '|'])
@pytest.mark.parametrize('kind', ['csv_load','csv_merge'])
def test_manual_four_delimiters_read_correctly(tmp_path, delimiter, kind):
    path = tmp_path/'document.csv'
    buffer = StringIO(newline='')
    writer=csv.writer(buffer, delimiter=delimiter, quotechar='"', quoting=csv.QUOTE_ALL)
    writer.writerow(['ID','Name'])
    writer.writerow(['0001','Berlin'])
    writer.writerow(['0002','Köln'])
    path.write_text(buffer.getvalue(), encoding='utf-8-sig')
    paths=AppPaths(tmp_path, tmp_path/'data', tmp_path/'data/scenarios', tmp_path/'data/logs',True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    runner=ScenarioRunner(ScenarioRepository(paths),paths,{'id':'manual','name':'manual','steps':[],'options':{}},run_id='manual')
    try:
        settings=dict(STEP_TEMPLATES[kind])
        settings.update(csv_format_mode='manual',delimiter='\\t' if delimiter=='\t' else delimiter)
        if kind=='csv_load':
            settings['file']=str(path)
            outcome=runner._csv_load({'inputs':{},'output':'loaded','settings':settings})
        else:
            settings['source_directory']=str(tmp_path)
            settings['recursive']=False
            outcome=runner._csv_merge({'inputs':{},'output':'merged','settings':settings})
        frame=drop_internal_provenance(outcome.head(10))
        assert frame['Name'].tolist() == ['Berlin','Köln']
        assert frame['ID'].tolist()==['0001','0002']
    finally:
        runner.close()


def test_bad_delimiter_detection_gives_actionable_error():
    sample = b'ID~Name\n1~Anna\n2~Berta\n'
    with pytest.raises(ValueError, match='Trennzeichen.*wird nicht unterst.tzt'):
        detect_auto_csv_format(sample)


def test_gui_widgets_when_pyside6_available():
    pytest.importorskip('PySide6')
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import SettingsPage, DELIMITER_ITEMS
    app = QApplication.instance() or QApplication([])
    assert len(DELIMITER_ITEMS)==4
    for kind in ('csv_load','csv_merge'):
        page=SettingsPage(kind, dict(STEP_TEMPLATES[kind]))
        assert 'delimiter_custom' not in page.widgets
        assert 'delimiter' in page.widgets
        assert page.widgets['delimiter'].count()==4
        assert not page.widgets['delimiter'].isEnabled()
        mode=page.widgets['csv_format_mode']
        mode.setCurrentIndex(mode.findData('manual'))
        assert page.widgets['delimiter'].isEnabled()
        assert [page.widgets['delimiter']._items[i][1] for i in range(4)]==[';',',','\\t','|']
        page.close()
