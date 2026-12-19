"""Caption-only work reuses actual native components and the ordinary correction service."""
import json
import time
from hashlib import sha256

import guide_catalog_fixture
import pytest
from test_guide_accepted_prefix_v3 import PrefixQualityRunner
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_rank_component_return_v8 import RankReturnRunner
from test_guide_rank_component_return_v8 import rank_native_parent as rank_native_parent
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.research.runtime import canonical_bytes, digest


class CaptionReturnRunner(RankReturnRunner):
    def response(self, prompt):
        result = super().response(prompt)
        if result["name"] == "submit_guide_caption":
            packet = json.loads(prompt["conversation"][0]["content"])
            if packet.get("revision_guidance"):
                result["arguments"]["text"] = "The Grove's school stands as an enduring local institution."
        return result



_BASE_NORMALIZE = guide_catalog_fixture.normalize_wikitext
_BASE_CLIENT = guide_catalog_fixture._client
_BASE_PREVIEW = guide_catalog_fixture.run_guide_preview


class LinkedCaptionParentRunner(StoryPrefixQualityRunner):
    def response(self, prompt):
        packet = json.loads(prompt["conversation"][0]["content"])
        terminal = prompt["enabled_actions"][-1]["name"]
        page = packet.get("subject", {}).get("id") or packet.get("guide_selection", {}).get("page_id")
        if terminal == "submit_caption_observations" and page == "instance-school":
            return PrefixQualityRunner.response(self, prompt)
        result = super().response(prompt)
        if terminal == "submit_guide_body" and page == "instance-school":
            targets = packet["approved_lore_targets"]
            if isinstance(targets, dict):
                targets = [dict(zip(targets["columns"], row, strict=True)) for row in targets["rows"]]
            target = next(row for row in targets if "The School" in row["labels"])
            from pipeline.research.guide_authoring import LoreLinkOccurrence
            result["arguments"]["lore_links"] = [LoreLinkOccurrence(field_path="/characters/0/default/description/text",
                exact_phrase="the School", target_id=target["id"], context_evidence_ids=target["evidence_ids"]).model_dump(mode="json")]
        return result


@pytest.fixture(scope="module")
def linked_caption_parent(tmp_path_factory):
    from dataclasses import replace

    from pipeline.ai import codex_research_client
    from pipeline.ai.research_tokens import CodexTokenEstimate

    path = tmp_path_factory.mktemp("caption-linked-parent")
    monkeypatch = pytest.MonkeyPatch()
    original_client = _BASE_CLIENT
    monkeypatch.setattr(guide_catalog_fixture, "normalize_wikitext", _BASE_NORMALIZE)
    def production_counter_parent(*args, **kwargs):
        old, ledger, fake = original_client(*args, **kwargs)
        return codex_research_client.CodexResearchClient(ledger, executable=old.executable, model=old.model,
            reasoning_effort=old.reasoning_effort, timeout_seconds=old.timeout_seconds, runner=fake,
            input_counter=CodexTokenEstimate(old.model)), ledger, fake
    monkeypatch.setattr(guide_catalog_fixture, "_client", production_counter_parent)
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", LinkedCaptionParentRunner)
    original = _BASE_PREVIEW
    monkeypatch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "config": replace(kwargs["config"], review_turns=24),
            "quality_contract": "guide_quality.v1"}))
    parent = guide_catalog_fixture.complete_pair(path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "complete")
    yield parent
    monkeypatch.undo()


@pytest.mark.parametrize("parent_fixture,reject_links,expected_complete", [
    ("rank_native_parent", False, False), ("linked_caption_parent", False, True),
    ("linked_caption_parent", True, False)])

