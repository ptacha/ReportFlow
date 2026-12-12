"""Three-source CSV -> consolidated single key -> XLSX with balance."""
from __future__ import annotations
import copy
from pathlib import Path
import pytest

from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES
from app.system_columns import service_column_name


def csv_step(name,path,cols):
    opts=copy.deepcopy(STEP_TEMPLATES['csv_load'])
    opts.update(file=str(path),delimiter=';',discovered_columns=cols,selected_columns=cols)
    return {'id':name,'name':name,'type':'csv_load','output':name,'inputs':{},'settings':opts,'schema':cols}


def export_step(path,columns):
    opts=copy.deepcopy(STEP_TEMPLATES['excel_export'])
    opts.update(output_file_name=str(path),overwrite=True,include_run_info=False,
        sheets=[{'input':'source','sheet_name':'Konsolidiert','selected_columns':columns,'rename_columns':{}}])
    return {'id':'save','name':'XLSX Export','type':'excel_export','output':'save','inputs':{'source':'combined'},'settings':opts,'schema':columns}


def run_case(tmp_path,scenario_name,*,key_scope,add_proof=True,conflict='join_unique',source_conflicts=True,missing=False):
    tmp_path=tmp_path/scenario_name
    tmp_path.mkdir(parents=True,exist_ok=True)
    # A is present in all; B in 1,2; C in 2,3; D in 3; E in 1
    a=tmp_path/'A.csv'; b=tmp_path/'B.csv'; c=tmp_path/'C.csv'
    a.write_text('Dateiname;Status;Nur_A\nA.pdf;Neu;100\nB.pdf;Offen;200\nE.pdf;Archiv;300\n'+ (';Unvollstaendig;400\n' if missing else ''),encoding='utf-8')
    b.write_text('Dateiname;Status;Nur_B\nA.pdf;Geprueft;10\nB.pdf;Offen;20\nC.pdf;Zusatz;30\n',encoding='utf-8')
    c.write_text('Filename;Status;Nur_C\nA.pdf;Fertig;1\nC.pdf;Neu;2\nD.pdf;Alt;3\n',encoding='utf-8')
    settings=copy.deepcopy(STEP_TEMPLATES['multi_source_consolidate'])
    settings.update(prefix_source_columns=False, keys=[{'source_1':'Dateiname','source_2':'Dateiname','source_3':'Filename'}],
        key_transformations=['trim'],key_scope=key_scope,value_conflict=conflict,
        separator_mode='semicolon',add_source_proof_column=add_proof)
    steps=[
        csv_step('one',a,['Dateiname','Status','Nur_A']),
        csv_step('two',b,['Dateiname','Status','Nur_B']),
        csv_step('three',c,['Filename','Status','Nur_C']),
        {'id':'cons','name':'Konsolidierung','type':'multi_source_consolidate','output':'combined',
         'inputs':{'source_1':'one','source_2':'two','source_3':'three'},'settings':settings,
         'schema':['Dateiname','Status','Nur_A','Nur_B','Nur_C',service_column_name('Datenquellen')]},
        export_step(tmp_path/'result.xlsx',['Dateiname','Status','Nur_A','Nur_B','Nur_C']+
                    ([service_column_name('Datenquellen')] if add_proof else [])),
    ]
    paths=AppPaths(tmp_path, tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'data/logs',True)
    paths.scenarios_dir.mkdir(parents=True,exist_ok=True)
    paths.logs_dir.mkdir(parents=True,exist_ok=True)
    r=ScenarioRunner(ScenarioRepository(paths),paths,{'id':scenario_name,'name':scenario_name,'options':{},'steps':steps},run_id=scenario_name)
    try:
        result=r.run()
        if result['status'] not in ('success','warning'):
            print('RUN_FAILED',result['error'])
        assert result['status'] in ('success','warning'),result['error']
        assert (tmp_path/'result.xlsx').exists()
        b=result['datensatzbilanz']
        print('SCENARIO',scenario_name,'STATUS',result['status'],'BALANCE',b['status'], 'OUTPUT',str(b['exports'][0]))
        assert b['status']=='OK',b
        report=b['exports'][0]
        assert report['source_rows']==9+(1 if missing else 0)
        assert report['rows']== (1 if key_scope=='common' else 5+(1 if missing else 0))
        assert report['included']== (3 if key_scope=='common' else 9+(1 if missing else 0))
        assert report['excluded']== (6+(1 if missing else 0) if key_scope=='common' else 0)
        assert report['unexplained']==0
        assert report['status']=='OK'
        df=r.values['combined'].head(100)
        assert len(df)==report['rows']
        assert 'Filename' not in df.columns
        assert 'Dateiname' in df.columns
        assert df.iloc[0]['Status']=='Neu; Geprueft; Fertig'
        assert (service_column_name('Datenquellen') in df.columns)==add_proof
        from openpyxl import load_workbook
        wb=load_workbook(tmp_path/'result.xlsx', read_only=True, data_only=True)
        try:
            cols=next(wb['Konsolidiert'].values)
            assert 'Dateiname' in cols and 'Filename' not in cols
        finally:
            wb.close()
    finally:
        r.close()


@pytest.mark.parametrize('scope', ['all','common'])
@pytest.mark.parametrize('proof', [True,False])
def test_e2e_three_csv_mixed_keys_and_xlsx(tmp_path,scope,proof):
    run_case(tmp_path,f'three_{scope}_{proof}',key_scope=scope,add_proof=proof)


@pytest.mark.parametrize('scope', ['all','common'])
def test_e2e_missing_keys_and_xlsx(tmp_path,scope):
    run_case(tmp_path, f'blank_{scope}',key_scope=scope,missing=True)
