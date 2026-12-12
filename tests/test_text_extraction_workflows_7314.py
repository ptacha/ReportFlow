"""Independent hand-authored extraction values and real saved/export workflows."""
from __future__ import annotations

import copy
import csv
from datetime import date, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.schema import recalculate_scenario_schemas
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


# These expectations were written before executing the new implementation.
# QA serializes these literals without importing application code; the tests
# remain standalone in a downloaded source archive.
MATRIX = [
    ('left_prefix', 'AB-001234-DE', {'function':'left','count':2}, 'AB'),
    ('right_suffix', 'AB-001234-DE', {'function':'right','count':2}, 'DE'),
    ('left_zero', 'ABC', {'function':'left','count':0}, ''),
    ('right_zero', 'ABC', {'function':'right','count':0}, ''),
    ('left_clip', 'ABC', {'function':'left','count':50}, 'ABC'),
    ('right_clip', 'ABC', {'function':'right','count':50}, 'ABC'),
    ('position_number', 'AB-001234-DE', {'function':'position','start':4,'count':6}, '001234'),
    ('position_first', 'ABC', {'function':'position','start':1,'count':1}, 'A'),
    ('position_clip', 'ABC', {'function':'position','start':3,'count':20}, 'C'),
    ('position_pastend', 'ABC', {'function':'position','start':4,'count':1}, ''),
    ('position_zero', 'ABC', {'function':'position','start':2,'count':0}, ''),
    ('spaces_left', '  AB  ', {'function':'left','count':3}, '  A'),
    ('spaces_right', '  AB  ', {'function':'right','count':3}, 'B  '),
    ('spaces_position', '  AB  ', {'function':'position','start':2,'count':3}, ' AB'),
    ('unicode_left', 'Ä😀Б\nZ', {'function':'left','count':3}, 'Ä😀Б'),
    ('unicode_right', 'Ä😀Б\nZ', {'function':'right','count':2}, '\nZ'),
    ('unicode_position', 'Ä😀Б\nZ', {'function':'position','start':2,'count':2}, '😀Б'),
    ('multiline', 'A\r\nB', {'function':'position','start':2,'count':2}, '\r\n'),
    ('nul', 'A\u0000B', {'function':'position','start':2,'count':1}, '\u0000'),
    ('leading20digits', '00123456789012345678', {'function':'left','count':20}, '00123456789012345678'),
    ('long_right', {'repeat':'X','times':6000,'suffix':'TAIL'}, {'function':'right','count':4}, 'TAIL'),
    ('long_position', {'repeat':'X','times':6000,'suffix':'TAIL'}, {'function':'position','start':6001,'count':4}, 'TAIL'),
    ('delimiter_first', 'AB-001234-DE', {'function':'delimiter','delimiter':'-','part_number':1}, 'AB'),
    ('delimiter_middle', 'AB-001234-DE', {'function':'delimiter','delimiter':'-','part_number':2}, '001234'),
    ('delimiter_last', 'AB-001234-DE', {'function':'delimiter','delimiter':'-','part_number':3}, 'DE'),
    ('delimiter_dot_literal', 'A.B.C', {'function':'delimiter','delimiter':'.','part_number':2}, 'B'),
    ('delimiter_pipe_literal', 'A|B|C', {'function':'delimiter','delimiter':'|','part_number':2}, 'B'),
    ('delimiter_multichar', 'A::001::Z', {'function':'delimiter','delimiter':'::','part_number':2}, '001'),
    ('delimiter_empty_middle', 'A--B-', {'function':'delimiter','delimiter':'-','part_number':2}, ''),
    ('delimiter_empty_last', 'A--B-', {'function':'delimiter','delimiter':'-','part_number':4}, ''),
    ('delimiter_empty_first', '-A', {'function':'delimiter','delimiter':'-','part_number':1}, ''),
    ('delimiter_missing_null', 'ABC', {'function':'delimiter','delimiter':'-','part_number':1,'error_mode':'empty'}, None),
    ('delimiter_missing_fixed', 'ABC', {'function':'delimiter','delimiter':'-','part_number':1,'error_mode':'fixed','fixed_value':' 001;Ä '}, ' 001;Ä '),
    ('delimiter_missing_abort', 'ABC', {'function':'delimiter','delimiter':'-','part_number':1,'error_mode':'abort'}, {'raises':True}),
    ('part_missing_null', 'A-B', {'function':'delimiter','delimiter':'-','part_number':3,'error_mode':'empty'}, None),
    ('part_missing_fixed', 'A-B', {'function':'delimiter','delimiter':'-','part_number':3,'error_mode':'fixed','fixed_value':'=1+1'}, '=1+1'),
    ('part_missing_abort', 'A-B', {'function':'delimiter','delimiter':'-','part_number':3,'error_mode':'abort'}, {'raises':True}),
    ('default_left', '00123', {}, '0'),
]

