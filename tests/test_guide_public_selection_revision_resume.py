"""One checked public proposal gets one admitted, independently checked revision."""
import json
import time
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_guide_public_selection_resume import (
    CoverageResumeRunner,
    prepared_request,
)
from test_guide_public_selection_resume import coverage_parent as coverage_parent
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.research.guide_selection_resume import (
    SelectionResumeRequestV5,
    SelectionResumeReview,
    _public_revision_boundary,
    _selection_resume_allocation,
    _selection_resume_allocation_root,
    _validate_request,
    execute_selection_resume,
    load_selection_resume,
    parse_selection_resume_request,
    selection_resume_request_scope,
)
from pipeline.research.runtime import canonical_bytes, digest


class RevisingCoverageRunner(CoverageResumeRunner):
    def response(self, prompt):
        result = super().response(prompt)
        if result['name'] == 'submit_public_selection_check':
            result['arguments'].update(disposition='revise', no_missing_important_meaning=False,
                findings=['Clarify the institutional purpose using the supplied original account.'])
            result['arguments']['decisions'][0]['necessary_meaning_preserved'] = False
        return result


def authorized(path, request):
    from test_guide_correction_contracts import save_binding

    review = SelectionResumeReview(request_scope_sha256=selection_resume_request_scope(request),
        reviewer_id='independent-revision-fixture', approved=True,
        reason='Exact native checked pair, original allocation and one remaining revision verified.')
    binding = save_binding(path.parent, 'review.json', review.model_dump(mode='json')).model_copy(update={'root_id':'authorization'})
    request = request.model_copy(update={'independent_review':binding})
    path.write_bytes(canonical_bytes(request.model_dump(mode='json')))
    return request


@pytest.fixture(scope='module')
def revision_parent(coverage_parent, tmp_path_factory):
    import pipeline.research.guide_public_selection as public_module
    from pipeline.ai import codex_research_client

    directory = tmp_path_factory.mktemp('checked-revision-parent')
    patch = pytest.MonkeyPatch()
    loaded, request, path, settings, _, _ = prepared_request(coverage_parent, directory, patch, coverage=True)
    # A real historical one-pair coordinator, with real native proposal/check
    # receipts. It is deliberately not a failed or fabricated native action.
    original = public_module.run_public_selection
    patch.setattr(public_module, 'run_public_selection', lambda *args, **kwargs:
        original(*args, **{**kwargs, 'max_pairs':1}))
    patch.setattr(codex_research_client.subprocess, 'run', RevisingCoverageRunner())
    request = request.model_copy(update={'execution':request.execution.model_copy(update={
        'absolute_deadline_unix':time.time()+1200})})
    request = authorized(path, request)
    try:
        result = execute_selection_resume(path, coverage_parent.directory, directory/'seed',
            settings=settings, campaign_root=coverage_parent.campaign_root)
        assert not result.report['complete'], result.report
        child = directory/request.execution.child_run_id
        assert (child/'editorial/zone-grove/guide-public-selection-check.json').is_file()
        assert not (child/'editorial/zone-grove/guide-public-selection-accepted.json').exists()
        return SimpleNamespace(directory=child, ledger=coverage_parent.ledger,
            campaign_root=coverage_parent.campaign_root, executable=coverage_parent.directory.parent/'codex.exe',
            original_parent=coverage_parent.directory)
    finally:
        patch.undo()


