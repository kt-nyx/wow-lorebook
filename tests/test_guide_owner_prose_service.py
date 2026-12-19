"""An explicit minor owner edit reaches the ordinary writer and cold loader."""
import json
import time
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from test_guide_cast_role_service import role_parent as role_parent
from test_guide_cast_role_service import (
    test_actual_role_pair_changes_only_relationship_then_reviews_and_cold_reopens as run_role_correction,
)
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_prose_correction import prose_parent as prose_parent
from test_guide_rank_component_return_v8 import RankReturnRunner
from test_guide_rank_component_return_v8 import rank_native_parent as rank_native_parent
from test_guide_rank_component_return_v8 import (
    test_rank_component_actual_pair_binding_only_and_full_cold as run_rank_correction,
)
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.ai import config as ai_config
from pipeline.ai.config import AISettings
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research import guide_corrections
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_contracts import (
    ComponentWorkAuthorization,
    ComponentWorkReview,
    GuideArtifactBinding,
    GuideCorrectionRequestV8,
    OwnerProseReturnScope,
    component_work_identity,
)
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_correction_runtime import (
    component_work_position,
    shared_original_correction_allocation,
)
from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
from pipeline.research.guide_owner_prose import OwnerProseRequest, owner_prose_component_source
from pipeline.research.runtime import canonical_bytes, digest