INVALID_RULES = [
    {'function':'left','count':-1}, {'function':'right','count':'1.5'},
    {'function':'position','start':0,'count':1}, {'function':'position','start':1,'count':-1},
    {'function':'delimiter','delimiter':'','part_number':1},
    {'function':'delimiter','delimiter':'-','part_number':0},
    {'function':'unknown'}, {'function':'left','count':True},
]

WORKFLOW_COLUMNS = ['ID','Code','Day','Amount','Flag','Note']
WORKFLOW_RAW = [
    ['002','AB-001234-DE','04.11.2026','5,0','ja','  Ä\nline  '],
    ['001','CD-000007-FR','31.10.2026','1,25','nein','=1+1'],
    ['003','NO_DELIMITER','01.01.2027','0,0','wahr','00123456789012345678'],
]
WORKFLOW_EXTRACTED = [
    {'ID':'002','Left':'AB','Middle':'001234','Suffix':'DE','DateText':'04.11.2026','AmountText':'5.0','FlagText':'True','NoteCopy':'  Ä\nline  ','Empty':''},
    {'ID':'001','Left':'CD','Middle':'000007','Suffix':'FR','DateText':'31.10.2026','AmountText':'1.25','FlagText':'False','NoteCopy':'=1+1','Empty':''},
    {'ID':'003','Left':'NO','Middle':' (missing) ','Suffix':' (missing) ','DateText':'01.01.2027','AmountText':'0.0','FlagText':'True','NoteCopy':'00123456789012345678','Empty':''},
]
EXPORT_COLUMNS = ['ID','Left','Middle','Suffix','DateText','AmountText','FlagText','NoteCopy','Empty']
CSV_ROWS = {
    '001':['001','CD','000007','FR','31.10.2026','1.25','False','=1+1',''],
    '002':['002','AB','001234','DE','04.11.2026','5.0','True','  Ä line  ',''],
}
XLSX_REIMPORT_EMPTY = None  # Existing values_only loader maps empty inlineStr to a blank/NULL.
GLOBAL_POLICY_ROWS = ['AB-001234-DE','MISSING',None,'','-AB-']
GLOBAL_POLICY_EXPECTED = {
    'empty':{'A':['AB',None,None,'',''],'B':['001234',None,None,'','AB'],
             'C':['DE',None,None,'',''],'D':['DE',None,None,'','']},
    'fixed':{'A':['AB',' 001;Ä ',None,'',''],'B':['001234',' 001;Ä ',None,'','AB'],
             'C':['DE',' 001;Ä ',None,'',''],'D':['DE',' 001;Ä ',None,'','']},
}


def task(kind, ident, source='', output='', **settings):
    return {'id':ident,'name':ident,'type':kind,'output':output or ident,
            'inputs':{'source':source} if source else {},
            'settings':{**copy.deepcopy(STEP_TEMPLATES[kind]),**settings}}


@pytest.fixture
def runner(tmp_path):
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'logs',True)
    paths.scenarios_dir.mkdir(parents=True);paths.logs_dir.mkdir()
    value=ScenarioRunner(ScenarioRepository(paths),paths,{'id':'text_parts','name':'Text parts','steps':[],'options':{}},run_id='independent')
    value.chunk_size=2
    try:yield value
    finally:value.close()


def source_frame(runner,frame,logical_types=None,display_formats=None):
    name=runner._store().new_name('input')
    runner._store().append_frame(name,frame,create=True,logical_types=logical_types,display_formats=display_formats)
    value=runner._store().ref(name);runner.values['source']=value;return value


def extract(runner,rules,*,error_mode='empty',fixed_value=''):
    return runner._execute_step(task('extract_text_parts','extract','source',extractions=copy.deepcopy(rules),
                                    error_mode=error_mode,fixed_value=fixed_value)).value


def ordinary(value):return None if pd.isna(value) else value


@pytest.mark.parametrize('ident,value,parameters,expected',MATRIX,ids=[case[0] for case in MATRIX])
def test_hand_authored_values_through_registered_runtime(runner,ident,value,parameters,expected):
    if isinstance(value,dict):value=value['repeat']*value['times']+value['suffix']
    source=source_frame(runner,pd.DataFrame({'Text':pd.Series([value],dtype='string')}))
    parameters=copy.deepcopy(parameters)
    mode=parameters.pop('error_mode','empty');fixed=parameters.pop('fixed_value','')
    rule={'name':'Part','column':'Text',**parameters}
    if isinstance(expected,dict):
        with pytest.raises(ValueError) as error:extract(runner,[rule],error_mode=mode,fixed_value=fixed)
        assert 'Text' in str(error.value) and '1' in str(error.value)
    else:
        result=extract(runner,[rule],error_mode=mode,fixed_value=fixed)
        assert ordinary(result.head(1)['Part'].iloc[0]) == expected
        assert result.logical_types['Part']=='text'
        assert ordinary(source.head(1)['Text'].iloc[0])==value


