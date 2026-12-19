"""The generic correction path preserves ordinary runtime and owner safeguards."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from test_guide_correction_authoring import authoring_fixture
from test_guide_correction_contracts import correction  # noqa: F401
from test_guide_entries import basis_for, entries_for
from test_guide_rank_settlement import request_for, settlement_fixture
from test_research_stage import _client, _sources

from pipeline.research import guide_corrections as correction_service
from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    validate_correction_request,
)
from pipeline.research.guide_correction_runtime import (
    GuideCorrectionBootstrap,
    finish_correction_bootstrap,
)
from pipeline.research.projection import PageMetadata
from pipeline.research.results import read_research_result
from pipeline.research.runtime import ResearchRuntimeError, digest, run_lock
from pipeline.research.stage import ResearchConfiguration, _preparation_inputs, _prepare, _Run


@pytest.mark.parametrize('implementation_retest', [False, True])
def test_real_bootstrap_scopes_roles_and_recovers_same_runtime(tmp_path, implementation_retest):
    source = _sources(tmp_path / 'source')
    client, ledger = _client(tmp_path, lambda request: pytest.fail('bootstrap cannot dispatch a model'))
    config = ResearchConfiguration(publication_format='guide-v2', review_turns=21)
    output = tmp_path / 'research-codex-child'
    deadline = time.time() + 1000
    bootstrap = GuideCorrectionBootstrap('research-codex-child', output, 'zone-grove', digest(asdict(config)),
        deadline, {'schema_version': 'guide_correction_lineage.v1', 'page_id': 'zone-grove',
                   'absolute_deadline_unix': deadline})
    if implementation_retest:
        from pipeline.common.page_catalog import build_page_catalog
        from pipeline.research.stage import _run_limits

        initial = _preparation_inputs(source, output, client, ledger, 'research-codex-child', config)
        role_caps = _run_limits(build_page_catalog(json.loads(initial.manifest_bytes)), config, ('zone-grove',))
        role_caps['zone-grove-research'] -= 5
        bootstrap = replace(bootstrap, remaining_role_limits=role_caps,
            implementation_retest={'schema_version': 'qualified_implementation_retest.v1', 'used_calls': 5,
                                   'remaining_role_limits': role_caps})
    with run_lock(output / 'stage-ownership'):
        prepared = _preparation_inputs(source, output, client, ledger, 'research-codex-child', config, bootstrap)
        finish_correction_bootstrap(output, frozen=prepared.frozen, source_manifest=prepared.manifest_bytes,
            snapshot_name=prepared.snapshots.name, snapshot_bytes=prepared.snapshots.read_bytes(),
            ledger_run_present=False, ledger_operation_present=False)
        run = _prepare(source, output, client, ledger, 'research-codex-child', config, True, correction=bootstrap)
        run.state.consume('zone-grove-research', 'already-counted')
        before = json.loads(run.state.path.read_bytes())
        run.sources.close()
        resumed = _prepare(source, output, client, ledger, 'research-codex-child', config, True, correction=bootstrap)
        assert resumed.state.data == before
        assert resumed.state.data['deadline'] == deadline
        assert resumed.state.data['limits']['zone-grove-research'] == config.research_turns - (5 if implementation_retest else 0)
        if implementation_retest:
            assert resumed.manifest['frozen']['guide_implementation_retest']['used_calls'] == 5
        assert not any('instance-school' in role for role in resumed.state.data['limits'])
        ledger_state = json.loads(ledger.path.read_bytes())
        assert not ledger_state['operations']
        protections = ledger_state['runs']['research-codex-child']['protected_calls']
        assert protections['zone-grove-review']['original'] == 7
        assert not any('instance-school' in role for role in protections)
        resumed.sources.close()


def test_rank_owner_uses_verified_review_and_never_invokes_writer(tmp_path):
    f = settlement_fixture(tmp_path)
    reconciliation = request_for(f)
    inputs = SimpleNamespace(selection_proposal=f.parent_proposal, original_selection_payload=f.original_proposal_payload,
        selection=f.parent_selection, prepared_draft=SimpleNamespace(page=f.page), source_review=f.source_review,
        review_packet=f.review_packet, rank_delivery=f.delivery, basis=f.basis, entries=f.entries)
    saved, calls = {}, []

    def phase(page, name, role, model, instruction, packet, **kwargs):
        calls.append((page, name, role, packet, kwargs))
        assert kwargs['source_tools'] is False
        kwargs['semantic_validator'](reconciliation, set(f.entries.offered_evidence_ids))
        return SimpleNamespace(payload=reconciliation)

    run = SimpleNamespace(library=f.library, phase=phase, config=ResearchConfiguration(),
        save=lambda path, value: saved.update({path: value}))
    req = SimpleNamespace(page_id=f.page.instance_id, affected_keys=('characters',), allowed_mutations=[])
    result = correction_service._rank_return(run, inputs, req)
    assert len(calls) == 1
    assert result.selection.inventory_complete
    assert result.proposal.questions == f.parent_proposal.questions
    assert result.selection.characters == f.parent_selection.characters
    assert saved['correction/rank-selection-receipt.json']['writing_calls'] == 0
    assert not result.receipt.publication_approved


@pytest.mark.parametrize('variant', ['legacy', 'comparison', 'terminal'])
def test_preflight_refuses_wrong_route_or_terminal_without_setup(tmp_path, correction, monkeypatch, variant):  # noqa: F811
    request, _, _ = correction
    configuration = dict(request.execution.configuration)
    configuration['publication_format'] = 'legacy-v1' if variant == 'legacy' else 'guide-v2'
    configuration['compare_direct'] = variant == 'comparison'
    if variant == 'comparison':
        configuration['author_variant'] = 'separate'
    request = request.model_copy(update={'execution': request.execution.model_copy(update={'configuration': configuration})})
    if variant == 'terminal':
        output = __import__('pathlib').Path(request.execution.output_path)
        output.mkdir(parents=True)
        (output / 'runtime-state.json').write_text('{"state":"incomplete"}')
    path = tmp_path / 'request.json'
    path.write_text(request.model_dump_json())
    monkeypatch.setattr(correction_service, 'load_parent_inputs', lambda *a, **k: pytest.fail('no importer setup'))
    with pytest.raises((CorrectionContractProblem, ResearchRuntimeError)):
        correction_service.execute_guide_correction(path, tmp_path/'parent', tmp_path/'seed',
            settings=SimpleNamespace(), campaign_root=tmp_path/'campaign')


def test_profile_binds_actual_request_timeout_counter_and_schema_files(tmp_path):
    client, _ = _client(tmp_path, lambda request: pytest.fail('profile is read-only'))
    client.timeout_seconds = 1800
    first = correction_service.execution_profile(client)
    client.timeout_seconds += 1
    second = correction_service.execution_profile(client)
    assert first.request_timeout_seconds + 1 == second.request_timeout_seconds
    assert first.code_sha256 == second.code_sha256
    assert first.schemas_sha256 != digest({})


@pytest.mark.parametrize('stop', ['capacity', 'review'])
def test_retained_manuscript_and_six_views_survive_stopped_review(tmp_path, monkeypatch, stop):
    f = authoring_fixture(tmp_path / 'proofs', incomplete=True)
    selection = f.parent_selection.model_copy(update={'inventory_complete': True, 'inventory_gaps': []})
    basis = basis_for(f.library, PageMetadata(selection.page_id, 'zone', selection.name, selection.wiki_url))
    brief = basis.brief.model_copy(deep=True)
    template = brief.accounts[0]
    brief.accounts = [template.model_copy(update={'key': key}) for key in f.accounts]
    basis = replace(basis, brief=brief)
    entries = entries_for(basis)
    inputs = SimpleNamespace(bound_prose=f.bound, original_draft_payload=f.prior.model_dump(mode='json'),
        prepared_plan=f.parent_plan, plan_proposal=f.proposal, selection=f.parent_selection,
        depiction_key='opening', retained_link_repair=None, artifact_roles=[])
    run = SimpleNamespace(library=f.library, directory=tmp_path/'child', manifest={'artifacts': {}},
        remaining_before_phase=lambda *args: 0 if stop == 'capacity' else 21,
        phase_attempts=lambda *args: 0, config=ResearchConfiguration(review_check_turns=3))
    run.save = lambda path, value: _Run.save(run, path, value)
    monkeypatch.setattr(correction_service, 'review_guide',
        lambda *args, **kwargs: (_ for _ in ()).throw(ResearchRuntimeError('interrupted independent review')))
    result, checks = correction_service._authored_return(run, inputs, basis=basis, entries=entries,
        selection=selection, proposal=SimpleNamespace(model_dump=lambda **kwargs: {}))
    assert not result['complete'] and result['review_pending']
    assert checks['source_review'] == checks['distinct_view_reader_reviews'] == 'stopped'
    assert len(result['views']) == 6
    assert (run.directory / result['page']).is_file()
    assert all((run.directory / view['formatted']).is_file() for view in result['views'].values())
    saved = json.loads((run.directory/'correction/authoring-receipt.json').read_bytes())
    assert saved['writing_calls'] == 0 and saved['whole_plain_page_preserved']


@pytest.mark.parametrize('kind', ['missing_entry', 'source_universe_growth'])
@pytest.mark.parametrize('retained', [False, True])
def test_actual_child_report_round_trips_through_cold_status_reader(correction, monkeypatch, kind, retained):  # noqa: F811
    request, snapshot, roots = correction
    config = {**request.execution.configuration, 'publication_format': 'guide-v2'}
    request = request.model_copy(update={'kind': kind,
        'execution': request.execution.model_copy(update={'configuration': config})})
    admitted = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000)
    lineage = dict(schema_version='guide_correction_lineage.v1', root_run_id=request.correction_root_run_id,
        root_manifest_raw_sha256=request.root_manifest.raw_sha256, parent_run_id=request.parent_run_id,
        parent_manifest_raw_sha256=request.parent_manifest.raw_sha256, page_id=request.page_id,
        request_sha256=admitted.request_sha256, import_specification_sha256=admitted.import_specification_sha256,
        claim_sha256=digest('same durable child claim'), absolute_deadline_unix=request.execution.absolute_deadline_unix)
    frozen = dict(run_id=request.execution.child_run_id, campaign_id=request.execution.campaign_id,
        configuration=config, guide_correction_lineage=lineage)
    states = []
    run = SimpleNamespace(directory=admitted.canonical_output_path, run_id=request.execution.child_run_id,
        manifest={'schema_version': 'research_run.v1', 'frozen': frozen, 'frozen_digest': digest(frozen), 'artifacts': {}},
        config=ResearchConfiguration.from_record(config),
        state=SimpleNamespace(transition=states.append), library=SimpleNamespace(view_digest=digest('reader'),
            manifest=lambda: {'verified': 'original child reader'}))
    run.save = lambda path, value: _Run.save(run, path, value)
    inputs = SimpleNamespace(parent_manifest=request.parent_manifest, artifact_roots=roots,
        artifact_roles=request.inputs, source_bindings=request.sources, import_sha256=digest('verified import'), entries=object())

    def stop(*args, **kwargs):
        assert kwargs['source_followup'] is (not retained)
        raise ResearchRuntimeError('Owning research stopped with its original uncertainty')

    monkeypatch.setattr(correction_service, 'run_entry_correction', stop)
    report = correction_service._execute_child(run, inputs, request, admitted,
        retained_source=object() if retained else None)
    result = read_research_result(run.directory)
    assert result.report == report and result.route == 'research-guide-correction'
    assert not result.complete and states == ['researching', 'incomplete']
    assert 'guide-report.json' in run.manifest['artifacts']
    assert result.pages[request.page_id]['manuscript_available'] is False
    path = run.directory/'guide-report.json'
    path.write_bytes(path.read_bytes()+b' ')
    with pytest.raises(ValueError, match='Saved artifact changed: guide-report.json'):
        read_research_result(run.directory)


@pytest.mark.parametrize("changed", [False, True])
def test_saved_prose_change_survives_later_owner_state_failure(tmp_path, correction, monkeypatch, changed):  # noqa: F811
    """Owner/native work is a seam; saved views and successor reporting are real."""
    from test_guide_correction_authoring import reuse

    from pipeline.research.guide_workflow import save_guide_views

    request, snapshot, roots = correction
    config = {**request.execution.configuration, "publication_format": "guide-v2"}
    request = request.model_copy(update={"execution": request.execution.model_copy(update={"configuration": config})})
    admitted = validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000)
    f = authoring_fixture(tmp_path / "proofs")
    prepared = reuse(f, f.parent_selection).prepared.model_copy(deep=True)
    prepared.page.zone_id = request.page_id
    if changed:
        prepared.page.story_invitations[0].call_to_action.text = "Visit the woodland river wardens."
        prepared.page.story_invitations[0].call_to_action.segments = []
    prepared.page_sha256 = digest(prepared.page.model_dump(mode="json"))
    selection = f.parent_selection.model_copy(update={"page_id": request.page_id})
    proposal = SimpleNamespace(questions=(), model_dump=lambda **kwargs: {})
    basis = basis_for(f.library, PageMetadata(request.page_id, "zone", selection.name, selection.wiki_url))
    entries = entries_for(basis)
    owner = SimpleNamespace(selection=selection, selection_proposal=proposal, authorized_original_ids=frozenset())
    frozen = {"run_id": request.execution.child_run_id, "guide_correction_lineage": {"page_id": request.page_id}}
    run = SimpleNamespace(directory=admitted.canonical_output_path, run_id=request.execution.child_run_id,
        manifest={"schema_version": "research_run.v1", "frozen": frozen, "frozen_digest": digest(frozen), "artifacts": {}},
        config=ResearchConfiguration.from_record(config), state=SimpleNamespace(transition=lambda value: None), library=f.library)
    run.save = lambda path, value: _Run.save(run, path, value)
    inputs = SimpleNamespace(parent_manifest=request.parent_manifest, artifact_roots=roots, artifact_roles=request.inputs,
        source_bindings=request.sources, import_sha256=digest("verified import"), entries=entries,
        depiction_key=request.depiction_key, basis=basis, child_guides=(), bound_prose=f.bound,
        selection_proposal=proposal, owner_inputs=owner)
    monkeypatch.setattr(correction_service, "run_entry_correction", lambda *a, **k: SimpleNamespace(
        entries=entries, owner_inputs=owner, checks={"owner_validation": "passed", "source_qualification": "passed"}))
    monkeypatch.setattr(correction_service, "entry_owner_records", lambda *a, **k: {})
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.verified_current_owner_inputs", lambda *a, **k: owner)
    monkeypatch.setattr(correction_service, "selection_phase", lambda *a, **k: SimpleNamespace(
        proposal=proposal, selection=selection, owner_inputs=owner))
    monkeypatch.setattr(correction_service, "authoring_basis_with_entry_dispositions", lambda *a, **k: basis)

    def persist(*args, **kwargs):
        if kwargs.get("current_state_path"):
            raise OSError("late owner-state failure")
        return "owner-state.json"

    monkeypatch.setattr("pipeline.research.guide_owner_inputs.persist_current_owner_inputs", persist)

    def authored(*args, **kwargs):
        run.guide_output_stage = "owner_persistence"
        row = save_guide_views(run, prepared, revision=0)
        return {**row, "owner_input_state": "owner-state.json", "status": "incomplete", "complete": False}, {}

    monkeypatch.setattr(correction_service, "_authored_return", authored)
    report = correction_service._execute_child(run, inputs, request, admitted)
    successor = json.loads((run.directory / "correction/successor.json").read_bytes())
    assert successor["prose_changed"] is changed
    assert not report["complete"] and not report["human_approval"]
    row = report["pages"][request.page_id]
    assert row["failing_stage"] == "owner_persistence"
    assert row["saved_candidate"] and row["review_pending"]


@pytest.mark.parametrize("mode", ["title", "gap_only", "metadata_only", "removal_only", "noop", "rank", "legacy_added"])
def test_actual_authored_return_routes_only_explicit_v3_work(tmp_path, correction, monkeypatch, mode):  # noqa: F811
    """Exercise the real coordinator; stop at the already-tested authoring API.

    This fixture prequalifies owner/source inputs. Native producer authentication
    and complete host assembly run separately in targeted orchestration tests.
    """
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV3,
        GuideDecisionContext,
    )
    from pipeline.research.guide_correction_output import TargetedAuthoringPolicyV2

    f = authoring_fixture(tmp_path / "proofs")
    basis = basis_for(f.library, PageMetadata(f.parent_selection.page_id, "zone",
        f.parent_selection.name, f.parent_selection.wiki_url))
    entries = entries_for(basis)
    selection = f.parent_selection.model_copy(deep=True)
    old_card = f.parent_selection.story_invitations[0]
    if mode == "metadata_only":
        selection.story_invitations[0].map_target.x = (old_card.map_target.x + 0.1) % 1
    elif mode == "removal_only":
        selection.story_invitations = selection.story_invitations[1:]
    elif mode == "legacy_added":
        added = old_card.model_copy(update={"id": "new-invitation", "entry_variant_id": "new-variant"}, deep=True)
        selection.story_invitations.append(added)
    proposal = SimpleNamespace(model_dump=lambda **kwargs: {}, questions=())
    owner = SimpleNamespace(selection=selection, selection_proposal=proposal)
    protected = SimpleNamespace(validate=lambda **kwargs: None, bound_prose=f.bound, raw_draft=f.prior,
        original_draft_payload=f.prior.model_dump(mode="json"), prepared_plan=f.parent_plan,
        plan_proposal=f.proposal, selection=f.parent_selection, artifact_roots={}, artifact_roles=[],
        retained_link_repair=None, recipe=SimpleNamespace(schema_version="guide_protected_authoring.v1"))
    inputs = SimpleNamespace(protected_authoring=protected, depiction_key="opening")
    run = SimpleNamespace(library=f.library, directory=tmp_path / "child", manifest={"artifacts": {}},
        config=ResearchConfiguration())
    request = correction[0]
    if mode != "legacy_added":
        request_owner = "selection" if mode == "rank" else "entries"
        context = GuideDecisionContext(owner=request_owner, page_id=request.page_id,
            depiction_key=request.depiction_key, parent_manifest=request.parent_manifest,
            sources=request.sources, assessment_sets=(), owner_question_versions=(), owner_records_sha256=digest("owner"))
        policy = TargetedAuthoringPolicyV2(prior_draft_sha256=digest(f.prior.model_dump(mode="json")),
            parent_selection_sha256=digest(f.parent_selection.model_dump(mode="json")), owner=request_owner,
            authoring_approval_raw_sha256=request.justification_artifact.raw_sha256,
            card_permissions=[{"owner_key": "story-1", "collection": "story_invitations",
                "actions": ["removed" if mode == "removal_only" else "updated"],
                "existing_card_ids": [old_card.id], "allowed_authored_suffixes": ["title"] if mode in {"title", "rank"} else []}],
            gap_permissions=([{"prior_gap_key": "owned-note", "question_key": "owned-note",
                "prior_gap_sha256": digest("exact old warning"), "collection": "story_invitations"}]
                if mode == "gap_only" else []))
        request = GuideCorrectionRequestV3.model_validate({**request.model_dump(mode="python"),
            "schema_version": "guide_correction_request.v3", "owner": request_owner,
            "kind": "rank_coverage_reconciliation" if mode == "rank" else request.kind,
            "question_revisions": {}, "decision_context": context,
            "authoring_policy": policy, "authoring_approval": request.justification_artifact})
    monkeypatch.setattr("pipeline.research.guide_workflow.validate_authoring_owner_inputs",
        lambda *args, **kwargs: set(f.library._records))
    monkeypatch.setattr("pipeline.research.guide_owner_inputs.handoff_sources", lambda *args, **kwargs: f.packet)
    monkeypatch.setattr(correction_service, "retained_effective_link_derivation", lambda *args: None)
    monkeypatch.setattr(correction_service, "refinalize_correction_plan", lambda *args, **kwargs: f.parent_plan)
    calls = []

    class RouteReached(RuntimeError):
        pass

    def stop(route):
        def reached(*args, **kwargs):
            calls.append((route, kwargs))
            raise RouteReached(route)
        return reached

    monkeypatch.setattr(correction_service, "write_targeted_author_draft", stop("targeted"))
    monkeypatch.setattr(correction_service, "write_corrected_author_draft", stop("legacy"))
    monkeypatch.setattr(correction_service, "rebind_unchanged_author_draft", stop("binding"))
    expected = "legacy" if mode == "legacy_added" else "binding" if mode in {"noop", "rank"} else "targeted"
    with pytest.raises(RouteReached, match=expected):
        correction_service._authored_return(run, inputs, basis=basis, entries=entries,
            selection=selection, proposal=proposal, owner_inputs=owner, request=request)
    assert len(calls) == 1 and calls[0][0] == expected
    if expected == "targeted":
        edits = calls[0][1]["edits"]
        if mode == "gap_only":
            assert edits == []
            assert calls[0][1]["request"].authoring_policy.gap_permissions
        else:
            assert [(e.card_id, e.action, e.allowed_authored_suffixes) for e in edits] == [
                (old_card.id, "removed" if mode == "removal_only" else "updated", ["title"] if mode == "title" else [])]
    elif expected == "binding":
        assert calls[0][1]["original_draft_payload"] == f.prior.model_dump(mode="json")


def test_correction_chapter_keys_use_checked_public_meanings_before_raw_maxima(tmp_path):
    from test_guide_public_selection import frozen, inputs

    f = inputs(tmp_path)
    _, effective, _ = frozen(f)
    original = f.basis.boundary.model_dump(mode="json")
    raw_required, raw_allowed = correction_service._accounts(f.basis)
    required, allowed = correction_service._accounts(f.basis, effective_public_obligations=effective)
    assert "bell-repair" in raw_required and "bell-repair" in raw_allowed
    assert "bell-repair" not in required and "bell-repair" not in allowed
    assert required == set(effective.history_account_keys)
    assert allowed == set(effective.allowed_account_keys)
    assert "guild-origin" in required and "guild-basis" in required
    assert f.basis.boundary.model_dump(mode="json") == original


@pytest.mark.parametrize("status,blocked", [("completed", None), ("reserved", None), ("dispatched", None),
    ("outcome_unknown", None), ("completed", "Unsettled campaign operation")])
def test_host_failure_closes_only_known_settled_run(status, blocked):
    operations = [{"run":"child", "status":status, "reserved_tokens":321536, "input_tokens":42}]
    summary = {"blocked":blocked, "operations":operations}
    closed, states = [], []
    ledger = SimpleNamespace(summary=lambda: summary, close_run=lambda *args: closed.append(args))
    run = SimpleNamespace(run_id="child", state=SimpleNamespace(transition=states.append))
    correction_service._close_known_failed_run(run, ledger)
    eligible = status == "completed" and blocked is None
    assert closed == ([("child", "incomplete")] if eligible else [])
    assert states == (["incomplete"] if eligible else [])
    assert summary == {"blocked":blocked, "operations":[{"run":"child", "status":status,
        "reserved_tokens":321536, "input_tokens":42}]}