def revision_request(parent, tmp_path, monkeypatch):
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_corrections import execution_profile

    loaded = load_selection_resume(parent.directory, 'zone-grove', seed_root=tmp_path/'seed',
        next_owner='public_selection', review_revision=True)
    proposal, assessment, _ = _public_revision_boundary(loaded)
    origin = _selection_resume_allocation_root(loaded)
    runner = StoryPrefixQualityRunner()
    expected = sha256(parent.executable.read_bytes()).hexdigest()
    monkeypatch.setattr(ai_config, 'QUALIFIED_CLI_SHA256', expected)
    monkeypatch.setattr(codex_research_client, 'QUALIFIED_CLI_SHA256', expected)
    monkeypatch.setattr(codex_research_client.subprocess, 'run', runner)
    settings = AISettings(codex_executable=parent.executable)
    config = json.loads((parent.original_parent/'run-manifest.json').read_bytes())['frozen']['configuration']
    ledger = json.loads(parent.ledger.path.read_bytes())
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=parent.executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=config['max_input_tokens'], max_output_tokens=config['max_output_tokens'])
    child_id='research-codex-public-review-revision'
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path/child_id),
        campaign_id=ledger['campaign_id'], campaign_max_calls=ledger['max_calls'], campaign_max_tokens=ledger['max_tokens'],
        configuration=config, profile=execution_profile(client),
        absolute_deadline_unix=json.loads((parent.directory/'runtime-state.json').read_bytes())['deadline'])
    authority=tmp_path/'authorization'
    approval=save_binding(authority,'owner.json',{'schema_version':'owner_cycle_design_authorization.v1',
        'scope':'current editorial/completeness/recovery cycle only','publication_approval':False,
        'retained_restrictions':['preserve evidence and accounting'],'next_owner':'public_selection',
        'semantic_revision_pairs':1}).model_copy(update={'root_id':'authorization'})
    request=SelectionResumeRequestV5(parent_manifest=loaded.parent_manifest,page_id=loaded.page_id,
        owner_snapshot_sha256=loaded.owner_inputs.snapshot_sha256, source_bindings_sha256=digest(loaded.source_bindings.model_dump(mode='json')),
        owner_approval=approval,independent_review=approval,execution=execution,next_owner='public_selection',
        accepted_selection=loaded.owner_inputs.provenance.producers.selection,prior_public_proposal=proposal,
        prior_public_assessment=assessment,allocation_manifest=origin.parent_manifest)
    allocation=_selection_resume_allocation(request,loaded,parent.ledger.path)
    request=request.model_copy(update={'execution':execution.model_copy(update={'configuration':{
        **config,**allocation['remaining']}})})
    path=authority/'request.json'
    request=authorized(path,request)
    return loaded,request,path,settings,runner,allocation


def test_v5_native_revision_reuses_owner_original_pool_and_exact_deadline_then_cold_reopens(revision_parent,tmp_path,monkeypatch):
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.results import read_research_result

    loaded,request,path,settings,runner,allocation=revision_request(revision_parent,tmp_path,monkeypatch)
    old_manifest=(revision_parent.directory/'run-manifest.json').read_bytes()
    prior_ledger=json.loads(revision_parent.ledger.path.read_bytes())
    result=execute_selection_resume(path,revision_parent.directory,tmp_path/'seed',settings=settings,
        campaign_root=revision_parent.campaign_root)
    assert result.report['complete'],result.report
    assert runner.calls[:2]==['submit_public_selection','submit_public_selection_check']
    assert runner.calls.count('submit_public_selection')==runner.calls.count('submit_public_selection_check')==1
    assert not {'submit_entry_sources','submit_guide_selection','submit_guide_research','submit_story_decisions'} & set(runner.calls)
    output=tmp_path/request.execution.child_run_id
    assert read_research_result(output).complete
    assert not (output/'editorial/zone-grove/guide-public-selection.json').exists()
    assert (output/'editorial/zone-grove/guide-public-selection-revision-1.json').is_file()
    cold=load_parent_inputs(output,'zone-grove',seed_root=tmp_path/'cold')
    assert cold.entries==loaded.entries and cold.selection==loaded.selection
    assert cold.basis.boundary.constraints==loaded.basis.boundary.constraints
    assert cold.selection.landmarks[0].target_guide_id=='instance-school'
    receipt=json.loads((output/'editorial/zone-grove/guide-public-selection-producers.json').read_bytes())
    assert receipt['proposal']['path'].endswith('guide-public-selection-revision-1.json')
    assert receipt['assessment']['path'].endswith('guide-public-selection-revision-1-check.json')
    state=json.loads((output/'runtime-state.json').read_bytes())
    assert state['deadline']==request.execution.absolute_deadline_unix
    assert state['limits']==allocation['remaining_role_limits']
    assert old_manifest==(revision_parent.directory/'run-manifest.json').read_bytes()
    after=json.loads(revision_parent.ledger.path.read_bytes())
    assert all(after['operations'][key]==value for key,value in prior_ledger['operations'].items())
    origin=_selection_resume_allocation_root(loaded,request.allocation_manifest)
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation
    totals=entry_prefix_allocation(origin,revision_parent.ledger.path,child_run_id='future-child')
    assert set(totals['linked_roots'])=={revision_parent.original_parent.name,revision_parent.directory.name,request.execution.child_run_id}
    assert totals['used_calls']==sum(CodexCampaignLedger._totals(after,key)[0] for key in totals['linked_roots'])
    # Another child cannot buy a second semantic revision from the same pair.
    sibling=request.model_copy(update={'execution':request.execution.model_copy(update={
        'child_run_id':'another-public-revision','output_path':str(tmp_path/'another-public-revision')})})
    sibling=authorized(path.parent/'sibling.json',sibling)
    before_calls=len(runner.calls)
    with pytest.raises(ValueError,match='already claimed its one semantic revision'):
        _validate_request(sibling,loaded,{**loaded.artifact_roots,'authorization':path.parent},revision_parent.ledger.path,now=time.time())
    assert len(runner.calls)==before_calls


