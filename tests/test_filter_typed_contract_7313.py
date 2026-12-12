"""Typed filter literals reject mistakes and textual predicates match displayed values."""
from __future__ import annotations

import copy
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd
import pytest

from app.core.filter_comparison import validate_filter_condition
from app.paths import AppPaths
from app.preview_data import prepare_preview_frame, preview_cell_text
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


@pytest.fixture
def runner(tmp_path):
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'logs',True)
    repository=ScenarioRepository(paths)
    result=ScenarioRunner(repository,paths,repository.create_scenario('Typed filters'),run_id='typed_filters')
    try: yield result
    finally: result.close()


@pytest.mark.parametrize('literal,expected', [('true',True),('FALSE',False),('Ja',True),('NEIN',False),('wahr',True),
    ('FALSCH',False),('Yes',True),('no',False),('1',True),('0',False)])
def test_boolean_equality_uses_conversion_aliases_even_when_case_sensitive(runner,literal,expected):
    frame=pd.DataFrame({'B':pd.Series([True,False,None],dtype='boolean')})
    mask=runner._condition_mask(frame,{'column':'B','operator':'equals','value':literal,'case_sensitive':True},logical_types={'B':'boolean'})
    assert mask.tolist()==([True,False,False] if expected else [False,True,False])


@pytest.mark.parametrize('operator,literal,expected', [('equals','',[False,False,True]),('not_equals','',[True,True,False]),
    ('not_equals','ja',[False,True,True]),('in',['JA',''],[True,False,True]),('in','ja,nein',[True,True,False])])
def test_boolean_null_negative_equality_and_legacy_list_contract(runner,operator,literal,expected):
    frame=pd.DataFrame({'B':pd.Series([True,False,None],dtype='boolean')})
    assert runner._condition_mask(frame,{'column':'B','operator':operator,'value':literal},logical_types={'B':'boolean'}).tolist()==expected


@pytest.mark.parametrize('kind,operator,literal', [('integer','equals','bad'),('float','not_equals','nan'),
    ('integer','in',['1','bad']),('float','in',['1,25',' ']),('boolean','equals','maybe'),
    ('boolean','not_equals','maybe'),('boolean','in',['ja','maybe']),('boolean','in',['ja',' ']),('boolean','equals',' ')])
def test_invalid_typed_literals_are_contextual_errors_even_without_source_rows(runner,monkeypatch,kind,operator,literal):
    frame=pd.DataFrame({'Value':pd.Series([],dtype={'integer':'Int64','float':'Float64','boolean':'boolean'}[kind])})
    table=runner._store().new_name('empty_typed')
    runner._store().append_frame(table,frame,create=True,logical_types={'Value':kind})
    runner.values['source']=runner._store().ref(table)
    def no_chunks(*args,**kwargs): pytest.fail('Invalid operands must fail before reading/transforming chunks')
    monkeypatch.setattr(runner,'_transform_table_chunks',no_chunks)
    with pytest.raises(ValueError) as error:
        runner._filter_rows({'inputs':{'source':'source'},'output':'filtered','settings':{
            'conditions':[{'column':'Value','operator':operator,'value':literal}]}})
    assert 'Spalte \"Value\"' in str(error.value) and 'Filterung:' in str(error.value)
    assert ('Boolean' if kind=='boolean' else 'endliche Zahl') in str(error.value)


def test_reversed_numeric_range_and_unknown_operator_fail_preflight():
    with pytest.raises(ValueError,match='untere Zahlengrenze'):
        validate_filter_condition({'column':'Amount','operator':'between','value':'10','value2':'2'},'float')
    with pytest.raises(ValueError,match='ungültig'):
        validate_filter_condition({'column':'Amount','operator':'damaged_operator','value':'2'},'integer')


def test_large_integer_equality_list_and_null_are_not_promoted_to_float(runner):
    frame=pd.DataFrame({'N':pd.Series([9007199254740992,9007199254740993,None],dtype='Int64')})
    assert runner._condition_mask(frame,{'column':'N','operator':'in','value':['9007199254740993.0','']},logical_types={'N':'integer'}).tolist()==[False,True,True]


def test_text_predicates_use_persisted_date_formats_and_native_float_spelling(runner):
    frame=pd.DataFrame({'D':pd.Series([date(2026,10,31),None],dtype=object),'F':pd.Series([5.0,None],dtype='Float64')})
    types={'D':'date','F':'float'};formats={'D':'%d.%m.%Y'}
    prepared=prepare_preview_frame(frame,display_formats=formats)
    assert preview_cell_text(prepared['D'].iloc[0])=='31.10.2026'
    assert preview_cell_text(prepared['F'].iloc[0])=='5.0'
    assert runner._condition_mask(frame,{'column':'D','operator':'contains','value':'31.10'},logical_types=types,display_formats=formats).tolist()==[True,False]
    assert runner._condition_mask(frame,{'column':'D','operator':'length_equals','value':'10'},logical_types=types,display_formats=formats).tolist()==[True,False]
    assert runner._condition_mask(frame,{'column':'F','operator':'contains','value':'.0'},logical_types=types).tolist()==[True,False]
    assert runner._condition_mask(frame,{'column':'F','operator':'length_equals','value':'3'},logical_types=types).tolist()==[True,False]
    # No persisted mask means the same native spelling shown by the preview.
    assert runner._condition_mask(frame,{'column':'D','operator':'starts_with','value':'2026-'},logical_types=types).tolist()==[True,False]
    assert runner._condition_mask(frame,{'column':'D','operator':'between','value':'01.10.2026','value2':'31.10.2026'},logical_types=types,display_formats=formats).tolist()==[True,False]


