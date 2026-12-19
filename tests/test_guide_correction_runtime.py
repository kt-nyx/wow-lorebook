"""Admission crashes preserve one child identity, accounting and absolute time."""
from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256

import pytest
from test_guide_correction_contracts import correction  # noqa: F401

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    validate_correction_request,
)
from pipeline.research.guide_correction_runtime import (
    claim_correction,
    finish_correction_bootstrap,
    verify_correction_output_paths,
)
from pipeline.research.runtime import (
    ResearchRuntimeError,
    RunState,
    atomic_json,
    canonical_bytes,
    run_lock,
)


def admission(data, request=None):
    original, snapshot, roots = data
    return validate_correction_request(request or original, roots=roots, snapshot=snapshot, now_unix=1000)


def test_identical_admission_recovers_same_child_and_deadline(tmp_path, correction):  # noqa: F811
    request, _, _ = correction
    admitted = admission(correction)
    campaign = tmp_path / 'campaigns/shared.json'
    first = claim_correction(request, admitted, campaign_path=campaign, execution_record={'native': 'same'}, now_unix=1000)
    original_bytes = first.path.read_bytes()
    second = claim_correction(request, admitted, campaign_path=campaign, execution_record={'native': 'same'}, now_unix=1100)
    assert first == second and first.path.read_bytes() == original_bytes
    assert second.bootstrap().absolute_deadline_unix == 1500
    assert second.payload['created_at_unix'] == 1000
    assert not admitted.canonical_output_path.exists()
    second.bootstrap().verify(admitted.canonical_output_path, request.execution.child_run_id, asdict(admitted.configuration))


@pytest.mark.parametrize('change', ['child', 'deadline', 'profile', 'output'])
def test_new_identity_or_profile_cannot_reset_claim(tmp_path, correction, change):  # noqa: F811
    request, _, _ = correction
    campaign = tmp_path / 'campaigns/shared.json'
    claim = claim_correction(request, admission(correction), campaign_path=campaign,
                             execution_record={'native': 'same'}, now_unix=1000)
    before = claim.path.read_bytes()
    updated = request.execution.model_dump(mode='json')
    if change == 'child':
        updated.update(child_run_id='research-codex-other', output_path=str(tmp_path/'research-codex-other'))
    elif change == 'deadline':
        updated['absolute_deadline_unix'] = 1600.0
    elif change == 'profile':
        updated['profile']['code_sha256'] = 'f'*64
    else:
        updated['output_path'] = str(tmp_path/'elsewhere'/request.execution.child_run_id)
    altered = request.model_copy(update={'execution':type(request.execution).model_validate_json(canonical_bytes(updated))})
    with pytest.raises(CorrectionContractProblem, match='already_claimed'):
        claim_correction(altered, admission(correction, altered), campaign_path=campaign,
                         execution_record={'native':'same'}, now_unix=1100)
    assert claim.path.read_bytes() == before


def test_qualified_execution_record_and_retained_request_are_frozen(tmp_path, correction):  # noqa: F811
    request, _, _ = correction
    admitted = admission(correction)
    args = dict(campaign_path=tmp_path/'campaign/shared.json', now_unix=1000)
    first = claim_correction(request, admitted, execution_record={'native':'same'}, **args)
    with pytest.raises(CorrectionContractProblem, match='already_claimed'):
        claim_correction(request, admitted, execution_record={'native':'changed'}, **args)
    request_path = first.path.parent/'request.json'
    request_path.write_bytes(b'{}')
    with pytest.raises(CorrectionContractProblem, match='retained_bytes_changed'):
        claim_correction(request, admitted, execution_record={'native':'same'}, **args)
    assert request_path.read_bytes() == b'{}'


def frozen():
    return {'run_id':'research-codex-child','guide_correction_lineage':{
        'schema_version':'guide_correction_lineage.v1','page_id':'zone-fixture','absolute_deadline_unix':1500.0}}


def bootstrap(directory, **kwargs):
    return finish_correction_bootstrap(directory, frozen=frozen(), source_manifest=b'[]\n',
        snapshot_name='capture-input.json',snapshot_bytes=b'{"verified":"seed"}\n',
        ledger_run_present=False,ledger_operation_present=False,**kwargs)