@pytest.mark.parametrize('fault',['proposal','assessment','allocation','deadline','pairs','v2_disguise'])
def test_v5_changed_review_allocation_or_deadline_refuses_before_dispatch(revision_parent,tmp_path,monkeypatch,fault):
    loaded,request,path,_,runner,_=revision_request(revision_parent,tmp_path,monkeypatch)
    value=request.model_dump(mode='json')
    if fault in {'proposal','assessment'}:
        value['prior_public_'+fault]['raw_sha256']='0'*64
    elif fault=='allocation':
        value['allocation_manifest']['raw_sha256']='0'*64
    elif fault=='deadline':
        value['execution']['absolute_deadline_unix']+=1
    elif fault=='pairs':
        value['semantic_revision_pairs']=2
    else:
        value['schema_version']='guide_selection_resume_request.v2'
    before=revision_parent.ledger.path.read_bytes()
    with pytest.raises(ValueError):
        changed=parse_selection_resume_request(value)
        changed=authorized(path,changed)
        _validate_request(changed,loaded,{**loaded.artifact_roots,'authorization':path.parent},revision_parent.ledger.path,now=time.time())
    assert runner.calls==[] and revision_parent.ledger.path.read_bytes()==before


@pytest.fixture(scope='module', params=['revise','blocked','incompatible'])
def ordinary_revision_parent(tmp_path_factory,request):
    import guide_catalog_fixture

    import pipeline.research.guide_public_selection as public_module
    from pipeline.research.codex_runtime import CodexCampaignLedger

    base=tmp_path_factory.mktemp('ordinary-checked-public-parent')
    patch=pytest.MonkeyPatch()
    campaigns=base/'campaigns'
    original_preview=guide_catalog_fixture.run_guide_preview
    original_public=public_module.run_public_selection
    patch.setattr(guide_catalog_fixture,'CodexCampaignLedger',lambda _path,campaign_id,**kwargs:
        CodexCampaignLedger(campaigns/(campaign_id+'.json'),campaign_id,**kwargs))
    verdict=request.param

    class CheckedRunner(RevisingCoverageRunner):
        def response(self,prompt):
            result=super().response(prompt)
            if result['name']=='submit_public_selection_check':
                if verdict=='blocked':
                    result['arguments']['disposition']='blocked'
                elif verdict=='incompatible':
                    result['arguments']['source_authorities_compatible']=False
            return result

    patch.setattr(guide_catalog_fixture,'PairRunner',CheckedRunner)
    patch.setattr(guide_catalog_fixture,'run_guide_preview',lambda *args,**kwargs:
        original_preview(*args,**{**kwargs,'quality_contract':'guide_quality.v1'}))
    patch.setattr(public_module,'run_public_selection',lambda *args,**kwargs:
        original_public(*args,**{**kwargs,'max_pairs':1}))
    try:
        parent=guide_catalog_fixture.complete_pair(base/'parent',patch)
        parent.ledger.close_run(parent.directory.name,'incomplete')
        assert not parent.report['complete'],parent.report
        return SimpleNamespace(directory=parent.directory,original_parent=parent.directory,
            campaign_root=campaigns,ledger=parent.ledger,executable=parent.directory.parent/'codex.exe',verdict=verdict)
    finally:
        patch.undo()


def test_v5_ordinary_parent_has_same_checked_boundary_and_original_deadline(ordinary_revision_parent,tmp_path,monkeypatch):
    parent=ordinary_revision_parent
    before=(parent.directory/'run-manifest.json').read_bytes()
    if parent.verdict!='revise':
        with pytest.raises(ValueError,match='compatible revise verdict'):
            load_selection_resume(parent.directory,'zone-grove',seed_root=tmp_path/'refused',
                next_owner='public_selection',review_revision=True)
        assert before==(parent.directory/'run-manifest.json').read_bytes()
        return
    loaded,request,path,_,runner,allocation=revision_request(parent,tmp_path,monkeypatch)
    assert request.parent_manifest==request.allocation_manifest
    assert 'guide_selection_resume_lineage' not in json.loads(before)['frozen']
    admitted=_validate_request(request,loaded,{**loaded.artifact_roots,'authorization':path.parent},parent.ledger.path,now=time.time())
    assert admitted==allocation and admitted['ancestor_run_id']==parent.directory.name
    assert request.execution.absolute_deadline_unix==json.loads((parent.directory/'runtime-state.json').read_bytes())['deadline']
    assert runner.calls==[] and before==(parent.directory/'run-manifest.json').read_bytes()