def test_caption_component_retains_body_warnings_and_full_cold(request, tmp_path, monkeypatch, correction,
        parent_fixture, reject_links, expected_complete):
    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.guide_caption import PreparedCaption
    from pipeline.research.guide_correction_contracts import (
        CaptionReturnFinding,
        CaptionReturnScope,
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        component_work_identity,
    )
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
    from pipeline.research.guide_corrections import execute_guide_correction, execution_profile

    parent = request.getfixturevalue(parent_fixture)
    loaded = load_parent_inputs(parent.directory, "instance-school", seed_root=tmp_path / "prior-seed")
    original_page = loaded.prepared_draft.page.model_dump(mode="json")
    original_raw = loaded.protected_authoring.raw_draft.model_dump(mode="json")
    component = loaded.authoring_artifacts.producer
    caption = PreparedCaption.model_validate_json((loaded.artifact_roots[component.prepared_caption.root_id] /
        component.prepared_caption.path).read_bytes())
    authdir = tmp_path / "current-work"
    def record(name, value):
        return save_binding(authdir, name, value).model_copy(update={"root_id": "current-work"})
    origin = record("independent-caption-review.json", {"reviewer_id": "independent-caption-reviewer",
        "finding": "The caption needs a coherent place impression rather than a task briefing."})
    finding = CaptionReturnFinding(key="caption-purpose", reviewer_id="independent-caption-reviewer",
        caption_result_sha256=caption.result_sha256, explanation="The short caption should convey one supported place impression.",
        original_artifact=origin)
    finding_ref = record("caption-finding.json", finding.model_dump(mode="json"))
    scope = CaptionReturnScope(entries=loaded.owner_inputs.provenance.producers.entries,
        selection_proposal=loaded.owner_inputs.provenance.producers.selection_proposal,
        selection=loaded.owner_inputs.provenance.producers.selection,
        authoring=loaded.protected_authoring.recipe.authoring_output,
        prepared_draft=loaded.protected_authoring.recipe.prepared_draft,
        prepared_plan=loaded.protected_authoring.recipe.prepared_plan,
        caption_assignment=component.caption_assignment, prepared_caption=component.prepared_caption,
        prepared_body=component.prepared_body, findings=(finding_ref,),
        finding_revisions={finding.key: digest(finding.model_dump(mode="json"))})
    runner = CaptionReturnRunner()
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
    snapshot = loaded.correction_snapshot("caption", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"])
    raw = correction[0].model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v8", kind="caption_return", owner="caption", correction_ordinal=2,
        parent_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id, root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id, depiction_key=loaded.depiction_key, parent_page_sha256=loaded.prepared_draft.page_sha256,
        work_scope=scope.model_dump(mode="json"), affected_keys=[loaded.page_id],
        allowed_mutations=[dict(target_key=loaded.page_id, field_name="caption")],
        preserved_records=[dict(target_key=k,field_name=f,canonical_sha256=v) for (k,f),v in snapshot.record_hashes.items()
            if (k,f)!=(loaded.page_id,"caption")],
        inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles], sources=loaded.source_bindings.model_dump(mode="json"),
        question_revisions=dict(snapshot.question_revisions), work_authorization=scope.entries.model_dump(mode="json"),
        work_review=scope.entries.model_dump(mode="json"))
    raw["required_checks"] = sorted((set(raw["required_checks"]) - {"map_qualification"}) | {"cast_validation"})
    ids = sorted(snapshot.qualified_evidence_ids)
    originals = next(r.artifacts for r in loaded.artifact_roles if r.role == "original_evidence")
    raw["justification"].update(required_owner="caption", target_keys=[loaded.page_id], original_evidence_ids=ids,
        original_artifacts=[r.model_dump(mode="json") for r in originals])
    raw["adjudication"].update(required_owner="caption", target_keys=[loaded.page_id], original_evidence_ids=ids,
        justification_sha256=digest(raw["justification"]),parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id,page_sha256=loaded.prepared_draft.page_sha256,source_bindings_sha256=digest(raw["sources"]))
    raw["justification_artifact"] = record("justification.json",raw["justification"]).model_dump(mode="json")
    raw["adjudication_artifact"] = record("adjudication.json",raw["adjudication"]).model_dump(mode="json")
    child = "research-codex-caption-component"
    parent_state = json.loads((parent.directory / "runtime-state.json").read_bytes())
    config = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    raw["execution"].update(child_run_id=child,output_path=str(tmp_path/child),campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"],campaign_max_tokens=ledger["max_tokens"],configuration=config,
        profile=execution_profile(client).model_dump(mode="json"),absolute_deadline_unix=min(time.time()+600,parent_state["deadline"]))
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    allocation = shared_original_correction_allocation(loaded.owner_inputs,provisional,campaign)
    raw["execution"]["configuration"].update(allocation["remaining"])
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    permission = ComponentWorkAuthorization(approval_id="current-caption-work",authorizer_id="owner",implementer_id="implementer",
        page_id=loaded.page_id,parent_manifest=loaded.parent_manifest,work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(scope.model_dump(mode="json")),execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        allocation_manifest=loaded.parent_manifest,predecessor_execution_authority=loaded.parent_manifest,
        inherited_public_pairs_remaining=1,max_public_pairs=0,deadline=dict(kind="inherited",prior_deadline_unix=parent_state["deadline"]),
        reason="One exact same-source caption return, retaining every body field, effective link and private warning.")
    authref = record("work-authorization.json",permission.model_dump(mode="json"))
    review = ComponentWorkReview(reviewer_id="independent",implementer_id="implementer",authorization_raw_sha256=authref.raw_sha256,
        work_identity_sha256=component_work_identity(provisional),work_scope_sha256=digest(scope.model_dump(mode="json")),
        execution_sha256=digest(provisional.execution.model_dump(mode="json")),verdict="GO",findings=())
    raw.update(work_authorization=authref.model_dump(mode="json"),work_review=record("review.json",review.model_dump(mode="json")).model_dump(mode="json"))
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    request_path = authdir / "request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    if reject_links:
        from pipeline.research import guide_workflow
        def fail_caption_links(*args, **kwargs):
            raise ValueError("A scoped new-caption link does not compile")
        monkeypatch.setattr(guide_workflow, "finalize_bound_links", fail_caption_links)
    result = execute_guide_correction(request_path,parent.directory,tmp_path/"execution-import",settings=settings,
        campaign_root=campaigns,lineage_roots={"current-work":authdir})
    assert result.complete is expected_complete, result
    if reject_links:
        assert runner.calls == ["submit_guide_caption"]
        output = tmp_path / child
        assert (output / "correction/caption-return.json").is_file()
        assert not list((output / "editorial" / loaded.page_id).glob("guide-page-*.json"))
        assert not list((output / "editorial" / loaded.page_id).glob("guide-unlinked-*.json"))
        assert not (output / "guides").exists()
        manifest = json.loads((output / "run-manifest.json").read_bytes())
        assert not manifest.get("guide_owner_input_states")
        successor = json.loads((output / "correction/successor.json").read_bytes())
        assert successor["owner_decision"] != "accepted"
        assert loaded.prepared_draft.page.model_dump(mode="json") == original_page
        from pipeline.research.guide_correction_contracts import (
            ComponentTechnicalDiagnosis,
            GuideArtifactBinding,
        )
        from pipeline.research.guide_correction_runtime import _claim_directory

        old_directory = output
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
        note = fresh_record("review-note.json", {"finding":"Injected host fault after actual settled unbound caption result; no semantic redo."})
        diagnosis = ComponentTechnicalDiagnosis(implementer_id="implementer", reviewer_id="independent", failure_kind="implementation",
            prior_claim_raw_sha256=sha256(claim_bytes).hexdigest(), prior_runtime_sha256=sha256(runtime_bytes).hexdigest(),
            previous_code_sha256=request.execution.profile.code_sha256, reviewed_code_sha256=request.execution.profile.code_sha256,
            review_artifacts=(note,), reason="Only technical completion was proposed; the actual settled caption judgment must refuse a redo.")
        transition = dict(kind="retry_unaccepted", prior_claim_raw_sha256=sha256(claim_bytes).hexdigest(),
            prior_attempt_manifest=binding("run-manifest.json").model_dump(mode="json"),
            prior_request_sha256=digest(request.model_dump(mode="json")), prior_runtime_sha256=sha256(runtime_bytes).hexdigest(),
            diagnosis=fresh_record("diagnosis.json",diagnosis.model_dump(mode="json")).model_dump(mode="json"))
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
        with pytest.raises(ValueError, match="component_work_caption_judgment_cannot_be_retried"):
            execute_guide_correction(retry_path,parent.directory,tmp_path/"retry-import",settings=settings,campaign_root=campaigns,
                lineage_roots={"current-work":authdir,"component-transition":transition_dir,old_root:old_directory})
        assert runner.calls == calls_before and campaign.read_bytes() == ledger_before
        assert claim_path.read_bytes() == claim_bytes and (old_directory/"runtime-state.json").read_bytes() == runtime_bytes
        assert not (tmp_path/retry_child).exists()
        assert parent.ledger.path.read_bytes() == old_bytes
        return
    assert runner.calls == ["submit_guide_caption", "submit_guide_source_review", *["submit_guide_reader_review"] * 6]
    cold = load_parent_inputs(tmp_path/child,loaded.page_id,seed_root=tmp_path/"cold")
    after = cold.prepared_draft.page.model_dump(mode="json")
    assert after["at_a_glance"] != original_page["at_a_glance"]
    before_body = {key:value for key,value in original_page.items() if key != "at_a_glance"}
    after_body = {key:value for key,value in after.items() if key != "at_a_glance"}
    assert after_body == before_body
    assert cold.protected_authoring.raw_draft.writer_gaps == loaded.protected_authoring.raw_draft.writer_gaps
    assert original_raw == loaded.protected_authoring.raw_draft.model_dump(mode="json")
    assert cold.entries == loaded.entries and cold.selection == loaded.selection
    if parent_fixture == "linked_caption_parent":
        assert loaded.prepared_draft.link_assembly.assembled_proposals
        assert cold.prepared_draft.link_assembly.assembled_proposals == loaded.prepared_draft.link_assembly.assembled_proposals
    assert cold.authoring_artifacts.producer.body_phase == component.body_phase
    assert cold.authoring_artifacts.producer.prepared_body == component.prepared_body
    assert cold.authoring_artifacts.producer.caption_phase != component.caption_phase
    assert parent.ledger.path.read_bytes() == old_bytes