def test_real_csv_conversion_preview_filter_export_and_balance_use_one_contract(tmp_path):
    fixture=tmp_path/'typed.csv'
    fixture.write_text('ID;N;F;B;D;TS;Code\nr0;5;5,0;ja;31.10.2026;31.10.2026 23:59:59.999000;00123\n'
        'r1;6;1,25;nein;01.11.2026;01.11.2026 00:00:00.000000;A;B\n'
        'r2;;;;;; \nr3;-5;-0,5;WAHR;01.10.2026;01.10.2026 12:34:56.123000;5.0\n'.replace(';A;B\n',';"A;B"\n'),encoding='utf-8-sig')
    original=fixture.read_bytes()
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'logs',True)
    repository=ScenarioRepository(paths)
    scenario=repository.create_scenario('Typed filter contract')
    columns=['ID','N','F','B','D','TS','Code']
    def task(kind,ident,source='',**overrides):
        settings=copy.deepcopy(STEP_TEMPLATES[kind]);settings.update(overrides)
        return {'id':ident,'name':ident,'type':kind,'output':ident,'inputs':{'source':source} if source else {},'settings':settings}
    cases=[('numeric','N','equals','5.0','',['r0']),('negative','N','not_equals','5.0','',['r1','r2','r3']),
        ('numericlist','F','in',['1,25','5.0',''],'',['r0','r1','r2']),('boollist','B','in',['JA',''],'',['r0','r2','r3']),
        ('boolnegative','B','not_equals','nein','',['r0','r2','r3']),('datecontains','D','contains','.10.2026','',['r0','r3']),
        ('datestarts','D','starts_with','31.10','',['r0']),('dateends','D','ends_with','.2026','',['r0','r1','r3']),
        ('datelength','D','length_equals','10','',['r0','r1','r3']),('stampcontains','TS','contains','23:59:59.999','',['r0']),
        ('stamplength','TS','length_equals','26','',['r0','r1','r3']),('floatcontains','F','contains','5.0','',['r0']),
        ('floatlength','F','length_equals','3','',['r0']),('datebetween','D','between','01.10.2026','31.10.2026',['r0','r3'])]
    steps=[task('csv_load','input',file=str(fixture),csv_format_mode='manual',delimiter=';',encoding='utf-8-sig',discovered_columns=columns,selected_columns=columns),
        task('convert_data_type','typed','input',rules=[{'column':column,'operations':[operation]} for column,operation in
            [('N','to_integer'),('F','to_float'),('B','to_boolean'),('D','to_date'),('TS','to_datetime')]],
            conversion_error_mode='error',source_date_format='%d.%m.%Y',target_date_format='%d.%m.%Y',
            source_time_format='%H:%M:%S.%f',target_time_format='%H:%M:%S.%f')]
    inputs={};sheets=[]
    for index,(ident,column,operator,value,value2,expected) in enumerate(cases):
        steps.append(task('filter_rows',ident,'typed',conditions=[{'column':column,'operator':operator,'value':value,'value2':value2}],case_sensitive=True))
        role='source' if not index else 'branch_'+str(index);inputs[role]=ident
        sheets.append({'input':role,'sheet_name':ident,'selected_columns':columns})
    export=task('excel_export','export',output_file_name='typed.xlsx',overwrite=True,include_run_info=False,sheets=sheets);export['inputs']=inputs;steps.append(export)
    scenario['steps']=steps;repository.save_scenario(scenario);saved=repository.get_scenario(scenario['id'])
    for ident,column,operator,value,value2,expected in cases:
        preview=ScenarioRunner(repository,paths,copy.deepcopy(saved))
        try:
            result=preview.preview(ident,row_limit=100)
            assert result['status']=='success',result
            assert result['preview_frame']['ID'].tolist()==expected
        finally: preview.close()
    full=ScenarioRunner(repository,paths,saved,run_id='typed_contract_full')
    try:
        result=full.run();assert result['status']=='success',result
        assert result['datensatzbilanz']['status']=='OK',result['datensatzbilanz']
        for ident,column,operator,value,value2,expected in cases:
            assert full.values[ident].head(100)['ID'].tolist()==expected
            assert full.values[ident].logical_types==full.values['typed'].logical_types
            assert full.values[ident].display_formats==full.values['typed'].display_formats
        output=Path(next(item for item in result['steps'] if item['type']=='excel_export')['result_file'])
        assert result['result_files']==[str(output)]
        ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with ZipFile(output) as archive:
            for index,case in enumerate(cases,1):
                sheet=ET.fromstring(archive.read(f'xl/worksheets/sheet{index}.xml'))
                data=sheet.findall('s:sheetData/s:row',ns)[1:]
                ids=[''.join(node.text or '' for node in row.findall('s:c[@r="A'+str(int(row.attrib['r']))+'"]/s:is/s:t',ns)) for row in data]
                assert ids==case[-1]
                for row in data:
                    for cell in row.findall('s:c',ns):
                        if cell.attrib['r'].startswith(('D','E','F')) and cell.find('s:v',ns) is not None:
                            assert cell.attrib.get('t','n')==('b' if cell.attrib['r'].startswith('D') else 'n')
        assert fixture.read_bytes()==original
    finally: full.close()