def run_owner_return(parent, tmp_path, monkeypatch, correction, *, history_only=False):
    guide_catalog_fixture.mock_fresh_aag_clients(tmp_path, monkeypatch)
    loaded = parent.loaded
    authdir = tmp_path / "current-work"
    authority_root = "owner-prose-work"

    def record(name, value):
        return save_binding(authdir, name, value).model_copy(update={"root_id": authority_root})

    evidence = loaded.protected_authoring.raw_draft.field_evidence[0].evidence_ids[0]
    summary = "currently" if hasattr(loaded.prepared_draft.page, "zone_id") else "overview"
    fields = (("/history_sections/0/body/text", "/history_sections/1/body/text") if history_only
        else (f"/{summary}/text", "/history_sections/0/body/text"))
    owner_record = OwnerProseRequest.model_validate_json(canonical_bytes(dict(
        page_id=loaded.page_id, parent_page_sha256=loaded.prepared_draft.page_sha256,
        user_instruction="Please make the supported minor clarity edits, retaining the rest.",
        requests=[dict(key="owner-clarity", field_paths=list(fields),
            instruction="Clarify the institution's existing purpose without expanding the guide.",
            evidence_ids=[evidence])])) )
    producer = owner_prose_component_source(loaded.authoring_artifacts, loaded.artifact_roots).producer
    scope = OwnerProseReturnScope(entries=loaded.owner_inputs.provenance.producers.entries,
        selection_proposal=loaded.owner_inputs.provenance.producers.selection_proposal,
        selection=loaded.owner_inputs.provenance.producers.selection,
        authoring=loaded.authoring_reference,
        prepared_draft=loaded.protected_authoring.recipe.prepared_draft,
        prepared_plan=loaded.authoring_artifacts.prepared_plan,
        prepared_body=producer.prepared_body,
        owner_request=record("owner-request.json", owner_record.model_dump(mode="json")),
        body_fields=fields)
    # This exact current sidecar is not an invented historical input.
    loaded = replace(loaded, artifact_roots={**loaded.artifact_roots, authority_root: authdir})
    ledger = json.loads(parent.ledger.path.read_bytes())
    parent_manifest = json.loads((parent.directory / "run-manifest.json").read_bytes())
    old_request = (json.loads((parent.directory / "correction/request.json").read_bytes())
        if (parent.directory / "correction/request.json").exists() else None)
    if old_request is not None:
        # Descendant accounting requires its real prior admission claims and
        # their exact campaign path; copying only the ledger loses that proof.
        campaign = parent.ledger.path
        campaigns = campaign.parent
    else:
        campaigns = tmp_path / "campaigns"
        campaigns.mkdir()
        campaign = campaigns / (ledger["campaign_id"] + ".json")
        campaign.write_bytes(parent.ledger.path.read_bytes())
    snapshot = loaded.correction_snapshot("prose", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"],
        component_work_scope=scope)
    raw = correction[0].model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v8", kind="owner_prose_return", owner="prose",
        correction_ordinal=2, parent_run_id=loaded.parent_run_id,
        parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=old_request["correction_root_run_id"] if old_request else loaded.parent_run_id,
        root_manifest=old_request["root_manifest"] if old_request else loaded.parent_manifest.model_dump(mode="json"), page_id=loaded.page_id,
        depiction_key=loaded.depiction_key, parent_page_sha256=loaded.prepared_draft.page_sha256,
        work_scope=scope.model_dump(mode="json"), affected_keys=list(fields),
        allowed_mutations=[dict(target_key=f, field_name="prose") for f in fields],
        preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=h)
            for (k, f), h in snapshot.record_hashes.items() if (k, f) not in {(p, "prose") for p in fields}],
        inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles],
        sources=loaded.source_bindings.model_dump(mode="json"), question_revisions=dict(snapshot.question_revisions),
        work_authorization=scope.entries.model_dump(mode="json"), work_review=scope.entries.model_dump(mode="json"))
    raw["required_checks"] = ["owner_validation", "source_qualification", "selection_finalization",
        "plan_finalization", "draft_preservation", "link_compilation", "source_review",
        "distinct_view_reader_reviews", "publication_scope"]
    if loaded.entries.cast is not None:
        raw["required_checks"].append("cast_validation")
    raw["justification"].update(kind="owner_requested_revision", severity="optional", support="supported",
        required_owner="prose", target_keys=list(fields), original_evidence_ids=[evidence],
        original_artifacts=[scope.owner_request.model_dump(mode="json")],
        explanation="The owner requests exact minor edits, without relabeling the original source review.")
    raw["adjudication"].update(required_owner="prose", target_keys=list(fields), verdict="optional",
        justification_sha256=digest(raw["justification"]), parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id, page_sha256=loaded.prepared_draft.page_sha256,
        source_bindings_sha256=digest(raw["sources"]), original_evidence_ids=[evidence])
    raw["justification_artifact"] = record("justification.json", raw["justification"]).model_dump(mode="json")
    raw["adjudication_artifact"] = record("adjudication.json", raw["adjudication"]).model_dump(mode="json")

    class CorrectingRunner(RankReturnRunner if history_only else StoryPrefixQualityRunner):
        def response(self, prompt):
            if prompt["enabled_actions"][-1]["name"] == "submit_guide_body":
                packet = json.loads(prompt["conversation"][0]["content"])
                assert packet["owner_prose_requests"]["factual_authority"] is False
                assert "prose_review_findings" not in packet
                assert packet["allowed_prose_fields"] == sorted(fields)
                if loaded.authoring_artifacts.producer.kind == "host_derivation":
                    assert "public_selection_producers" not in packet
                    retained = packet["retained_authoring_context"]
                    assert retained["schema_version"] == "retained_authoring_context.v1"
                    assert retained["current_page_sha256"] == loaded.prepared_draft.page_sha256
                    assert retained["current_selection_sha256"] == digest(loaded.selection.model_dump(mode="json"))
                    assert retained["current_plan_sha256"] == loaded.prepared_plan.plan_sha256
                body = deepcopy(packet["prior_manuscript"])
                body["schema_version"] = "guide_body_draft.v1"
                body["page"].pop("at_a_glance")
                for key in ("field_evidence", "writer_gaps", "lore_links"):
                    body[key] = [row for row in body[key] if row["field_path"] != "/at_a_glance/text"]
                if not history_only:
                    body["page"][summary]["text"] = "The institution tends ancient trees."
                else:
                    body["page"]["history_sections"][1]["body"]["text"] = "Ancient trees flourished under the institution's care."
                body["page"]["history_sections"][0]["body"]["text"] = "The Grove's institution tends ancient trees."
                self.calls.append("submit_guide_body")
                return {"name": "submit_guide_body", "arguments": body}
            return super().response(prompt)

    runner = CorrectingRunner()
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(parent.executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client, "QUALIFIED_CLI_SHA256", sha256(parent.executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    counter_factory = (lambda _model: lambda _body: 100) if parent_manifest["frozen"]["client"]["input_counter"].get(
        "base_counter", {}).get("mode") == "custom_counter" else CodexTokenEstimate
    monkeypatch.setattr(guide_corrections, "CodexTokenEstimate", counter_factory)
    settings = AISettings(codex_executable=parent.executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=parent.executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort,
        timeout_seconds=settings.request_timeout_seconds, input_counter=counter_factory(settings.model))
    deadline = json.loads((parent.directory / "runtime-state.json").read_bytes())["deadline"]
    child = "research-codex-owner-prose"
    configuration = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    raw["execution"].update(child_run_id=child, output_path=str(tmp_path / child), campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"], configuration=configuration,
        profile=execution_profile(client).model_dump(mode="json"), absolute_deadline_unix=min(time.time() + 600, deadline))
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    raw["correction_ordinal"] = component_work_position(campaign, provisional)
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    allocation = shared_original_correction_allocation(loaded.owner_inputs, provisional, campaign)
    raw["execution"]["configuration"].update(allocation["remaining"])
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    previous = parent_manifest["frozen"].get("guide_component_work")
    authority_path = parent.directory / "correction/component-work-authority.json"
    predecessor = (GuideArtifactBinding(root_id=loaded.parent_manifest.root_id,
        path="correction/component-work-authority.json", raw_sha256=sha256(authority_path.read_bytes()).hexdigest(),
        canonical_payload_sha256=digest(json.loads(authority_path.read_bytes()))) if previous else loaded.parent_manifest)
    allocation_manifest = json.loads(authority_path.read_bytes())["allocation_manifest"] if previous else loaded.parent_manifest
    permission = ComponentWorkAuthorization(approval_id="owner-prose", authorizer_id="owner", implementer_id="implementer",
        page_id=loaded.page_id, parent_manifest=loaded.parent_manifest, work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(scope.model_dump(mode="json")), execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        allocation_manifest=allocation_manifest, predecessor_execution_authority=predecessor,
        inherited_public_pairs_remaining=previous["public_pairs_remaining"] if previous else 1, max_public_pairs=0,
        deadline=dict(kind="inherited", prior_deadline_unix=deadline), reason="The owner authorizes exact source-bound minor edits.")
    raw["work_authorization"] = record("permission.json", permission.model_dump(mode="json")).model_dump(mode="json")
    review = ComponentWorkReview(reviewer_id="independent", implementer_id="implementer",
        authorization_raw_sha256=raw["work_authorization"]["raw_sha256"], work_identity_sha256=permission.work_identity_sha256,
        work_scope_sha256=permission.work_scope_sha256, execution_sha256=permission.execution_sha256, verdict="GO", findings=())
    raw["work_review"] = record("review.json", review.model_dump(mode="json")).model_dump(mode="json")
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    path = authdir / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    before = (parent.directory / "run-manifest.json").read_bytes()
    result = execute_guide_correction(path, parent.directory, tmp_path / "seed", settings=settings,
        campaign_root=campaigns, lineage_roots={**loaded.artifact_roots, authority_root: authdir})
    assert result.complete, result.report
    assert runner.calls.count("submit_guide_body") == 1
    assert runner.calls.count("submit_guide_source_review") == 1
    assert runner.calls.count("submit_guide_reader_review") == 6
    assert not {"submit_public_selection", "submit_guide_plan", "submit_guide_caption", "submit_entry_sources"} & set(runner.calls)
    cold = load_parent_inputs(tmp_path / child, loaded.page_id, seed_root=tmp_path / "cold")
    assert cold.prepared_draft.page.at_a_glance == loaded.prepared_draft.page.at_a_glance
    assert cold.selection == loaded.selection and cold.prepared_plan == loaded.prepared_plan
    assert cold.authoring_artifacts.producer.prepared_caption == producer.prepared_caption
    assert (parent.directory / "run-manifest.json").read_bytes() == before
    after = json.loads(campaign.read_bytes())
    assert all(after["operations"][key] == value for key, value in ledger["operations"].items())
    return cold


@pytest.mark.parametrize("prose_parent", ["pass"], indirect=True)
def test_minor_owner_prose_runs_only_body_preserves_caption_and_cold_reopens(
        prose_parent, tmp_path, monkeypatch, correction):
    run_owner_return(prose_parent, tmp_path, monkeypatch, correction)


def test_derived_current_roles_survive_owner_prose_and_cold_reopen(role_parent, tmp_path, monkeypatch, correction):
    role_case = tmp_path / "role-correction"
    role_case.mkdir()
    run_role_correction(role_parent, role_case, monkeypatch, correction)
    directory = role_case / "research-codex-cast-role"
    loaded = load_parent_inputs(directory, "instance-school", seed_root=tmp_path / "derived-inputs")
    assert loaded.authoring_artifacts.producer.kind == "host_derivation"
    assert loaded.prepared_draft.page.characters[0].initial_roles.shared == "ally"
    ledger_value = json.loads(role_parent.ledger.path.read_bytes())
    path = next((role_case / "campaigns").glob("*.json"))
    ledger = CodexCampaignLedger(path, ledger_value["campaign_id"], max_calls=ledger_value["max_calls"],
        max_tokens=ledger_value["max_tokens"], require_existing=True)
    prose_case = tmp_path / "prose-correction"
    prose_case.mkdir()
    run_owner_return(SimpleNamespace(directory=directory, loaded=loaded, ledger=ledger,
        executable=role_parent.executable), prose_case, monkeypatch, correction)


def test_rank_effects_survive_unrelated_history_return_and_cold_reopen(
        rank_native_parent, tmp_path, monkeypatch, correction):
    rank_case = tmp_path / "rank-correction"
    rank_case.mkdir()
    run_rank_correction(rank_native_parent, rank_case, monkeypatch, correction, "rank_coverage_only")
    directory = rank_case / "research-codex-rank-component-rank-coverage-only"
    from pipeline.research import guide_correction_inputs, guide_owner_inputs

    accepted_imports, handoffs = [], []
    original_import = guide_correction_inputs.load_accepted_component_inputs
    original_qualify = guide_owner_inputs.qualify_loaded_rank_component

    def tracked_import(*args, **kwargs):
        accepted_imports.append((args, kwargs))
        return original_import(*args, **kwargs)

    def tracked_qualify(bundle, subject):
        value = original_qualify(bundle, subject)
        if value is not None and subject.parent_run_id == directory.name:
            handoffs.append((value, bundle, subject))
        return value

    from pipeline.research.historical_verification import historical_verification_scope

    with historical_verification_scope():
        with monkeypatch.context() as observed:
            observed.setattr(guide_correction_inputs, "load_accepted_component_inputs", tracked_import)
            observed.setattr(guide_owner_inputs, "qualify_loaded_rank_component", tracked_qualify)
            loaded = load_parent_inputs(directory, "instance-school", seed_root=tmp_path / "rank-derived-inputs")
        assert len(accepted_imports) == 1  # Admission and protected authoring share one exact proof.
        assert len(handoffs) == 1
        handoff, bundle, subject = handoffs[0]
        assert handoff.for_inputs(bundle, subject) is handoff.result
        assert handoff.result.requirement_effects.context.inputs.library is handoff.original_effect_library
        stale = replace(subject, selection=subject.selection.model_copy(update={"page_id": "instance-other"}))
        assert handoff.for_inputs(bundle, stale) is None
        assert handoff.for_inputs(bundle, replace(subject, library=object())) is None
        with pytest.raises(ValueError, match="actual qualified producer"):
            replace(handoff, _capability=object()).for_inputs(bundle, subject)
        changed_proof = bundle.rank_derivation.model_copy(update={"derivation":
            bundle.rank_derivation.derivation.model_copy(update={"raw_sha256": "0" * 64})})
        with pytest.raises(ValueError, match="raw_hash_mismatch"):
            guide_owner_inputs.requalify_rank_derivation(bundle.model_copy(update={"rank_derivation": changed_proof}),
                subject, rank_component_handoff=handoff)
        ref = bundle.rank_derivation.derivation
        proof_path = subject.artifact_roots[ref.root_id] / ref.path
        assert proof_path.is_relative_to(tmp_path)
        proof_bytes = proof_path.read_bytes()
        try:
            proof_path.write_bytes(proof_bytes + b"\n")
            with pytest.raises(ValueError, match="input bytes changed"):
                handoff.for_inputs(bundle, subject)
        finally:
            proof_path.write_bytes(proof_bytes)
    with pytest.raises(ValueError, match="outside its original load operation"):
        handoff.for_inputs(bundle, subject)
    assert loaded.authoring_artifacts.producer.kind == "host_derivation"
    warnings = loaded.protected_authoring.raw_draft.writer_gaps
    assert warnings and any(row.material for row in warnings)
    assert not loaded.bound_prose.gaps and not loaded.prepared_draft.gaps
    assert not loaded.prepared_plan.gaps
    path = next((rank_case / "campaigns").glob("*.json"))
    state = json.loads(path.read_bytes())
    ledger = CodexCampaignLedger(path, state["campaign_id"], max_calls=state["max_calls"],
        max_tokens=state["max_tokens"], require_existing=True)
    prose_case = tmp_path / "prose-correction"
    prose_case.mkdir()
    cold = run_owner_return(SimpleNamespace(directory=directory, loaded=loaded, ledger=ledger,
        executable=rank_native_parent.directory.parent / "codex.exe"), prose_case, monkeypatch, correction,
        history_only=True)
    assert cold.protected_authoring.raw_draft.writer_gaps == warnings
    assert not cold.bound_prose.gaps and not cold.prepared_draft.gaps and not cold.prepared_plan.gaps
    assert cold.entries.cast == loaded.entries.cast
    assert cold.entries.source_questions == loaded.entries.source_questions
    from test_guide_accepted_authoring_authority import (
        assert_inherited_rank_persistence_boundaries,
        assert_retained_warning_boundaries,
    )

    assert_retained_warning_boundaries(cold.protected_authoring.rank_requirement_effects)
    assert_inherited_rank_persistence_boundaries(cold)