@pytest.mark.parametrize('function', ['left','right','position','delimiter'])
@pytest.mark.parametrize('value,expected',[(None,None),('','')])
def test_null_and_empty_are_normal_even_in_abort_mode(runner,function,value,expected):
    source_frame(runner,pd.DataFrame({'Text':pd.Series([value],dtype='string')}))
    result=extract(runner,[{'name':'Part','column':'Text','function':function,'count':5,'start':1,
                           'delimiter':'-','part_number':3}],error_mode='abort')
    assert ordinary(result.head(1)['Part'].iloc[0])==expected


@pytest.mark.parametrize('rule',INVALID_RULES)
@pytest.mark.parametrize('empty',[False,True])
def test_invalid_active_configuration_rejected_before_rows(runner,rule,empty):
    frame=pd.DataFrame({'Text':pd.Series([] if empty else ['ABC'],dtype='string')})
    source_frame(runner,frame)
    with pytest.raises(ValueError):extract(runner,[{'name':'Part','column':'Text',**rule}])
    assert set(runner.values)=={'source'}


@pytest.mark.parametrize('rules',[
    [{'name':'Text','column':'Text','function':'left','count':1}],
    [{'name':'Part','column':'Text','function':'left','count':1},{'name':'Part','column':'Text','function':'right','count':1}],
    [{'name':'First','column':'Text','function':'left','count':2},{'name':'Second','column':'First','function':'right','count':1}],
])
def test_overwrite_duplicate_target_and_cross_rule_dependency_are_rejected(runner,rules):
    source=source_frame(runner,pd.DataFrame({'Text':['AB']}))
    with pytest.raises((ValueError,KeyError)):extract(runner,rules)
    assert source.head(1)['Text'].tolist()==['AB']


def test_abort_reports_global_row_and_source_column_across_chunks(runner):
    source_frame(runner,pd.DataFrame({'Text':pd.Series(['a-b',None,'c-d','missing','e-f'],dtype='string')}))
    with pytest.raises(ValueError) as error:
        extract(runner,[{'name':'Part','column':'Text','function':'delimiter','delimiter':'-','part_number':2}],error_mode='abort')
    assert 'Text' in str(error.value) and '4' in str(error.value)


def test_default_rule_preserves_empty_table_schema_and_declares_new_text(runner):
    source_frame(runner,pd.DataFrame({'Text':pd.Series([],dtype='string')}))
    result=extract(runner,[{'name':'Part','column':'Text'}])
    assert result.row_count==0 and list(result.columns)==['Text','Part']
    assert result.logical_types=={'Text':'text','Part':'text'}


@pytest.mark.parametrize('literal,expected',[('1.2300','1.2300'),('5.0','5.0'),('-0.00','-0.00')])
def test_decimal_scalar_rendering_before_sqlite_storage_is_exact(literal,expected):
    # SQLite has no native Decimal cell kind. Test the public runtime formatter
    # boundary honestly, rather than claiming it restores an earlier lost scale.
    from app.tasks.text_extraction_runtime import extraction_input_text
    assert extraction_input_text(Decimal(literal))==expected


@pytest.mark.parametrize('mode',['empty','fixed','abort'])
def test_one_global_policy_controls_all_rules_and_ignores_raw_per_row_overrides(runner,mode):
    source_frame(runner,pd.DataFrame({'Code':pd.Series(GLOBAL_POLICY_ROWS,dtype='string')}))
    rules=[
        {'name':'A','column':'Code','function':'delimiter','delimiter':'-','part_number':1,'error_mode':'empty'},
        {'name':'B','column':'Code','function':'delimiter','delimiter':'-','part_number':2,'error_mode':'abort'},
        {'name':'C','column':'Code','function':'delimiter','delimiter':'-','part_number':3,'error_mode':'fixed','fixed_value':'ROW_OVERRIDE'},
        {'name':'D','column':'Code','function':'delimiter','delimiter':'-','part_number':3,'error_mode':'invalid-row-policy','fixed_value':123},
    ]
    if mode=='abort':
        with pytest.raises(ValueError) as error:extract(runner,rules,error_mode=mode,fixed_value=' 001;Ä ')
        assert 'Ergebniszeile 2' in str(error.value) and 'Code' in str(error.value) and '\"A\"' in str(error.value)
        return
    result=extract(runner,rules,error_mode=mode,fixed_value=' 001;Ä ')
    frame=result.head(10)
    expected=GLOBAL_POLICY_EXPECTED[mode]
    for column,values in expected.items():assert [ordinary(value) for value in frame[column]]==values
    assert result.row_count==5 and all(result.logical_types[column]=='text' for column in expected)


