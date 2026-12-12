"""External relative path identities survive resolution, storage and protection."""
from __future__ import annotations

import copy
from io import BytesIO
import os
from pathlib import Path
import shutil
import zipfile

import pandas as pd
import pytest
from pypdf import PdfWriter

from app.core.resources import OutputResourceRegistry,ResourceConflictError,normalize_resource_path
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVPFAD,PFAD_IM_ARCHIV,PDF_TITEL,SEITENANZAHL,VOLLSTAENDIGER_PFAD
from app.task_catalog import STEP_TEMPLATES
from app.zip_pdf_source import pdf_source


def _paths(root):
    paths=AppPaths(root,root/'data',root/'data/scenarios',root/'data/logs',True)
    paths.scenarios_dir.mkdir(parents=True,exist_ok=True)
    paths.logs_dir.mkdir(parents=True,exist_ok=True)
    return paths


@pytest.fixture
def runner(tmp_path):
    paths=_paths(tmp_path)
    instance=ScenarioRunner(ScenarioRepository(paths),paths,{'id':'relative_literal','name':'Relative literal','steps':[],'options':{}},run_id='relative_literal')
    try:
        yield instance
    finally:
        instance.close()


@pytest.mark.parametrize('prefix',[' ','  ','\u00a0'])
def test_resolver_and_pdf_reference_keep_nonempty_space_prefixes(tmp_path,prefix):
    paths=_paths(tmp_path)
    name=prefix+'report.pdf'
    assert pdf_source(name).path==name
    assert paths.resolve_user_path(name)==tmp_path/name
    assert paths.resolve_user_path(name)!=paths.resolve_user_path('report.pdf')
    output=paths.scenarios_dir/'results'
    assert paths.resolve_user_path(name,base_dir=output)==output/name
    source=paths.data_dir/'sources'/name
    token=paths.portable_data_reference(source)
    assert token=='{DATA_DIR}/sources/'+name
    assert paths.resolve_user_path(token)==source


def test_space_prefixed_directory_is_not_the_special_data_root(tmp_path):
    paths=_paths(tmp_path/'app')
    assert paths.resolve_user_path('data/input.xml')==paths.data_dir/'input.xml'
    assert paths.resolve_user_path(' data/input.xml')==paths.app_dir/' data/input.xml'
    assert paths.path_resolver.portable(' data/input.xml')==' data/input.xml'


def test_scenario_store_reopen_and_data_migration_keep_literal_filename(tmp_path):
    old=_paths(tmp_path/'old')
    source=old.data_dir/'sources'/'  records.csv'
    source.parent.mkdir()
    source.write_text('Value\nOLD\n',encoding='utf-8')
    repository=ScenarioRepository(old)
    scenario=repository.create_scenario('Literal filename')
    settings=copy.deepcopy(STEP_TEMPLATES['csv_load'])
    # This fixture tests path identity, not ambiguous automatic header guessing.
    settings.update(file=str(source),csv_format_mode='manual',header_mode='each_file',delimiter=';')
    scenario['steps']=[{'id':'read','name':'Read','type':'csv_load','inputs':{},'output':'raw','settings':settings}]
    repository.save_scenario(scenario)
    sid=scenario['id']
    assert ScenarioRepository(old).get_scenario(sid)['steps'][0]['settings']['file']=='{DATA_DIR}/sources/  records.csv'
    new_root=tmp_path/'moved'
    shutil.copytree(old.data_dir,new_root/'data')
    current=_paths(new_root)
    moved_source=current.data_dir/'sources'/'  records.csv'
    moved_source.write_text('Value\nNEW\n',encoding='utf-8')
    current_repository=ScenarioRepository(current)
    loaded=current_repository.get_scenario(sid)
    assert current.resolve_user_path(loaded['steps'][0]['settings']['file'])==moved_source
    reader=ScenarioRunner(current_repository,current,loaded,run_id='moved_literal')
    try:
        result=reader._csv_load(loaded['steps'][0])
        assert result.head(2)['Value'].tolist()==['NEW']
    finally:
        reader.close()
    assert source.read_text(encoding='utf-8')=='Value\nOLD\n'


