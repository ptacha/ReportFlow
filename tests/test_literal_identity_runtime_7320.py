"""Literal worksheet and ZIP-entry identities select the actual intended data."""
from __future__ import annotations

import copy
from io import BytesIO
from pathlib import Path
import warnings
import zipfile

import pandas as pd
import pytest
from pypdf import PdfWriter

from app.checkpoint_sources import checkpoint_file_references
from app.core.tabular_structure_discovery import discover_excel_structure
from app.core.xml_structure_discovery import discover_xml_structure
from app.excel_compat import import_openpyxl
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.system_columns import ARCHIVPFAD, PFAD_IM_ARCHIV, SEITENANZAHL, PDF_TITEL, VOLLSTAENDIGER_PFAD
from app.task_catalog import STEP_TEMPLATES
from app.zip_member_identity import zip_member_references
from app.zip_pdf_source import virtual_zip_path


@pytest.fixture
def runner(tmp_path):
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'data/logs',True)
    paths.scenarios_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    instance=ScenarioRunner(ScenarioRepository(paths),paths,{'id':'literal_identity','name':'Literal identity','steps':[],'options':{}},run_id='literal_identity')
    try:
        yield instance
    finally:
        instance.close()


def _book(path,names):
    book=import_openpyxl().Workbook()
    book.remove(book.active)
    for index,name in enumerate(names):
        sheet=book.create_sheet(name)
        sheet.append(['Marker','Literal'])
        sheet.append([f'VALUE{index}',' 00123 '])
    book.save(path)
    book.close()
    return path


def _excel_settings(path,requested,**extra):
    settings=copy.deepcopy(STEP_TEMPLATES['excel_load'])
    settings.update(file=str(path),sheet=requested,add_source_sheet_column=False,**extra)
    return settings


@pytest.mark.parametrize('names,requested,index',[
    ([' Data ','Data'],' Data ',0),([' Data '],' Data ',0),
    (['   ','Data'],'   ',0),(['1','Other'],'1',0),
    (['First','Second'],'1',1),([' Data ','Data'],'',0),
    ([' Data ','Data'],None,0),
])
def test_excel_runtime_and_structure_read_the_same_exact_sheet(runner,tmp_path,names,requested,index):
    path=_book(tmp_path/'source.xlsx',names)
    original=path.read_bytes()
    settings=_excel_settings(path,requested)
    preview=discover_excel_structure({'settings':settings,'base_directory':str(tmp_path)})
    assert preview['status']=='ok',preview
    assert preview['selected_sheet']==names[index]
    assert preview['preview']['rows']==[[f'VALUE{index}',' 00123 ']]
    result=runner._excel_load({'type':'excel_load','output':'result','inputs':{},'settings':settings})
    assert result.head(3)[['Marker','Literal']].to_dict('records')==[{'Marker':f'VALUE{index}','Literal':' 00123 '}]
    assert result.logical_types['Literal']=='text'
    assert path.read_bytes()==original


@pytest.mark.parametrize('requested',['Missing',' Data ',' 1 ','1'])
def test_explicit_missing_sheet_is_not_replaced_by_another_source(runner,tmp_path,requested):
    path=_book(tmp_path/'source.xlsx',['Data','Other'])
    settings=_excel_settings(path,requested,discovered_sheets=[requested,'Other'])
    preview=discover_excel_structure({'settings':settings,'base_directory':str(tmp_path)})
    assert preview['status']=='error'
    assert requested in preview['message']
    assert preview['sheet_names']==['Data','Other'] and preview['selected_sheet']==''
    assert preview['preview']=={'columns':[],'rows':[]}
    with pytest.raises(ValueError,match='Arbeitsblatt'):
        runner._excel_load({'type':'excel_load','output':'result','inputs':{},'settings':settings})


@pytest.mark.parametrize('requested',['','Missing'])
def test_all_sheets_keep_spaced_and_plain_identities_and_input_order(runner,tmp_path,requested):
    path=_book(tmp_path/'source.xlsx',[' Data ','Data','   '])
    settings=_excel_settings(path,requested,all_sheets=True)
    preview=discover_excel_structure({'settings':settings,'base_directory':str(tmp_path)})
    assert preview['status']=='ok',preview
    assert preview['sampled_sheets']==[' Data ','Data','   ']
    result=runner._excel_load({'type':'excel_load','output':'result','inputs':{},'settings':settings})
    assert result.head(5)['Marker'].tolist()==['VALUE0','VALUE1','VALUE2']