@pytest.mark.parametrize('empty',[False,True])
@pytest.mark.parametrize('policy',[{'error_mode':'unknown','fixed_value':''},{'error_mode':'fixed','fixed_value':123}])
def test_invalid_global_policy_rejected_once_even_without_input_rows(runner,empty,policy):
    source_frame(runner,pd.DataFrame({'Text':pd.Series([] if empty else ['ABC'],dtype='string')}))
    with pytest.raises(ValueError):extract(runner,[{'name':'Part','column':'Text','function':'left','count':1}],**policy)


def test_new_feature_uses_new_source_tree_not_legacy_7313():
    import app
    import app.branding
    root=Path(__file__).resolve().parents[1]
    assert Path(app.__file__).resolve().parent.parent==root
    assert app.branding.APP_VERSION=='7.5.1.1'


def test_types_formats_provenance_order_and_input_table_are_preserved(runner):
    from app.provenance import PROVENANCE_SOURCE_FILE,PROVENANCE_SOURCE_ROW
    frame=pd.DataFrame({'ID':['003','001','002'],'Text':['00123456789012345678','=1+1','A\0B'],
        'Integer':pd.Series([5,0,None],dtype='Int64'),'Float':pd.Series([5.0,1.25,None],dtype='Float64'),
        'Boolean':pd.Series([True,False,None],dtype='boolean'),
        'Date':[date(2026,11,4),date(2026,10,31),None],
        'Stamp':[datetime(2026,11,4,12,34,56,123456),datetime(2026,10,31),None],
        PROVENANCE_SOURCE_FILE:['A.csv','A.csv','B.csv'],PROVENANCE_SOURCE_ROW:[3,1,2]})
    formats={'Date':'%d.%m.%Y','Stamp':'%d.%m.%Y %H:%M:%S.%f'}
    source=source_frame(runner,frame,display_formats=formats)
    original=pd.concat(list(runner._store().iter_chunks(source,columns=list(frame.columns))),ignore_index=True)
    rules=[{'name':'Copy_'+name,'column':name,'function':'left','count':50000}
           for name in ['Text','Integer','Float','Boolean','Date','Stamp']]
    result=extract(runner,rules)
    result_frame=pd.concat(list(runner._store().iter_chunks(result,columns=list(frame.columns)+[r['name'] for r in rules])),ignore_index=True)
    pd.testing.assert_frame_equal(result_frame[list(frame.columns)],original)
    pd.testing.assert_frame_equal(pd.concat(list(runner._store().iter_chunks(source,columns=list(frame.columns))),ignore_index=True),original)
    assert result.row_count==3 and result_frame['ID'].tolist()==['003','001','002']
    for name,kind in source.logical_types.items():assert result.logical_types[name]==kind
    assert result.display_formats==formats
    assert all(result.logical_types[rule['name']]=='text' for rule in rules)
    expected={'Copy_Text':['00123456789012345678','=1+1','A\0B'],'Copy_Integer':['5','0',None],
              'Copy_Float':['5.0','1.25',None],'Copy_Boolean':['True','False',None],
              'Copy_Date':['04.11.2026','31.10.2026',None],
              'Copy_Stamp':['04.11.2026 12:34:56.123456','31.10.2026 00:00:00.000000',None]}
    for column,values in expected.items():assert [ordinary(v) for v in result_frame[column]]==values


def workflow_rules():
    return [
        {'name':'Left','column':'Code','function':'left','count':2},
        {'name':'Middle','column':'Code','function':'delimiter','delimiter':'-','part_number':2},
        {'name':'Suffix','column':'Code','function':'delimiter','delimiter':'-','part_number':3},
        {'name':'DateText','column':'Day','function':'left','count':10},
        {'name':'AmountText','column':'Amount','function':'left','count':50},
        {'name':'FlagText','column':'Flag','function':'left','count':50},
        {'name':'NoteCopy','column':'Note','function':'left','count':50000},
        {'name':'Empty','column':'Code','function':'position','start':1,'count':0},
    ]


def scenario_for_csv(tmp_path):
    path=tmp_path/'input.csv'
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream,delimiter=';',quoting=csv.QUOTE_ALL);writer.writerow(WORKFLOW_COLUMNS);writer.writerows(WORKFLOW_RAW)
    steps=[task('csv_load','load',file=str(path),csv_format_mode='manual',encoding='utf-8-sig',delimiter=';',
                quote_character='"',header_mode='first_row',discovered_columns=WORKFLOW_COLUMNS),
        task('convert_data_type','convert','load',rules=[{'column':'Day','operations':['to_date']},
             {'column':'Amount','operations':['to_float']},{'column':'Flag','operations':['to_boolean']}],
             conversion_error_mode='error',decimal_separator=',',source_date_format='%d.%m.%Y',target_date_format='%d.%m.%Y'),
        task('extract_text_parts','extract','convert',extractions=workflow_rules(),error_mode='fixed',fixed_value=' (missing) '),
        task('filter_rows','filter','extract',case_sensitive=True,conditions=[{'column':'Middle','operator':'starts_with','value':'00'}]),
        task('sort_rows','sort','filter',columns=[{'column':'ID','ascending':True}]),
        task('csv_row_export','csv','sort',output_subdirectory='row_csv',filename_column='ID',duplicate_names='abort',
             selected_columns=EXPORT_COLUMNS,selected_columns_order=EXPORT_COLUMNS,delimiter_mode='semicolon'),
        task('excel_export','xlsx','sort',output_file_name='extraction.xlsx',overwrite=True,include_run_info=False,
             sheets=[{'input':'source','sheet_name':'Data','selected_columns':WORKFLOW_COLUMNS+[r['name'] for r in workflow_rules()]}])]
    scenario={'id':'extraction_workflow','name':'Independent extraction workflow','steps':steps,'options':{}}
    recalculate_scenario_schemas(scenario)
    return scenario,path