@pytest.mark.parametrize('crash_after', ['admission','source_manifest','snapshot','manifest'])
def test_prescribed_bootstrap_resumes_missing_files_only(tmp_path, crash_after):
    directory=tmp_path/'research-codex-child'
    with run_lock(directory/'stage-ownership'):
        if crash_after!='admission':
            (directory/'source_manifest.json').write_bytes(b'[]\n')
        if crash_after in {'snapshot','manifest'}:
            (directory/'inputs').mkdir()
            (directory/'inputs/capture-input.json').write_bytes(b'{"verified":"seed"}\n')
        if crash_after=='manifest':
            bootstrap(directory)
        before={p.relative_to(directory):p.read_bytes() for p in directory.rglob('*')
                if p.is_file() and not p.is_relative_to(directory/'stage-ownership')}
        bootstrap(directory)
        assert all((directory/p).read_bytes()==value for p,value in before.items())
        manifest=json.loads((directory/'run-manifest.json').read_bytes())
        assert manifest['frozen']==frozen()
        for name,expected in manifest['artifacts'].items():
            assert sha256((directory/name).read_bytes()).hexdigest()==expected
        assert not (directory/'runtime-state.json').exists()


@pytest.mark.parametrize('file', ['unrelated.txt','model-operations/call/request.json','source_manifest.json'])
def test_unknown_or_incompatible_partial_bootstrap_is_not_overwritten(tmp_path,file):
    directory=tmp_path/'child'
    p=directory/file
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_bytes(b'unexpected')
    with pytest.raises(CorrectionContractProblem):
        bootstrap(directory)
    assert p.read_bytes()==b'unexpected' and not (directory/'run-manifest.json').exists()


@pytest.mark.parametrize('ledger_run,operation', [(True,False),(False,True),(True,True)])
def test_missing_runtime_after_execution_cannot_reset_counters(tmp_path,ledger_run,operation):
    with pytest.raises(CorrectionContractProblem,match='runtime_missing_after_execution'):
        finish_correction_bootstrap(tmp_path,frozen=frozen(),source_manifest=b'[]\n',
            snapshot_name='capture-input.json',snapshot_bytes=b'{}',
            ledger_run_present=ledger_run,ledger_operation_present=operation)
    assert not (tmp_path/'runtime-state.json').exists()


def test_extra_manifest_history_without_runtime_is_not_new_bootstrap(tmp_path):
    bootstrap(tmp_path)
    path=tmp_path/'run-manifest.json'
    manifest=json.loads(path.read_bytes())
    manifest['artifacts']['editorial/settled.json']='f'*64
    atomic_json(path,manifest)
    with pytest.raises(CorrectionContractProblem,match='runtime_missing_after_execution'):
        bootstrap(tmp_path)


def test_absolute_deadline_survives_partial_initialization_and_resume(tmp_path,monkeypatch):
    monkeypatch.setattr('pipeline.research.runtime.time.time',lambda:1000)
    state=RunState(tmp_path,{'claim':'fixed'},{'research':3},deadline_seconds=600,absolute_deadline_unix=1500)
    state.consume('research','one')
    monkeypatch.setattr('pipeline.research.runtime.time.time',lambda:1200)
    resumed=RunState(tmp_path,{'claim':'fixed'},{'research':3},deadline_seconds=600,absolute_deadline_unix=1500)
    resumed.consume('research','one')
    assert resumed.data['deadline']==1500 and resumed.data['counters']=={'research':1}
    with pytest.raises(ResearchRuntimeError,match='settings/limits changed'):
        RunState(tmp_path,{'claim':'fixed'},{'research':3},deadline_seconds=600,absolute_deadline_unix=1550)
    monkeypatch.setattr('pipeline.research.runtime.time.time',lambda:1501)
    with pytest.raises(ResearchRuntimeError,match='deadline'):
        resumed.consume('research','two')


@pytest.mark.parametrize('deadline',[True,float('inf'),float('nan'),-1,1700])
def test_invalid_absolute_lifetime_cannot_create_runtime(tmp_path,monkeypatch,deadline):
    monkeypatch.setattr('pipeline.research.runtime.time.time',lambda:1000)
    with pytest.raises(ValueError):
        RunState(tmp_path,{}, {},deadline_seconds=600,absolute_deadline_unix=deadline)


def test_symlink_escape_rejected_before_stage_lock_or_bootstrap(tmp_path):
    output=tmp_path/'child'
    output.mkdir()
    external=tmp_path/'external'
    external.mkdir()
    try:
        (output/'inputs').symlink_to(external,target_is_directory=True)
    except OSError as exc:
        pytest.skip(f'No local symlink privilege: {exc}')
    with pytest.raises(CorrectionContractProblem,match='path_escape'):
        verify_correction_output_paths(output)
    assert not list(external.iterdir())
