"""Rank return keeps raw warnings while qualifying new private dependency judgments."""
import json
from copy import deepcopy
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import complete_pair
from test_guide_accepted_prefix_v3 import PrefixQualityRunner
from test_guide_correction_contracts import correction as correction
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_selection_corrections import (
    RankWarningDependencyAssessment,
    RankWarningDependencyProposal,
    _validate_warning_assessment,
    _validate_warning_proposal,
)
from pipeline.research.runtime import digest


def dependency_context():
    packet = {"targets": [{"id": "warning-one", "target": {"gap_sha256": "a" * 64}}],
        "requirements": [{"id": "rank-one"}, {"id": "rank-two"}]}
    return SimpleNamespace(packet_context=packet)


def dependency_proposal(context, disposition="rank_coverage_only"):
    return RankWarningDependencyProposal(context_sha256=digest(context.packet_context), rows=[dict(
        warning_id="warning-one", warning_sha256="a" * 64, disposition=disposition,
        requirement_ids=["rank-one", "rank-two"] if disposition == "rank_coverage_only" else [],
        evidence_ids=["original"], reason="Explicit exact private dependency judgment.")])


@pytest.mark.parametrize("disposition", ["rank_coverage_only", "mixed", "unbound"])
def test_dependency_judgments_accept_blocking_outcomes_without_rewriting_warning(disposition):
    context = dependency_context()
    proposal = dependency_proposal(context, disposition)
    before = deepcopy(context.packet_context)
    _validate_warning_proposal(proposal, context, {"original"})
    for verdict in ("uphold", "not_upheld"):
        assessment = RankWarningDependencyAssessment(context_sha256=digest(context.packet_context),
            proposal_sha256=digest(proposal.model_dump(mode="json")), rows=[dict(warning_id="warning-one",
                verdict=verdict, evidence_ids=["original"], reason="Independent exact dependency judgment.")])
        _validate_warning_assessment(assessment, proposal, context, {"original"})
    assert context.packet_context == before


@pytest.mark.parametrize("problem", ["subset", "foreign", "stale-warning", "missing-target", "unread"])
def test_dependency_binding_refuses_convenient_subset_or_wrong_original(problem):
    context = dependency_context()
    proposal = dependency_proposal(context)
    if problem == "subset":
        proposal.rows[0].requirement_ids.pop()
    elif problem == "foreign":
        proposal.rows[0].requirement_ids.append("another-rank")
    elif problem == "stale-warning":
        proposal.rows[0].warning_sha256 = "b" * 64
    elif problem == "missing-target":
        proposal.rows = []
    else:
        proposal.rows[0].evidence_ids = ["unread"]
    with pytest.raises(ValueError):
        _validate_warning_proposal(proposal, context, {"original"})


class RankReturnRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        page = packet.get("subject", {}).get("id") or packet.get("guide_selection", {}).get("page_id")
        if terminal in {"submit_rank_warning_dependency_proposal", "submit_rank_warning_dependency_assessment"}:
            self.calls.append(terminal)
            context = packet["rank_warning_dependency_context"]
            if terminal == "submit_rank_warning_dependency_proposal":
                disposition = getattr(self, "warning_disposition", "rank_coverage_only")
                value = RankWarningDependencyProposal(context_sha256=packet["context_sha256"], rows=[dict(
                    warning_id=row["id"], warning_sha256=row["target"]["gap_sha256"], disposition=disposition,
                    requirement_ids=[item["id"] for item in context["requirements"]] if disposition == "rank_coverage_only" else [],
                    evidence_ids=list(packet_original_records(packet)), reason="The exact old warning concerns only the supplied rank-coverage requirement." if disposition == "rank_coverage_only" else "The complete supplied concern cannot be bound exclusively to rank coverage.") for row in context["targets"]])
            else:
                value = RankWarningDependencyAssessment(context_sha256=packet["context_sha256"], proposal_sha256=packet["proposal_sha256"],
                    rows=[dict(warning_id=row["warning_id"], verdict=getattr(self, "warning_verdict", "uphold"),
                        evidence_ids=list(packet_original_records(packet)), reason="Independent original-backed judgment of the exact private dependency.")
                        for row in packet["proposal"]["rows"]])
            return {"name": terminal, "arguments": value.model_dump(mode="json")}
        if terminal == "submit_caption_observations" and page == "instance-school":
            return PrefixQualityRunner.response(self, prompt)
        result = super().response(prompt)
        value = result["arguments"]
        if page == "instance-school" and terminal == "submit_roster_floor":
            row = value["proposal"]["rows"][0]
            row["classification"] = "unresolved"
            row["rank_only_coverage"] = dict(question_keys=["private-rook-rank"], evidence_ids=row["evidence_ids"],
                reason="The current guardian is conservatively required while its private encounter rank remains unknown.")
            value["proposal"]["new_questions"] = [dict(key="private-rook-rank", question="What is the guardian's encounter rank?",
                affected_keys=["instance-school"], material=True, evidence_ids=row["evidence_ids"], status="source_unavailable",
                next_discriminating_source_or_null="A current encounter ranking original.", resolution_or_null=None)]
        if page == "instance-school" and terminal == "submit_guide_selection":
            value["questions"] = packet["prior_source_questions"]
            value["coverage"][0].update(complete=False, provisional_obligations=packet["pending_rank_bookkeeping"]["obligations"])
        if terminal == "submit_guide_plan" and packet.get("guide_selection", {}).get("page_id") == "instance-school":
            value["question_dependencies"] = [dict(key="rank-dependency-" + str(i), question_ref=row["question_ref"],
                dependent_keys=row["dependent_keys"]) for i,row in enumerate(packet["owner_question_dependencies"])]
        if terminal == "submit_guide_body" and page == "instance-school":
            question = next(row["current_question"] for row in packet["owner_question_dependencies"]
                if row["current_question"]["key"] == "private-rook-rank") if "owner_question_dependencies" in packet else None
            value["writer_gaps"] = [dict(key="private-rook-rank-warning", field_path="/characters",
                explanation="The encounter rank remains unknown; the current guardian is included.", material=True,
                evidence_ids=question["evidence_ids"] if question else list(packet_original_records(packet))[:1])]
        if terminal == "submit_guide_source_review" and "rank_coverage_inputs" in packet:
            from test_guide_rank_coverage_review import decision
            value["rank_coverage_decisions"] = [decision(row) for row in packet["rank_coverage_inputs"]]
        if terminal == "submit_roster_floor":
            from pipeline.research.guide_roster_proposals import InitialRosterFloorSubmission
            value = InitialRosterFloorSubmission.model_validate(value).model_dump(mode="json")
            result["arguments"] = value
        return result