def workbook_cells(path):
    ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with ZipFile(path) as package:
        shared=[]
        if 'xl/sharedStrings.xml' in package.namelist():
            shared=[''.join(t.text or '' for t in item.findall('.//m:t',ns)) for item in ET.fromstring(package.read('xl/sharedStrings.xml'))]
        sheet=ET.fromstring(package.read('xl/worksheets/sheet1.xml'))
        assert sheet.findall('.//m:f',ns)==[], 'Formula-looking extracted values must remain text'
        rows=[];kinds=[]
        for xmlrow in sheet.findall('m:sheetData/m:row',ns):
            row={};types={}
            for cell in xmlrow.findall('m:c',ns):
                letters=''.join(c for c in cell.attrib['r'] if c.isalpha());index=0
                for char in letters:index=index*26+ord(char)-64
                kind=cell.attrib.get('t','n');v=cell.find('m:v',ns);raw=v.text if v is not None else None
                row[index-1]=''.join(t.text or '' for t in cell.findall('.//m:t',ns)) if kind=='inlineStr' else shared[int(raw)] if kind=='s' and raw is not None else raw
                types[index-1]=kind
            rows.append(row);kinds.append(types)
    return rows,kinds


def test_real_saved_csv_conversion_extract_filter_sort_native_csv_xlsx_and_reimport(tmp_path):
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'logs',True)
    paths.scenarios_dir.mkdir(parents=True);paths.logs_dir.mkdir()
    repository=ScenarioRepository(paths);scenario,input_path=scenario_for_csv(tmp_path);original_bytes=input_path.read_bytes()
    original_rules=copy.deepcopy(scenario['steps'][2]['settings']['extractions'])
    repository.save_scenario(scenario);saved=repository.get_scenario(scenario['id'])
    assert saved['steps'][2]['settings']['extractions']==original_rules
    assert saved['steps'][2]['settings']['error_mode']=='fixed'
    assert saved['steps'][2]['settings']['fixed_value']==' (missing) '
    assert ScenarioRunner.validate(saved)==[]
    preview=ScenarioRunner(repository,paths,copy.deepcopy(saved),run_id='preview')
    try:
        outcome=preview.preview('extract',row_limit=100)
        assert outcome['status'] in {'success','warning'},outcome
        preview_data=preview.values['extract'].head(100)
        assert preview_data['ID'].tolist()==['002','001','003']
        for expected,row in zip(WORKFLOW_EXTRACTED,preview_data.to_dict('records')):
            for column,value in expected.items():assert ordinary(row[column])==value
    finally:preview.close()
    runner=ScenarioRunner(repository,paths,copy.deepcopy(saved),run_id='full');runner.chunk_size=2
    try:
        result=runner.run();assert result['status'] in {'success','warning'},result
        assert [s['status'] for s in result['steps']]==['success']*5+['warning','success']
        assert result['warnings']==['CSV-Export: Zeilenumbrüche in 1 Zelle(n) aus 1 Datensatz/Datensätzen durch Leerzeichen ersetzt']
        fallback=[line for line in result['log'] if 'fehlgeschlagene Extraktion(en)' in line]
        assert len(fallback)==1 and '2 fehlgeschlagene Extraktion(en); NULL-Ersatz: 0; fester Ersatzwert: 2' in fallback[0]
        examples=[line for line in result['log'] if 'Extraktion von Teiltexten: Beispiel:' in line]
        assert len(examples)==2 and all('Ergebniszeile 3' in line and 'Quellspalte \"Code\"' in line for line in examples)
        assert any('Neue Spalte \"Middle\"' in line for line in examples)
        assert any('Neue Spalte \"Suffix\"' in line for line in examples)
        raw,converted,extracted,sorted_ref=[runner.values[key] for key in ['load','convert','extract','sort']]
        assert {c:raw.logical_types[c] for c in WORKFLOW_COLUMNS}=={c:'text' for c in WORKFLOW_COLUMNS}
        assert converted.logical_types['Day']=='date' and converted.logical_types['Amount']=='float' and converted.logical_types['Flag']=='boolean'
        assert extracted.display_formats==converted.display_formats
        for column,kind in converted.logical_types.items():assert extracted.logical_types[column]==kind
        assert all(extracted.logical_types[r['name']]=='text' for r in original_rules)
        assert extracted.row_count==converted.row_count==raw.row_count==3
        pd.testing.assert_frame_equal(extracted.head(100)[WORKFLOW_COLUMNS],converted.head(100)[WORKFLOW_COLUMNS])
        pd.testing.assert_frame_equal(extracted.head(100),preview_data)
        assert sorted_ref.head(100)['ID'].tolist()==['001','002']
        csv_folder=Path(next(s['result_file'] for s in result['steps'] if s['type']=='csv_row_export'))
        xlsx=Path(next(s['result_file'] for s in result['steps'] if s['type']=='excel_export'))
        assert sorted(p.name for p in csv_folder.glob('*.csv'))==['001.csv','002.csv']
        by_id={row['ID']:row for row in WORKFLOW_EXTRACTED}
        for key in ['001','002']:
            file=csv_folder/(key+'.csv')
            with file.open('r',encoding='utf-8-sig',newline='') as stream:rows=list(csv.reader(stream,delimiter=';'))
            assert rows==[EXPORT_COLUMNS,CSV_ROWS[key]]
            imported=runner._execute_step(task('csv_load','reimport_csv',file=str(file),csv_format_mode='manual',delimiter=';',
                      encoding='utf-8-sig',header_mode='first_row',discovered_columns=EXPORT_COLUMNS)).value
            assert {name:imported.logical_types[name] for name in EXPORT_COLUMNS}=={name:'text' for name in EXPORT_COLUMNS}
            assert imported.head(1)[EXPORT_COLUMNS].iloc[0].tolist()==rows[1]
        headers=WORKFLOW_COLUMNS+[r['name'] for r in original_rules]
        physical,kinds=workbook_cells(xlsx)
        assert [physical[0].get(i) for i in range(len(headers))]==headers
        assert len(physical)==3
        for offset,key in enumerate(['001','002'],1):
            row,cell_types=physical[offset],kinds[offset]
            for column in EXPORT_COLUMNS:
                index=headers.index(column)
                assert row.get(index)==by_id[key][column]
                assert cell_types.get(index) in {'inlineStr','s'}
            assert cell_types[headers.index('Flag')]=='b'
            assert row[headers.index('Flag')]==('0' if key=='001' else '1')
            assert cell_types[headers.index('Amount')]=='n'
            assert Decimal(row[headers.index('Amount')])==(Decimal('1.25') if key=='001' else Decimal('5'))
            assert cell_types[headers.index('Day')]=='n'
        imported_xlsx=runner._execute_step(task('excel_load','reimport_xlsx',file=str(xlsx),sheet='Data',
                          header_mode='first_row',discovered_columns=headers)).value
        assert all(imported_xlsx.logical_types[name]=='text' for name in headers)
        imported_rows=imported_xlsx.head(10).to_dict('records')
        for key,row in zip(['001','002'],imported_rows):
            for column in EXPORT_COLUMNS:
                expected=XLSX_REIMPORT_EMPTY if column=='Empty' else by_id[key][column]
                assert ordinary(row[column])==expected
        assert input_path.read_bytes()==original_bytes
    finally:runner.close()