def test_resource_registry_distinguishes_leading_names_but_keeps_real_alias_guards(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    registry=OutputResourceRegistry()
    registry.reserve('plain',['report.csv'])
    registry.reserve('padded',[' report.csv'])
    registry.reserve('double',['  report.csv'])
    assert registry.owner_of('report.csv')=='plain'
    assert registry.owner_of(' report.csv')=='padded'
    assert registry.owner_of('  report.csv')=='double'
    assert normalize_resource_path(' report.csv')!=normalize_resource_path('report.csv')
    with pytest.raises(ResourceConflictError):
        registry.reserve('alias',[tmp_path/'.'/' report.csv'])
    assert registry.reserve('empty',['   '])==()  # Empty input validation is unchanged.
    if os.name=='nt':
        with pytest.raises(ResourceConflictError):
            registry.reserve('win32_alias',[str(tmp_path/' report.csv')+' '])


@pytest.mark.parametrize('mode',['physical','archive'])
def test_relative_xml_path_does_not_select_the_unspaced_file(runner,tmp_path,mode):
    settings=copy.deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(prefix_to_remove='Root',add_source_file_column=False,add_source_path_column=False,add_archive_columns=False)
    if mode=='physical':
        (tmp_path/' item.xml').write_text('<Root><Value>PADDED</Value></Root>',encoding='utf-8')
        (tmp_path/'item.xml').write_text('<Root><Value>PLAIN</Value></Root>',encoding='utf-8')
        references=pd.DataFrame({VOLLSTAENDIGER_PFAD:[' item.xml']})
    else:
        for name,value in [(' source.zip','PADDED'),('source.zip','PLAIN')]:
            with zipfile.ZipFile(tmp_path/name,'w') as archive:
                archive.writestr('item.xml',f'<Root><Value>{value}</Value></Root>')
        references=pd.DataFrame({ARCHIVPFAD:[' source.zip'],PFAD_IM_ARCHIV:['item.xml']})
    runner.values['refs']=runner._persist_tabular_value(references,'refs')
    result=runner._xml_read({'type':'xml_read','inputs':{'source':'refs'},'output':'raw','settings':settings})
    assert result.value.head(2)['Value'].tolist()==['PADDED']


def test_relative_physical_pdf_names_and_source_overwrite_guard(runner,tmp_path):
    names=['record.pdf',' record.pdf','  record.pdf']
    for pages,name in enumerate(names,start=1):
        writer=PdfWriter()
        for _page in range(pages):
            writer.add_blank_page(width=72,height=72)
        writer.add_metadata({'/Title':str(pages)})
        stream=BytesIO()
        writer.write(stream)
        (tmp_path/name).write_bytes(stream.getvalue())
    runner.values['refs']=runner._persist_tabular_value(pd.DataFrame({VOLLSTAENDIGER_PFAD:names}),'refs')
    settings=copy.deepcopy(STEP_TEMPLATES['pdf_page_count'])
    settings['pdf_analysis_depth']=1
    result=runner._pdf_page_count({'type':'pdf_page_count','inputs':{'source':'refs'},'output':'raw','settings':settings})
    frame=result.head(5)
    assert frame[SEITENANZAHL].tolist()==[1,2,3]
    assert frame[PDF_TITEL].tolist()==['1','2','3']
    for name in names:
        with pytest.raises(PermissionError):
            runner._assert_output_is_not_source(tmp_path/name)
    if os.name=='nt':
        with pytest.raises(PermissionError):
            runner._assert_output_is_not_source(Path(str(tmp_path/' record.pdf')+' '))
    runner._assert_output_is_not_source(tmp_path/'different.pdf')