@pytest.fixture(scope="module")
def rank_native_parent(tmp_path_factory):
    path = tmp_path_factory.mktemp("rank-return-parent")
    monkeypatch = pytest.MonkeyPatch()
    from pipeline.ai import codex_research_client
    from pipeline.ai.research_tokens import CodexTokenEstimate
    original_client = guide_catalog_fixture._client
    def production_counter_parent(*args, **kwargs):
        old, ledger, fake = original_client(*args, **kwargs)
        return codex_research_client.CodexResearchClient(ledger, executable=old.executable, model=old.model,
            reasoning_effort=old.reasoning_effort, timeout_seconds=old.timeout_seconds, runner=fake,
            input_counter=CodexTokenEstimate(old.model)), ledger, fake
    monkeypatch.setattr(guide_catalog_fixture, "_client", production_counter_parent)
    runner = RankReturnRunner()
    original_normalize = guide_catalog_fixture.normalize_wikitext
    def normalize(raw, **kwargs):
        revised = raw.replace("listed as its boss", "defending its gate in a current encounter whose exact rank is unstated")
        if revised != raw:
            from pipeline.research.captures import CaptureStore
            kwargs["raw_object_hash"] = CaptureStore(path / "parent" / "original-objects").put_raw(revised.encode())
        return original_normalize(revised, **kwargs)
    monkeypatch.setattr(guide_catalog_fixture, "normalize_wikitext", normalize)
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", lambda: runner)
    from dataclasses import replace

    original = guide_catalog_fixture.run_guide_preview
    monkeypatch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "config": replace(kwargs["config"], review_turns=24),
            "quality_contract": "guide_quality.v1"}))
    parent = complete_pair(path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    yield parent
    monkeypatch.undo()


def test_rank_native_parent_keeps_unknown_warning_and_actual_source_approval(rank_native_parent, tmp_path):
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    parent = rank_native_parent
    loaded = load_parent_inputs(parent.directory, "instance-school", seed_root=tmp_path / "seed")
    assert loaded.prepared_draft is not None, parent.report
    assert loaded.entries.cast.pending_rank_coverage
    assert loaded.source_review.rank_coverage_decisions[0].disposition == "approve"
    assert loaded.protected_authoring.raw_draft.writer_gaps[0].material
    assert loaded.prepared_plan.remaining_question_dependencies
    assert not loaded.selection.inventory_complete


def test_rank_approval_alone_never_discharges_an_unbound_raw_warning(tmp_path):
    from test_guide_authoring import draft_for
    from test_guide_rank_discharge_hooks import drafting_owner
    from test_guide_rank_settlement import request_for

    from pipeline.research.guide_authoring import (
        PlanProposalV2,
        WriterGap,
        bind_author_prose,
        finalize_guide_plan,
        owner_question_maps,
    )
    from pipeline.research.guide_correction_contracts import GuideArtifactBinding
    from pipeline.research.guide_public_selection import (
        EffectivePublicObligations,
        PublicOwnerDependency,
    )
    from pipeline.research.guide_question_dependencies import (
        OwnerQuestionRef,
        PlanQuestionDependency,
    )
    from pipeline.research.guide_selection_corrections import (
        RankReturnInputs,
        _rank_requirement_result,
        _rank_selection_derivation,
    )

    f, owner = drafting_owner(tmp_path)
    f.original_proposal_payload = f.parent_proposal.model_dump(mode="json")
    origin, current = owner_question_maps(f.basis, owner)
    identity, question = next(iter(current.items()))
    dep = PlanQuestionDependency(key="private-rank", question_ref=OwnerQuestionRef(owner=identity[0],
        key=identity[1], question_sha256=digest(question.model_dump(mode="json"))), dependent_keys=(f.page.characters[0].id,))
    proof = next(iter(owner.authorized_original_ids))
    proposal = PlanProposalV2(main_story="The guardians keep the observed citadel.", chapters=[dict(id=row.id,
        purpose="Explain current local guardians.", developments=["The guardians defend the citadel."], introductions=[],
        transition_to_next=None, account_keys=[], evidence_ids=[proof]) for row in f.page.history_sections],
        question_dependencies=[dep], source_gap_requests=[])
    draft = draft_for(f.page, proof)
    warning = WriterGap(key="private-warning", field_path="/characters", material=True,
        explanation="The exact encounter rank and its initial relationship remain unknown.", evidence_ids=[proof])
    draft.writer_gaps = [warning]
    result = _rank_selection_derivation(request_for(f), **vars(f))
    # Unit authoring seam only. The connected native fixture below owns producer authentication.
    inputs = SimpleNamespace(selection_proposal=f.parent_proposal, original_selection_payload=f.original_proposal_payload,
        selection=f.parent_selection, prepared_draft=SimpleNamespace(page=f.page), source_review=f.source_review,
        review_packet=f.review_packet, rank_delivery=f.delivery, library=f.library, entries=f.entries, basis=f.basis,
        protected_authoring=SimpleNamespace(validate=lambda **kw: None))
    context = RankReturnInputs(inputs, SimpleNamespace(pending_revisions={row.row_key: "a" * 64
        for row in f.entries.cast.pending_rank_coverage}, model_dump=lambda **kw: {}), GuideArtifactBinding(root_id="unit", path="correction/request.json",
        raw_sha256="a" * 64, canonical_payload_sha256="b" * 64), request_for(f), result,
        dict(raw_draft_sha256=digest(draft.model_dump(mode="json")), plan_proposal_sha256=digest(proposal.model_dump(mode="json")), targets=[]),
        {}, (dep,), {})
    effect = _rank_requirement_result(context, None).requirement_effects
    effective = EffectivePublicObligations(page_id=f.basis.metadata.id, selection_sha256="f" * 64, meanings=(),
        functional_obligations=(), source_constraints=(), remaining_dependencies=(PublicOwnerDependency(owner=identity[0],
        question=question),), remaining_omissions=(), public_brief=f.basis.brief, public_boundary=f.basis.boundary,
        superseded_obligation_ids=())
    args = dict(selection=result.selection, depiction_key="opening", library=f.library, offered_evidence_ids=owner.authorized_original_ids,
        required_account_keys=[], allowed_account_keys=[], effective_public_obligations=effective, origin_questions=origin, current_questions=current)
    old = finalize_guide_plan(proposal, **args)
    plan = finalize_guide_plan(proposal, **args, rank_requirement_effects=effect)
    assert old.remaining_question_dependencies == [dep] and not plan.remaining_question_dependencies
    assert not plan.gaps and plan.question_dependencies == [dep]
    bound = bind_author_prose(draft, prepared_plan=plan, selection=result.selection, library=f.library,
        offered_evidence_ids=owner.authorized_original_ids, lore_targets=[], rank_requirement_effects=effect)
    assert warning.explanation in bound.gaps
    assert bound.draft.writer_gaps == [warning] and question.status == "source_unavailable"
    with pytest.raises(ValueError, match="qualified"):
        finalize_guide_plan(proposal, **args, rank_requirement_effects={"passed": True})
    changed = proposal.model_copy(deep=True)
    changed.main_story += " A different story."
    with pytest.raises(ValueError, match="retained plan"):
        finalize_guide_plan(changed, **args, rank_requirement_effects=effect)


def test_serialized_warning_receipt_cannot_mint_a_requirement_effect():
    from pipeline.research.guide_selection_corrections import _rank_requirement_result
    context = SimpleNamespace(warning_indices={"warning-one": 0})
    with pytest.raises(ValueError, match="actual authenticated native"):
        _rank_requirement_result(context, {"satisfied_warning_ids": ["warning-one"]})


def rank_scope(loaded):
    from pipeline.research.guide_correction_contracts import (
        RankCoverageReturnScope,
        RankWarningDependencyScope,
        RankWarningDependencyTarget,
    )
    from pipeline.research.guide_correction_inputs import _Root
    component = loaded.authoring_artifacts.producer
    root = _Root(component.prepared_body.root_id, loaded.artifact_roots[component.prepared_body.root_id])
    body = root.read(component.prepared_body.path, manifested=True)[0]
    gap = body["result"]["writer_gaps"][0]
    roles = {row.role: row for row in loaded.artifact_roles}
    selection = next(ref for row in loaded.artifact_roles for ref in row.artifacts if ref.path.endswith("/guide-selection.json"))
    source = root.read(loaded.raw_review["phase_paths"][0], manifested=True)[1]
    return RankCoverageReturnScope(kind="rank_coverage_return", entries=loaded.owner_inputs.provenance.producers.entries,
        selection_proposal=loaded.owner_inputs.provenance.producers.selection_proposal, selection=selection,
        rank_decisions=(source,), pending_revisions={row.row_key: digest(row.model_dump(mode="json"))
            for row in loaded.entries.cast.pending_rank_coverage}, warning_revisions={gap["key"]: digest(gap)},
        prepared_draft=roles["prepared_draft"].artifacts[0], prepared_plan=loaded.protected_authoring.recipe.prepared_plan,
        body=component.prepared_body, warning_dependencies=RankWarningDependencyScope(targets=(RankWarningDependencyTarget(
            body_producer=component.body_phase, body_payload_sha256=digest(body["result"]), gap_index=0,
            gap_sha256=digest(gap), key=gap["key"], field_path=gap["field_path"]),)))


def test_actual_native_rank_scope_retains_every_original_concern(rank_native_parent, tmp_path):
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_selection_corrections import validate_rank_coverage_return_scope
    loaded = load_parent_inputs(rank_native_parent.directory, "instance-school", seed_root=tmp_path / "scope-seed")
    scope = rank_scope(loaded)
    before = deepcopy(loaded.protected_authoring.raw_draft.model_dump(mode="json"))
    context = validate_rank_coverage_return_scope(loaded, scope, authority_binding=scope.entries)
    assert context.result.selection.inventory_complete
    assert context.packet_context["all_old_warnings"] == before["writer_gaps"]
    assert context.packet_context["current_questions"] and context.packet_context["current_roles"]
    assert context.records
    assert len(context.packet_context["requirements"]) == len(loaded.entries.cast.pending_rank_coverage)
    assert loaded.protected_authoring.raw_draft.model_dump(mode="json") == before
    bad = scope.model_copy(update={"pending_revisions": {next(iter(scope.pending_revisions)): "f" * 64}})
    with pytest.raises(ValueError, match="pending rows"):
        validate_rank_coverage_return_scope(loaded, bad, authority_binding=scope.entries)


@pytest.mark.parametrize("warning_disposition", ["rank_coverage_only", "mixed", "host_stop_unbound", "host_stop_binding", "host_stop_receipt", "host_finish", "host_finish_unbound"])
def test_rank_component_actual_pair_binding_only_and_full_cold(rank_native_parent, tmp_path, monkeypatch, correction, warning_disposition):
    import time
    from hashlib import sha256

    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_correction_contracts import (
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        component_work_identity,
    )
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
    from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
    from pipeline.research.runtime import canonical_bytes

    parent = rank_native_parent
    loaded = load_parent_inputs(parent.directory, "instance-school", seed_root=tmp_path / "prior-seed")
    scope = rank_scope(loaded)
    original_page = loaded.prepared_draft.page.model_dump(mode="json")
    original_raw = loaded.protected_authoring.raw_draft.model_dump(mode="json")
    runner = RankReturnRunner()
    runner.warning_disposition = ("unbound" if warning_disposition in {"host_stop_unbound", "host_finish_unbound"} else
        "rank_coverage_only" if warning_disposition.startswith(("host_stop_", "host_finish")) else warning_disposition)
    executable = parent.directory.parent / "codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model))
    old_bytes = parent.ledger.path.read_bytes()
    ledger = json.loads(old_bytes)
    campaigns = tmp_path / "campaigns"
    campaigns.mkdir()
    campaign = campaigns / (ledger["campaign_id"] + ".json")
    campaign.write_bytes(old_bytes)
    snapshot = loaded.correction_snapshot("selection", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"])
    authdir = tmp_path / "current-work"
    def record(name, value):
        return save_binding(authdir, name, value).model_copy(update={"root_id":"current-work"})
    raw = correction[0].model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v8", kind="rank_coverage_return", owner="selection", correction_ordinal=2,
        parent_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id, root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id, depiction_key=loaded.depiction_key, parent_page_sha256=loaded.prepared_draft.page_sha256,
        work_scope=scope.model_dump(mode="json"), affected_keys=["characters"],
        allowed_mutations=[dict(target_key="characters",field_name="coverage")],
        preserved_records=[dict(target_key=k,field_name=f,canonical_sha256=v) for (k,f),v in snapshot.record_hashes.items()
            if (k,f)!=("characters","coverage")],
        inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles], sources=loaded.source_bindings.model_dump(mode="json"),
        question_revisions=dict(snapshot.question_revisions), work_authorization=scope.entries.model_dump(mode="json"),
        work_review=scope.entries.model_dump(mode="json"))
    raw["required_checks"] = sorted((set(raw["required_checks"]) - {"map_qualification"}) | {"cast_validation"})
    ids = sorted(snapshot.qualified_evidence_ids)
    originals = next(r.artifacts for r in loaded.artifact_roles if r.role=="original_evidence")
    raw["justification"].update(required_owner="selection",target_keys=["characters"],original_evidence_ids=ids,
        original_artifacts=[r.model_dump(mode="json") for r in originals])
    raw["adjudication"].update(required_owner="selection",target_keys=["characters"],original_evidence_ids=ids,
        justification_sha256=digest(raw["justification"]),parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id,page_sha256=loaded.prepared_draft.page_sha256,source_bindings_sha256=digest(raw["sources"]))
    raw["justification_artifact"]=record("justification.json",raw["justification"]).model_dump(mode="json")
    raw["adjudication_artifact"]=record("adjudication.json",raw["adjudication"]).model_dump(mode="json")
    child = "research-codex-rank-component-" + warning_disposition.replace("_", "-")
    parent_state=json.loads((parent.directory/"runtime-state.json").read_bytes())
    config=json.loads((parent.directory/"run-manifest.json").read_bytes())["frozen"]["configuration"]
    raw["execution"].update(child_run_id=child,output_path=str(tmp_path/child),campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"],campaign_max_tokens=ledger["max_tokens"],configuration=config,
        profile=execution_profile(client).model_dump(mode="json"),absolute_deadline_unix=min(time.time()+600,parent_state["deadline"]))
    provisional=GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    allocation=shared_original_correction_allocation(loaded.owner_inputs,provisional,campaign)
    raw["execution"]["configuration"].update(allocation["remaining"])
    provisional=GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    permission=ComponentWorkAuthorization(approval_id="current-rank-work",authorizer_id="owner",implementer_id="implementer",
        page_id=loaded.page_id,parent_manifest=loaded.parent_manifest,work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(scope.model_dump(mode="json")),execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        allocation_manifest=loaded.parent_manifest,predecessor_execution_authority=loaded.parent_manifest,
        inherited_public_pairs_remaining=1,max_public_pairs=0,deadline=dict(kind="inherited",prior_deadline_unix=parent_state["deadline"]),
        reason="One exact rank requirement disposition with unchanged source facts, prose and accepted public meanings.")
    authref=record("work-authorization.json",permission.model_dump(mode="json"))
    review=ComponentWorkReview(reviewer_id="independent",implementer_id="implementer",authorization_raw_sha256=authref.raw_sha256,
        work_identity_sha256=component_work_identity(provisional),work_scope_sha256=digest(scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),verdict="GO",findings=())
    raw.update(work_authorization=authref.model_dump(mode="json"),work_review=record("review.json",review.model_dump(mode="json")).model_dump(mode="json"))
    request=GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    request_path=authdir/"request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    if warning_disposition.startswith(("host_stop_", "host_finish")):
        from pathlib import Path

        from pipeline.research import guide_corrections as service
        from pipeline.research import guide_owner_inputs as owners
        from pipeline.research.guide_correction_authoring import CorrectionAuthoringProblem
        from pipeline.research.guide_correction_contracts import (
            ComponentTechnicalDiagnosis,
            GuideArtifactBinding,
        )
        from pipeline.research.guide_correction_runtime import _claim_directory

        def stop_after_pair(*args, **kwargs):
            raise CorrectionAuthoringProblem("planning_return_required", required_owner="planning")
        def reject_receipt(*args, **kwargs):
            raise ValueError("Injected secondary successor validation failure")
        with monkeypatch.context() as patch:
            if warning_disposition in {"host_stop_unbound", "host_finish_unbound"}:
                patch.setattr(owners, "qualified_rank_component_owner_inputs", stop_after_pair)
            else:
                patch.setattr(service, "rebind_unchanged_author_draft", stop_after_pair)
            if warning_disposition == "host_stop_receipt":
                patch.setattr(service, "validate_decision_successor", reject_receipt)
                with pytest.raises(ValueError, match="secondary successor"):
                    execute_guide_correction(request_path, parent.directory, tmp_path/"execution-import", settings=settings,
                        campaign_root=campaigns, lineage_roots={"current-work":authdir})
            else:
                stopped = execute_guide_correction(request_path, parent.directory, tmp_path/"execution-import", settings=settings,
                    campaign_root=campaigns, lineage_roots={"current-work":authdir})
                assert not stopped.complete
        stopped_dir = Path(request.execution.output_path)
        stop = json.loads((stopped_dir/"correction/stop.json").read_bytes())
        assert stop == {"error_type":"CorrectionAuthoringProblem", "owner_accepted":False,
            "reason":"planning_return_required"}
        manifest = json.loads((stopped_dir/"run-manifest.json").read_bytes())
        assert not manifest.get("guide_owner_input_states")
        assert "correction/authoring-receipt.json" not in manifest["artifacts"]
        assert not (stopped_dir/"guides").exists()
        assert json.loads((stopped_dir/"runtime-state.json").read_bytes())["state"] == "incomplete"
        settled = json.loads(campaign.read_bytes())
        assert settled["runs"][child]["status"] == "incomplete"
        charged = [op for op in settled["operations"].values() if op["run"] == child]
        assert len(charged) == 2 and all(op["status"] == "completed" for op in charged)
        if warning_disposition == "host_stop_receipt":
            diagnostic = json.loads((stopped_dir/"correction/successor-validation-failed.json").read_bytes())
            assert diagnostic["reason"] == "Injected secondary successor validation failure"
            assert diagnostic["original_stop"] == "correction/stop.json"
            assert not (stopped_dir/"correction/successor.json").exists()
            report = json.loads((stopped_dir/"guide-report.json").read_bytes())
            assert not report["complete"] and "planning_return_required" in report["pages"][loaded.page_id]["blockers"]
            assert parent.ledger.path.read_bytes() == old_bytes
            return
        assert runner.calls == ["submit_rank_warning_dependency_proposal", "submit_rank_warning_dependency_assessment"]
        old_directory = Path(request.execution.output_path)
        old_root = "owner-" + request.execution.child_run_id
        def binding(relative):
            data = (old_directory/relative).read_bytes()
            return GuideArtifactBinding(root_id=old_root, path=relative, raw_sha256=sha256(data).hexdigest(),
                canonical_payload_sha256=digest(json.loads(data)))
        claim_path = _claim_directory(campaign, request)/"component-work"/component_work_identity(request)/"claim.json"
        claim_bytes = claim_path.read_bytes()
        runtime_bytes = (old_directory/"runtime-state.json").read_bytes()
        transition_dir = authdir/"technical-transition"
        def fresh_record(name, value):
            return save_binding(transition_dir,name,value).model_copy(update={"root_id":"component-transition"})
        note = fresh_record("review-note.json", {"finding":"Injected host fault after actual settled unbound rank pair; no semantic redo."})
        diagnosis = ComponentTechnicalDiagnosis(implementer_id="implementer", reviewer_id="independent", failure_kind="implementation",
            prior_claim_raw_sha256=sha256(claim_bytes).hexdigest(), prior_runtime_sha256=sha256(runtime_bytes).hexdigest(),
            previous_code_sha256=request.execution.profile.code_sha256, reviewed_code_sha256=request.execution.profile.code_sha256,
            review_artifacts=(note,), reason="Only technical completion was proposed; the actual settled rank judgment must refuse a redo.")
        transition = dict(kind="retry_unaccepted", prior_claim_raw_sha256=sha256(claim_bytes).hexdigest(),
            prior_attempt_manifest=binding("run-manifest.json").model_dump(mode="json"),
            prior_request_sha256=digest(request.model_dump(mode="json")), prior_runtime_sha256=sha256(runtime_bytes).hexdigest(),
            diagnosis=fresh_record("diagnosis.json",diagnosis.model_dump(mode="json")).model_dump(mode="json"))
        if warning_disposition.startswith("host_finish"):
            pair = json.loads((old_directory/"correction/rank-selection-derivation.json").read_bytes())["warning_dependencies"]
            transition.update(kind="finish_accepted_native", rank_pair=dict(
                derivation=binding("correction/rank-selection-derivation.json").model_dump(mode="json"),
                owner_producer=pair["owner_producer"], independent_producer=pair["independent_producer"]),
                native_authority=binding("correction/request.json").model_dump(mode="json"))
        retry_raw = request.model_dump(mode="json")
        retry_child = child + "-technical"
        retry_raw["execution"].update(child_run_id=retry_child,output_path=str(tmp_path/retry_child))
        provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(retry_raw))
        remaining = shared_original_correction_allocation(loaded.owner_inputs,provisional,campaign)
        retry_raw["execution"]["configuration"].update(remaining["remaining"])
        retry_raw["justification_artifact"] = fresh_record("justification.json",retry_raw["justification"]).model_dump(mode="json")
        retry_raw["adjudication_artifact"] = fresh_record("adjudication.json",retry_raw["adjudication"]).model_dump(mode="json")
        provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(retry_raw))
        authdata = permission.model_dump(mode="json")
        authdata.update(approval_id="reviewed-technical-return",transition=transition,
            execution_sha256=digest(provisional.execution.model_dump(mode="json")), inherited_public_pairs_remaining=0,
            predecessor_execution_authority=binding("correction/component-work-authority.json").model_dump(mode="json"),
            deadline=dict(kind="inherited",prior_deadline_unix=request.execution.absolute_deadline_unix))
        retry_auth = ComponentWorkAuthorization.model_validate_json(canonical_bytes(authdata))
        retry_ref = fresh_record("authorization.json",retry_auth.model_dump(mode="json"))
        retry_review = ComponentWorkReview(reviewer_id="independent",implementer_id="implementer",authorization_raw_sha256=retry_ref.raw_sha256,
            work_identity_sha256=component_work_identity(provisional),work_scope_sha256=digest(scope.model_dump(mode="json")),
            execution_sha256=digest(provisional.execution.model_dump(mode="json")),verdict="GO",findings=())
        retry_raw.update(work_authorization=retry_ref.model_dump(mode="json"),
            work_review=fresh_record("review.json",retry_review.model_dump(mode="json")).model_dump(mode="json"))
        retry = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(retry_raw))
        retry_path = transition_dir/"request.json"
        retry_path.write_bytes(canonical_bytes(retry.model_dump(mode="json")))
        calls_before = list(runner.calls)
        ledger_before = campaign.read_bytes()
        if warning_disposition == "host_finish":
            result = execute_guide_correction(retry_path,parent.directory,tmp_path/"retry-import",settings=settings,campaign_root=campaigns,
                lineage_roots={"current-work":authdir,"component-transition":transition_dir,old_root:old_directory})
            assert result.complete, result
            cold = load_parent_inputs(tmp_path/retry_child,loaded.page_id,seed_root=tmp_path/"finish-cold")
            assert cold.prepared_draft.page.model_dump(mode="json") == original_page
            assert cold.protected_authoring.raw_draft.model_dump(mode="json") == original_raw
            assert not cold.prepared_draft.gaps
            from pipeline.research.guide_selection_corrections import (
                qualify_retained_rank_completion,
            )
            retained_roots = {**loaded.artifact_roots, old_root:old_directory}
            for field in ("derivation", "owner_producer", "independent_producer"):
                wrong = getattr(retry_auth.transition.rank_pair, field).model_copy(update={"raw_sha256":"f"*64})
                bad_pair = retry_auth.transition.rank_pair.model_copy(update={field:wrong})
                bad = retry_auth.transition.model_copy(update={"rank_pair":bad_pair})
                with pytest.raises(ValueError):
                    qualify_retained_rank_completion(loaded,bad,roots=retained_roots,library=loaded.library)
            wrong = retry_auth.transition.native_authority.model_copy(update={"raw_sha256":"f"*64})
            with pytest.raises(ValueError, match="authority or derivation"):
                qualify_retained_rank_completion(loaded,retry_auth.transition.model_copy(update={"native_authority":wrong}),
                    roots=retained_roots,library=loaded.library)
            assert runner.calls.count("submit_rank_warning_dependency_proposal") == 1
            assert runner.calls.count("submit_rank_warning_dependency_assessment") == 1
            assert runner.calls.count("submit_guide_source_review") == 1
            assert runner.calls.count("submit_guide_reader_review") == 6
            assert not set(runner.calls) & {"submit_public_selection", "submit_guide_body", "submit_guide_caption", "submit_guide_selection"}
            assert claim_path.read_bytes() == claim_bytes and (old_directory/"runtime-state.json").read_bytes() == runtime_bytes
            now = json.loads(campaign.read_bytes())
            assert {k:v for k,v in now["operations"].items() if v["run"]==child} == {
                k:v for k,v in settled["operations"].items() if v["run"]==child}
            assert parent.ledger.path.read_bytes() == old_bytes
            return
        reason = ("component_work_finish_rank_judgment_not_ready" if warning_disposition == "host_finish_unbound"
            else "component_work_rank_judgment_cannot_be_retried")
        with pytest.raises(ValueError, match=reason):
            execute_guide_correction(retry_path,parent.directory,tmp_path/"retry-import",settings=settings,campaign_root=campaigns,
                lineage_roots={"current-work":authdir,"component-transition":transition_dir,old_root:old_directory})
        assert runner.calls == calls_before and campaign.read_bytes() == ledger_before
        assert claim_path.read_bytes() == claim_bytes and (old_directory/"runtime-state.json").read_bytes() == runtime_bytes
        assert not (tmp_path/retry_child).exists()
        assert parent.ledger.path.read_bytes() == old_bytes
        return
    from pipeline.research import guide_corrections as service

    chapter_contexts = []
    chapter_keys = service.guide_chapter_account_keys
    def checked_keys(basis, *, effective_public_obligations=None):
        assert effective_public_obligations is not None
        chapter_contexts.append(effective_public_obligations)
        return chapter_keys(basis, effective_public_obligations=effective_public_obligations)
    monkeypatch.setattr(service, "guide_chapter_account_keys", checked_keys)
    result=execute_guide_correction(request_path,parent.directory,tmp_path/"execution-import",settings=settings,
        campaign_root=campaigns,lineage_roots={"current-work":authdir})
    assert result.complete is (warning_disposition == "rank_coverage_only"), result
    assert len(chapter_contexts) == 1
    cold=load_parent_inputs(tmp_path/child,loaded.page_id,seed_root=tmp_path/"cold")
    assert cold.prepared_draft.page.model_dump(mode="json") == original_page
    assert cold.protected_authoring.raw_draft.model_dump(mode="json") == original_raw
    assert cold.entries.cast == loaded.entries.cast and cold.entries.source_questions == loaded.entries.source_questions
    assert cold.selection.inventory_complete
    assert runner.calls.count("submit_rank_warning_dependency_proposal") == 1
    assert runner.calls.count("submit_rank_warning_dependency_assessment") == 1
    assert not set(runner.calls) & {"submit_public_selection", "submit_guide_body", "submit_guide_caption", "submit_guide_selection"}
    assert parent.ledger.path.read_bytes() == old_bytes
    if warning_disposition == "mixed":
        assert cold.prepared_draft.gaps
    else:
        assert not cold.prepared_draft.gaps
        assert runner.calls.count("submit_guide_source_review") == 1
        assert runner.calls.count("submit_guide_reader_review") == 6