def test_nul_remains_in_extraction_and_existing_xlsx_boundary_logs_sanitization(runner):
    source_frame(runner,pd.DataFrame({'Text':pd.Series(['A\0B'],dtype='string')}))
    extracted=extract(runner,[{'name':'Part','column':'Text','function':'position','start':2,'count':1}])
    assert extracted.head(1)['Part'].tolist()==['\0']
    runner.values['parts']=extracted
    saved=runner._execute_step(task('excel_export','nul_export','parts',output_file_name='control_character.xlsx',overwrite=True,
        include_run_info=False,sheets=[{'input':'source','sheet_name':'Data','selected_columns':['Part']}]))
    rows,kinds=workbook_cells(saved.result_file)
    assert rows[1][0]=='' and kinds[1][0] in {'inlineStr','s'}
    assert extracted.head(1)['Part'].tolist()==['\0']
    assert any("Excel-Export: 1 unzulässige Steuerzeichen im Tabellenblatt 'Data' entfernt" in line for line in runner.log_messages)


def test_saved_scenario_and_source_rename_rewrite_only_column_references(tmp_path):
    from app.core.step_rename_columns import update_after_step_rename
    source_a=task('csv_load','a',discovered_columns=['ID','Code']);source_a['name']='First'
    source_b=task('csv_load','b',discovered_columns=['ID']);source_b['name']='Second'
    merge=task('multi_source_consolidate','merged',keys=[{'source_1':'ID','source_2':'ID'}],
               source_column_prefixes={'source_1':'First','source_2':'Second'})
    merge['inputs']={'source_1':'a','source_2':'b'}
    rule={'name':'First.Code Copy','column':'First.Code','function':'delimiter','delimiter':'First.Code','part_number':1}
    steps=[source_a,source_b,merge,task('extract_text_parts','parts','merged',extractions=[rule],error_mode='fixed',fixed_value='First.Code')]
    previous=copy.deepcopy(steps);steps[0]['name']='Renamed'
    assert update_after_step_rename(previous,steps,0)
    actual=steps[-1]['settings']['extractions'][0]
    assert actual=={**rule,'column':'Renamed.Code'}
    scenario={'id':'rename_recipe','name':'Saved extraction settings','steps':steps,'options':{}}
    recalculate_scenario_schemas(scenario)
    assert 'Renamed.Code' in steps[-1]['schema'] and 'First.Code Copy' in steps[-1]['schema']
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'logs',True)
    paths.scenarios_dir.mkdir(parents=True);paths.logs_dir.mkdir()
    repository=ScenarioRepository(paths);repository.save_scenario(scenario)
    saved=repository.get_scenario(scenario['id'])
    assert saved['steps'][-1]['settings']['extractions']==[actual]
    assert saved['steps'][-1]['settings']['fixed_value']=='First.Code'
    # Existing saved scenarios without the new task do not acquire an invented
    # extraction config or lose their unknown-but-preserved extension fields.
    legacy={'id':'legacy','name':'7313 saved settings','app_version':'7.3.1.3','steps':[copy.deepcopy(source_a)],
            'options':{},'custom_note':'unchanged'}
    repository.save_scenario(legacy);loaded=repository.get_scenario('legacy')
    assert loaded['custom_note']=='unchanged' and loaded['steps'][0]['type']=='csv_load'
    assert 'extractions' not in loaded['steps'][0]['settings']


