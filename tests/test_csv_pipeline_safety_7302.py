"""Связанные задачи CSV: реальные файлы между последовательными экспортами."""
from __future__ import annotations

import copy
import csv
import itertools
from pathlib import Path

import pytest

from test_csv_roundtrip_safety_7302 import runner, export_step, import_step, write_source, test_values, COLUMNS
from app.core.scenario_analysis import analyze_scenario


@pytest.mark.parametrize('mode,delimiter',[('semicolon',';'),('comma',','),('tab','\t'),('pipe','|')])
@pytest.mark.parametrize('quote',['"',"'",''])
@pytest.mark.parametrize('reuse',['first_csv','merge_folder'])
def test_source_csv_export_import_export_and_excel_reused_table(runner,tmp_path,mode,delimiter,quote,reuse):
    rows=test_values(delimiter,quote);source=tmp_path/'external.csv';write_source(source,rows)
    original=source.read_bytes()
    root=runner.repository.results_dir('safe');stamp=runner._run_output_stamp
    first_folder=root/('CSV-Export_'+stamp)
    first=export_step('csv_one',delimiter_mode=mode,custom_delimiter=delimiter,quote_character=quote)
    if reuse=='first_csv':
        readback=import_step(first_folder/'F00.csv',delimiter,quote,ident='readback')
        expected=rows[:1]
    else:
        settings=import_step(source,delimiter,quote)['settings'];settings.pop('file')
        settings.update(source_directory=str(first_folder),recursive=False,header_mode='each_file')
        readback={'id':'readback','name':'readback','type':'csv_merge','output':'readback','inputs':{},'settings':settings}
        expected=rows
    second=export_step('csv_two',source='readback',delimiter_mode=mode,custom_delimiter=delimiter,quote_character=quote)
    excel={'id':'xlsx','name':'xlsx','type':'excel_export','inputs':{'source':'readback'},'output':'xlsx',
           'settings':{'output_file_name':str(tmp_path/'result.xlsx'),'overwrite':True,'include_run_info':False,
                       'sheets':[{'input':'source','sheet_name':'Result','selected_columns':COLUMNS,'selected_columns_order':COLUMNS,'rename_columns':{}}]}}
    # Third CSV consumes the Excel task's table, not a re-created test table.
    third=export_step('csv_three',source='xlsx',delimiter_mode=mode,custom_delimiter=delimiter,quote_character=quote)
    scenario={'id':'safe','name':'CSV round trip','options':{'chunk_rows':500},'steps':[
        import_step(source,ident='source'), first,readback,second,excel,third]}
    issues=analyze_scenario(scenario,results_dir=root,paths=runner.paths,output_stamp=stamp)
    assert not [x for x in issues if x.severity=='error'],issues
    assert len([x for x in issues if x.code=='csv_output_numbered'])==2
    runner.scenario=scenario
    result=runner.run();assert result['status']=='success',result.get('error')
    assert runner.values['readback'].head(100)[COLUMNS].to_dict('records')==expected
    csv_folders=[Path(x) for x in result['result_files'] if Path(x).is_dir()]
    assert [p.name for p in csv_folders]==[first_folder.name,first_folder.name+'_2',first_folder.name+'_3']
    assert source.read_bytes()==original
    for folder in csv_folders[1:]:
        for row in expected:
            table=runner._csv_load(import_step(folder/f'{row["ID"]}.csv',delimiter,quote,ident='final'))
            assert table.head(10)[COLUMNS].to_dict('records')==[row]
    assert result['datensatzbilanz']['status']=='OK'
