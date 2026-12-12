"""Declared conversion contracts validate filter operands before any task runs."""
import copy

import pytest

from app.core.execution import ScenarioValidationError
from app.core.scenario_validation import validate_scenario
from app.paths import AppPaths
from app.runner import ScenarioRunner
from app.storage import ScenarioRepository
from app.task_catalog import STEP_TEMPLATES


def scenario_for(operation,operator,value,value2=''):
    def task(kind,ident,source='',**overrides):
        settings=copy.deepcopy(STEP_TEMPLATES[kind]);settings.update(overrides)
        return {'id':ident,'name':ident,'type':kind,'inputs':{'source':source} if source else {},'output':ident,'settings':settings}
    return {'id':'declared_filter','name':'Declared filter','steps':[
        task('csv_load','input',file='file_must_not_be_read.csv',discovered_columns=['Value'],selected_columns=['Value']),
        task('convert_data_type','typed','input',rules=[{'column':'Value','operations':[operation]}]),
        task('filter_rows','filtered','typed',conditions=[{'column':'Value','operator':operator,'value':value,'value2':value2}]),
        task('excel_export','export','filtered',output_file_name='must_not_publish.xlsx',sheets=[{'input':'source','sheet_name':'Data','selected_columns':['Value']}]),
    ]}


@pytest.mark.parametrize('operation,operator,value,value2,message',[
    ('to_integer','equals','bad','','endliche Zahl'),
    ('to_float','not_equals','bad','','endliche Zahl'),
    ('to_float','in',['1,25','bad'],'','Listenwert 2'),
    ('to_boolean','in',['ja','bad'],'','Boolean'),
    ('to_date','between','01.10.2026','31.02.2026','gültiges Datum'),
    ('to_integer','between','10','1','untere Zahlengrenze'),
])
def test_declared_invalid_filter_is_rejected_before_source_or_table_store_initialization(tmp_path,monkeypatch,operation,operator,value,value2,message):
    paths=AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'logs',True)
    repository=ScenarioRepository(paths)
    scenario=scenario_for(operation,operator,value,value2)
    before=copy.deepcopy(scenario)
    runner=ScenarioRunner(repository,paths,scenario)
    def forbidden(*args,**kwargs):pytest.fail('Preflight must reject before any runtime store/task/source access')
    monkeypatch.setattr(runner,'_init_table_store',forbidden)
    try:
        with pytest.raises(ScenarioValidationError) as error:runner.run()
        assert message in str(error.value) and 'Spalte \"Value\"' in str(error.value)
        assert scenario==before
    finally:runner.close()


def test_unknown_mutated_column_does_not_guess_date_or_numeric_type_from_literals():
    scenario=scenario_for('to_date','between','01.10.2026','31.10.2026')
    changed={'id':'replacement','name':'replacement','type':'replace_column_values','inputs':{'source':'typed'},'output':'changed',
             'settings':{'rules':[{'column':'Value','old_value':'old','new_value':'new'}]}}
    scenario['steps'].insert(2,changed)
    scenario['steps'][3]['inputs']['source']='changed'
    assert validate_scenario(scenario)==[]


def test_new_text_conversion_overrides_earlier_date_declaration():
    scenario=scenario_for('to_date','between','01.10.2026','31.10.2026')
    assert validate_scenario(scenario)==[]
    converted={'id':'as_text','name':'as_text','type':'convert_data_type','inputs':{'source':'typed'},'output':'as_text',
               'settings':{'rules':[{'column':'Value','operations':['to_string']}]}}
    scenario['steps'].insert(2,converted)
    scenario['steps'][3]['inputs']['source']='as_text'
    errors=validate_scenario(scenario)
    assert len(errors)==1 and 'endliche Zahl' in errors[0] and 'Spalte \"Value\"' in errors[0]


def invalid_consolidation(with_filter=False):
    sources=[{'name':name,'type':'csv_load','inputs':{},'output':name,'settings':{'file':name+'.csv'}}
             for name in ('one','two','three')]
    settings=copy.deepcopy(STEP_TEMPLATES['multi_source_consolidate'])
    settings.update(prefix_source_columns=False,keys=[{'source_1':'Name','source_2':'Name','source_3':'Name'}]*2)
    steps=[*sources,{'id':'merged','name':'Merge','type':'multi_source_consolidate',
        'inputs':{'source_1':'one','source_2':'two','source_3':'three'},'output':'merged','settings':settings}]
    if with_filter:
        steps.append({'id':'filtered','name':'Filter','type':'filter_rows','inputs':{'source':'merged'},'output':'filtered',
                      'settings':{'conditions':[{'column':'Name','operator':'contains','value':'A'}]}})
    return {'steps':steps}


def test_non_filter_scenario_does_not_enter_filter_metadata_path(monkeypatch):
    from app.core import scenario_validation
    def forbidden(*args,**kwargs):pytest.fail('Unrelated scenarios must not compute filter metadata')
    monkeypatch.setattr(scenario_validation,'declared_filter_metadata',forbidden)
    errors=scenario_validation.validate_scenario(invalid_consolidation(),require_export=False)
    assert any('eindeutig zugeordnet' in error for error in errors)


def test_invalid_consolidation_with_filter_keeps_normal_validation_error():
    errors=validate_scenario(invalid_consolidation(with_filter=True),require_export=False)
    assert any('eindeutig zugeordnet' in error for error in errors)