@pytest.mark.parametrize('function,parameters,expected',[
    ('left',{'count':2},['AB','NO']),('right',{'count':2},['DE','NO']),
    ('position',{'start':4,'count':6},['001234','']),
    ('delimiter',{'delimiter':'-','part_number':2},['001234',' 001;Ä ']),
])
def test_actual_gui_function_selection_saved_json_reopen_then_runtime(runner,function,parameters,expected):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    pytest.importorskip('PySide6')
    from PySide6.QtCore import QCoreApplication,QEvent,Qt
    from PySide6.QtWidgets import QApplication,QLabel,QRadioButton
    from app.ui.dialogs import InlineRadioChoice,SettingsPage
    app=QApplication.instance() or QApplication(['independent-text-extraction-workflow'])
    source_frame(runner,pd.DataFrame({'Code':pd.Series(['AB-001234-DE','NO'],dtype='string')}))
    page=SettingsPage('extract_text_parts',{'extractions':[]});reopened=None
    try:
        page.set_available_columns(['Code']);editor=page.widgets['extractions']
        assert not any('Position und Teilnummer beginnen bei 1' in label.text() or 'AB-001234-DE' in label.text()
                       for label in page.findChildren(QLabel))
        editor.add_extraction({'name':'Part','column':'Code'});controls=editor.controls(0)
        controls['function'].setCurrentIndex(controls['function'].findData(function))
        for key,value in parameters.items():
            target='parameter_b' if (function=='position' and key=='count') or key=='part_number' else 'parameter_a'
            controls[target].setText(str(value))
        assert [editor.table.horizontalHeaderItem(i).text() for i in [3,4]]==['Parameter A','Parameter B']
        expected_prefixes={'left':['Anzahl',''],'right':['Anzahl',''],
                           'position':['Position','Anzahl'],'delimiter':['Trennzeichen','Teilnummer']}[function]
        for key,prefix in zip(['parameter_a','parameter_b'],expected_prefixes):
            label=controls[key].findChild(QLabel,'FilterRangePrefix')
            assert label is not None and label.text()==prefix
            assert label.focusPolicy()==Qt.FocusPolicy.NoFocus
            assert label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert controls['parameter_a'].isEnabled()
        assert controls['parameter_b'].isEnabled()==(function in {'position','delimiter'})
        if function in {'left','right'}:assert controls['parameter_b'].text()==''
        assert 'error_mode' not in controls and 'fixed_value' not in controls
        mode='fixed' if function=='delimiter' else 'empty'
        global_mode=page.widgets['error_mode']
        assert isinstance(global_mode,InlineRadioChoice)
        assert global_mode.count()==3 and len(global_mode.findChildren(QRadioButton))==3
        assert [global_mode.findData(value) for value in ['empty','fixed','abort']]==[0,1,2]
        assert page.widgets['fixed_value'].minimumWidth()==page.widgets['fixed_value'].maximumWidth()==220
        global_mode.setCurrentIndex(global_mode.findData(mode))
        if mode=='fixed':page.widgets['fixed_value'].setText(' 001;Ä ')
        app.processEvents();assert page.configuration_ready()
        saved=json.loads(json.dumps(page.value()))
        canonical={'name':'Part','column':'Code','function':function,**parameters}
        assert saved['extractions']==[canonical]
        assert saved['error_mode']==mode
        assert all('error_mode' not in rule and 'fixed_value' not in rule for rule in saved['extractions'])
        if mode=='fixed':assert saved['fixed_value']==' 001;Ä '
        reopened=SettingsPage('extract_text_parts',saved);reopened.set_available_columns(['Code'])
        assert reopened.value()['extractions']==[canonical]
        assert reopened.value()['error_mode']==mode
        result=runner._execute_step(task('extract_text_parts','from_gui','source',**saved)).value
        assert [ordinary(v) for v in result.head(10)['Part']]==expected
        if function=='delimiter':
            page.widgets['fixed_value'].setText('')
            app.processEvents();assert page.configuration_ready()
            empty_fixed=page.value()
            assert empty_fixed['error_mode']=='fixed' and empty_fixed['fixed_value']==''
            result=runner._execute_step(task('extract_text_parts','from_gui_empty_fixed','source',**empty_fixed)).value
            assert [ordinary(v) for v in result.head(10)['Part']]==['001234','']
        # The same real controls must block an invalid operand and the saved
        # runtime config must independently reject it, even with an empty input.
        controls['parameter_a'].setText('' if function=='delimiter' else '0' if function=='position' else '-1')
        app.processEvents();assert not page.configuration_ready()
        assert editor.validation_errors()
        invalid=page.value()
        with pytest.raises(ValueError):runner._execute_step(task('extract_text_parts','invalid_gui','source',**invalid))
    finally:
        page.close();page.deleteLater()
        if reopened is not None:reopened.close();reopened.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents()


