"""Статусы подписи и восстановление без обнуления повреждённых сценариев."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.pdf_external_tools import _signature_result, examine_pdf_externally, MAX_CAPTURE_CHARS
from app.core.scenario_validation import validate_scenario
from app.core.scenario_analysis import analyze_scenario
from app.paths import AppPaths
from app.storage import ScenarioRepository
from app.system_columns import service_column_name
from app.runner import ScenarioRunner


@pytest.mark.parametrize('status', [0, 2])
def test_unsigned_pdf_is_not_an_execution_error(status):
    result=_signature_result("File 'plain.pdf' does not contain any signatures\n", '', status)
    assert result[service_column_name('Signaturprüfung')]=='Keine'
    assert result[service_column_name('Anzahl Signaturen')]==0


@pytest.mark.parametrize('status', [0, 2])
@pytest.mark.parametrize('verdict', ['Signature is Valid.', 'Valid', 'VALID.'])
def test_valid_signature_keeps_certificate_caveat(status,verdict):
    result=_signature_result(f'Signature #1:\n - Signature Validation: {verdict}\n - Certificate Validation: Certificate issuer is not Trusted.', '', status)
    assert result[service_column_name('Anzahl Signaturen')]==1
    assert result[service_column_name('Signaturprüfung')]=='Integrität gültig (Zertifikat separat prüfen)'
    assert 'Certificate issuer' in result[service_column_name('Signaturinformationen')]


@pytest.mark.parametrize('status', [0, 2, 99])
@pytest.mark.parametrize('verdict', ['Digest Mismatch.', 'Signature is Invalid.', 'Decoding Error.', 'Signature is not valid', 'Validation failed'])
def test_invalid_signature_keeps_count_and_diagnostics(status,verdict):
    result=_signature_result(f'Signature #1:\n  - Signature Validation: {verdict}', 'extra diagnostic', status)
    assert result[service_column_name('Signaturprüfung')]=='Integrität ungültig'
    assert result[service_column_name('Anzahl Signaturen')]==1
    assert verdict in result[service_column_name('Signaturinformationen')]
    assert 'extra diagnostic' in result[service_column_name('Signaturinformationen')]


@pytest.mark.parametrize('verdict', ['not verified', 'Signature has not yet been verified.', 'unknown', 'possibly valid'])
def test_unknown_verdict_is_never_silently_valid(verdict):
    result=_signature_result(f'Signature #1:\n - Signature Validation: {verdict}', '', 0)
    assert result[service_column_name('Signaturprüfung')]=='Nicht eindeutig'


@pytest.mark.parametrize('status', [0,2,99,None])
def test_empty_tool_response_is_never_no_signatures(status):
    result=_signature_result('', '', status)
    assert result[service_column_name('Signaturprüfung')]!='Keine'
    assert service_column_name('Anzahl Signaturen') not in result


def test_mixed_multiple_signatures_do_not_hide_one_invalid():
    output='Signature #1:\n - Signature Validation: Signature is Valid.\nSignature #2:\n - Signature Validation: Digest Mismatch.'
    result=_signature_result(output,'',2)
    assert result[service_column_name('Signaturprüfung')]=='Integrität ungültig' and result[service_column_name('Anzahl Signaturen')]==2


def test_missing_validation_line_does_not_produce_valid():
    result=_signature_result('Signature #1:\n - Signature Validation: Signature is Valid.\nSignature #2:', '',0)
    assert result[service_column_name('Signaturprüfung')]=='Nicht eindeutig' and result[service_column_name('Anzahl Signaturen')]==2


@pytest.mark.parametrize('error,expected', [('Zeitüberschreitung','Zeitüberschreitung'),('module could not start','Fehler')])
def test_technical_failure_preserves_available_details(error,expected):
    result=_signature_result('Signature #1:',error,None)
    assert result[service_column_name('Signaturprüfung')]==expected and result[service_column_name('Anzahl Signaturen')]==1
    assert error in result[service_column_name('Signaturinformationen')]


def test_signatures_use_offline_arguments_and_no_unsafe_retry(tmp_path):
    settings={'pdf_analysis_depth':4,'_resolved_tools':{'pdfsig':'test_pdfsig'}}
    with patch('app.pdf_external_tools._run',return_value=('', 'unknown option',99)) as run:
        result=examine_pdf_externally(tmp_path/'plain.pdf',settings)
    assert run.call_count==1
    assert run.call_args.args[1]==['-nocert','-no-ocsp',str(tmp_path/'plain.pdf')]
    assert result[service_column_name('Signaturprüfung')]=='Fehler'


def test_unavailable_signature_module_stays_unavailable(tmp_path):
    result=examine_pdf_externally(tmp_path/'plain.pdf',{'pdf_analysis_depth':5,'_resolved_tools':{'pdfsig':''}})
    assert result[service_column_name('Signaturprüfung')]=='Nicht verfügbar'


def test_signature_diagnostics_are_bounded_but_count_uses_full_text():
    text=('X'*5000+'\n')+'Signature #1:\n - Signature Validation: Digest Mismatch.'
    result=_signature_result(text, '',2)
    assert result[service_column_name('Signaturprüfung')]=='Integrität ungültig' and result[service_column_name('Anzahl Signaturen')]==1
    assert len(result[service_column_name('Signaturinformationen')])<=MAX_CAPTURE_CHARS


@pytest.mark.parametrize('steps',[None,{},'invalid',42,False,[None],[42],[{'type':[]}],[{'settings':None}],[{'inputs':{'source':[]}}]])
def test_malformed_scenario_has_errors_in_both_validators_without_mutation(steps):
    scenario={'id':'invalid','name':'invalid','steps':steps}
    before=copy.deepcopy(scenario)
    assert validate_scenario(scenario)
    issues=analyze_scenario(scenario,check_local_paths=False)
    assert issues and all(issue.severity=='error' for issue in issues)
    assert scenario==before


def environment(tmp_path):
    return AppPaths(tmp_path,tmp_path/'data',tmp_path/'data/scenarios',tmp_path/'data/logs',True)


def test_bad_primary_recovers_valid_backup_and_preserves_bad_original(tmp_path):
    paths=environment(tmp_path);folder=paths.scenarios_dir/'safe';folder.mkdir(parents=True)
    bad=b'{"id":"safe","name":"Bad","steps":null}'
    good={'id':'safe','name':'Recovered','steps':[],'options':{}}
    primary=folder/'scenario.json';primary.write_bytes(bad)
    backup=folder/'scenario.json.bak';backup.write_text(json.dumps(good),encoding='utf-8')
    repo=ScenarioRepository(paths)
    scenario=repo.get_scenario('safe')
    assert scenario['name']=='Recovered' and scenario['steps']==[]
    assert json.loads(primary.read_text())['name']=='Recovered'
    saved_originals=list((paths.data_dir/'migration_backups').rglob('scenario.json'))
    assert any(file.read_bytes()==bad for file in saved_originals)


@pytest.mark.parametrize('backup_payload',[None,'{"steps":null}','not json'])
def test_two_invalid_copies_are_not_replaced_with_empty_scenario(tmp_path,backup_payload):
    paths=environment(tmp_path);folder=paths.scenarios_dir/'safe';folder.mkdir(parents=True)
    primary=folder/'scenario.json';primary.write_bytes(b'{"id":"safe","steps":null}')
    backup=folder/'scenario.json.bak'
    if backup_payload is not None:backup.write_text(backup_payload,encoding='utf-8')
    before={p.name:p.read_bytes() for p in folder.iterdir()}
    repo=ScenarioRepository(paths)
    with pytest.raises(ValueError):repo.get_scenario('safe')
    assert {p.name:p.read_bytes() for p in folder.iterdir() if p.is_file()}==before


def test_save_invalid_scenario_does_not_overwrite_valid_primary_or_backup(tmp_path):
    repo=ScenarioRepository(environment(tmp_path));scenario=repo.create_scenario('Original')
    folder=repo.scenario_dir(scenario['id']);primary=folder/'scenario.json';backup=folder/'scenario.json.bak'
    before=(primary.read_bytes(),backup.read_bytes())
    scenario['steps']=None
    with pytest.raises(ValueError,match='Aufgabenliste'):repo.save_scenario(scenario)
    assert (primary.read_bytes(),backup.read_bytes())==before