def _references(path,member,shape):
    row={ARCHIVPFAD:str(path),PFAD_IM_ARCHIV:member}
    if shape=='triple':
        row[VOLLSTAENDIGER_PFAD]=virtual_zip_path(path,member)
    elif shape=='virtual':
        row={VOLLSTAENDIGER_PFAD:virtual_zip_path(path,member)}
    return pd.DataFrame([row])


def _xml_settings():
    settings=copy.deepcopy(STEP_TEMPLATES['xml_read'])
    settings.update(prefix_to_remove='Root',add_source_file_column=False,
                    add_source_path_column=False,add_archive_columns=False)
    return settings


@pytest.mark.parametrize('shape',['pair','triple','virtual'])
@pytest.mark.parametrize('plain_exists',[False,True])
def test_xml_zip_member_identity_matches_checkpoint_discovery_and_runtime(runner,tmp_path,shape,plain_exists):
    path=tmp_path/'source.zip'
    with zipfile.ZipFile(path,'w') as archive:
        archive.writestr(' item.xml','<Root><Value> PADDED </Value></Root>')
        if plain_exists:
            archive.writestr('item.xml','<Root><Value>PLAIN</Value></Root>')
    original=path.read_bytes()
    ref=runner._persist_tabular_value(_references(path,' item.xml',shape),'references')
    runner.values['references']=ref
    if shape!='virtual':
        checkpoint=checkpoint_file_references(ref.database_path,ref.table_name,{'.xml'},allow_zip=True)
        assert checkpoint==[{'kind':'zip','archive_path':str(path),'member_path':' item.xml'}]
    settings=_xml_settings()
    preview=discover_xml_structure({'settings':settings,'base_directory':str(tmp_path),
        'selected_output':{'checkpoint_database':ref.database_path,'checkpoint_table':ref.table_name,'checkpoint_limited':False}})
    assert preview['status']=='ok',preview
    assert preview['preview']['rows']==[[' PADDED ']]
    result=runner._xml_read({'type':'xml_read','output':'result','inputs':{'source':'references'},'settings':settings})
    assert result.value.head(3)['Value'].tolist()==[' PADDED ']
    assert path.read_bytes()==original


def test_duplicate_spaced_xml_names_keep_stable_entry_identity(runner,tmp_path):
    path=tmp_path/'duplicate.zip'
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',UserWarning)
        with zipfile.ZipFile(path,'w') as archive:
            archive.writestr(' item.xml','<Root><Value>FIRST</Value></Root>')
            archive.writestr(' item.xml','<Root><Value>SECOND</Value></Root>')
            archive.writestr('item.xml','<Root><Value>PLAIN</Value></Root>')
    with zipfile.ZipFile(path) as archive:
        records=zip_member_references(archive)
    rows=[{ARCHIVPFAD:str(path),PFAD_IM_ARCHIV:info.filename,VOLLSTAENDIGER_PFAD:virtual_zip_path(path,reference)}
          for info,reference in records if info.filename==' item.xml']
    runner.values['references']=runner._persist_tabular_value(pd.DataFrame(rows),'references')
    result=runner._xml_read({'type':'xml_read','output':'result','inputs':{'source':'references'},'settings':_xml_settings()})
    assert result.value.head(3)['Value'].tolist()==['FIRST','SECOND']


def _pdf(pages,title):
    writer=PdfWriter()
    for _index in range(pages):
        writer.add_blank_page(width=72,height=72)
    writer.add_metadata({'/Title':title})
    buffer=BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize('shape',['pair','triple','virtual'])
def test_pdf_zip_member_identity_keeps_the_selected_document(runner,tmp_path,shape):
    path=tmp_path/'source.zip'
    with zipfile.ZipFile(path,'w') as archive:
        archive.writestr(' item.pdf',_pdf(3,'PADDED'))
        archive.writestr('item.pdf',_pdf(1,'PLAIN'))
    original=path.read_bytes()
    ref=runner._persist_tabular_value(_references(path,' item.pdf',shape),'references')
    runner.values['references']=ref
    if shape!='virtual':
        checkpoint=checkpoint_file_references(ref.database_path,ref.table_name,{'.pdf'},allow_zip=True)
        assert checkpoint==[{'kind':'zip','archive_path':str(path),'member_path':' item.pdf'}]
    settings=copy.deepcopy(STEP_TEMPLATES['pdf_page_count'])
    result=runner._pdf_page_count({'type':'pdf_page_count','output':'result','inputs':{'source':'references'},'settings':settings})
    frame=result.head(2)
    assert frame[SEITENANZAHL].tolist()==[3]
    assert frame[PDF_TITEL].tolist()==['PADDED']
    assert path.read_bytes()==original