@pytest.mark.parametrize('mode',['empty','fixed','abort'])
def test_global_policy_radio_selection_json_reopen_and_runtime(runner,mode):
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    pytest.importorskip('PySide6')
    from PySide6.QtCore import QCoreApplication,QEvent
    from PySide6.QtWidgets import QApplication,QRadioButton
    from app.ui.dialogs import InlineRadioChoice,SettingsPage
    app=QApplication.instance() or QApplication(['independent-global-policy-radios'])
    source_frame(runner,pd.DataFrame({'Code':pd.Series(['NO','AB-001234-DE'],dtype='string')}))
    rules=[{'name':'First','column':'Code','function':'delimiter','delimiter':'-','part_number':1},
           {'name':'Third','column':'Code','function':'delimiter','delimiter':'-','part_number':3}]
    page=SettingsPage('extract_text_parts',{'extractions':rules});reopened=None
    try:
        page.set_available_columns(['Code']);choice=page.widgets['error_mode'];fixed=page.widgets['fixed_value']
        assert isinstance(choice,InlineRadioChoice)
        buttons=choice.findChildren(QRadioButton)
        assert [button.text() for button in buttons]==['Leere Zelle','Fester Wert','Abbruch']
        assert fixed.minimumWidth()==fixed.maximumWidth()==220
        assert choice.layout().indexOf(fixed)==choice.layout().indexOf(buttons[1])+1
        fixed.setText(' 001;Ä ')
        buttons[choice.findData(mode)].click();app.processEvents()
        assert choice.currentData()==mode
        assert fixed.isEnabled()==(mode=='fixed')
        assert [button.isChecked() for button in buttons]==[value==mode for value in ['empty','fixed','abort']]
        assert page.configuration_ready()
        saved=json.loads(json.dumps(page.value()))
        assert saved['extractions']==rules
        assert saved['error_mode']==mode and saved['fixed_value']==(' 001;Ä ' if mode=='fixed' else '')
        assert all('error_mode' not in rule and 'fixed_value' not in rule for rule in saved['extractions'])
        reopened=SettingsPage('extract_text_parts',saved);reopened.set_available_columns(['Code'])
        assert isinstance(reopened.widgets['error_mode'],InlineRadioChoice)
        assert reopened.widgets['error_mode'].currentData()==mode
        assert reopened.widgets['fixed_value'].isEnabled()==(mode=='fixed')
        assert reopened.value()==saved
        if mode=='abort':
            with pytest.raises(ValueError) as error:
                runner._execute_step(task('extract_text_parts','global_radio','source',**reopened.value()))
            assert '1' in str(error.value) and 'Code' in str(error.value)
        else:
            result=runner._execute_step(task('extract_text_parts','global_radio','source',**reopened.value())).value
            fallback=None if mode=='empty' else ' 001;Ä '
            actual=[[ordinary(row.First),ordinary(row.Third)] for row in result.head(10).itertuples()]
            assert actual==[[fallback,fallback],['AB','DE']]
    finally:
        page.close();page.deleteLater()
        if reopened is not None:reopened.close();reopened.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents()
