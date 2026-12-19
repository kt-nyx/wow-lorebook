"""A source-owned role correction preserves prose and survives normal reopening."""
import json
import time
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import guide_catalog_fixture
import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.ai import config as ai_config
from pipeline.ai.config import AISettings
from pipeline.research import guide_corrections
from pipeline.research.guide_cast_role_return import role_state_sha256
from pipeline.research.guide_correction_contracts import (
    CastRoleReturnScope,
    ComponentWorkAuthorization,
    ComponentWorkReview,
    GuideCorrectionRequestV8,
    component_work_identity,
)
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
from pipeline.research.guide_corrections import execute_guide_correction, execution_profile
from pipeline.research.runtime import canonical_bytes, digest


@pytest.fixture(scope="module")
def role_parent(tmp_path_factory):
    base = tmp_path_factory.mktemp("role-parent")
    patch = pytest.MonkeyPatch()
    original = guide_catalog_fixture.run_guide_preview

    class EarlierRoleRunner(StoryPrefixQualityRunner):
        def response(self, prompt):
            value = super().response(prompt)
            if value["name"] == "submit_cast_research":
                value["arguments"]["actors"][0]["roles"][0].update(
                    relationship="neutral", reason="An earlier judgment treated the guardian as neutral.")
            return value

    patch.setattr(guide_catalog_fixture, "PairRunner", EarlierRoleRunner)
    patch.setattr(guide_catalog_fixture, "run_guide_preview", lambda *args, **kwargs:
        original(*args, **{**kwargs, "quality_contract": "guide_quality.v1",
            "config": replace(kwargs["config"], guide_revision_limit=0, review_turns=48)}))
    try:
        parent = guide_catalog_fixture.complete_pair(base / "parent", patch)
        parent.ledger.close_run(parent.directory.name, "complete" if parent.report["complete"] else "incomplete")
        loaded = load_parent_inputs(parent.directory, "instance-school", seed_root=base / "seed")
        assert loaded.protected_authoring is not None, parent.report
        return SimpleNamespace(directory=parent.directory, loaded=loaded, ledger=parent.ledger,
            executable=parent.directory.parent / "codex.exe")
    finally:
        patch.undo()


def test_actual_role_pair_changes_only_relationship_then_reviews_and_cold_reopens(
        role_parent, tmp_path, monkeypatch, correction):
    guide_catalog_fixture.mock_fresh_aag_clients(tmp_path, monkeypatch)
    parent, loaded = role_parent, role_parent.loaded
    actor = loaded.entries.cast.actors[0]
    ids = tuple(actor.proposal.presence_evidence_ids)
    scope = CastRoleReturnScope(entries=loaded.owner_inputs.provenance.producers.entries,
        cast_producer=loaded.owner_inputs.provenance.producers.cast,
        selection_proposal=loaded.owner_inputs.provenance.producers.selection_proposal,
        selection=loaded.owner_inputs.provenance.producers.selection,
        authoring=loaded.authoring_reference, prepared_draft=loaded.protected_authoring.recipe.prepared_draft,
        prepared_plan=loaded.authoring_artifacts.prepared_plan, prepared_body=loaded.authoring_artifacts.producer.prepared_body,
        prior_cast_sha256=digest(loaded.entries.cast.model_dump(mode="json")),
        actor_role_revisions={actor.id: role_state_sha256(actor)}, actor_evidence_ids={actor.id: ids})
    authdir = tmp_path / "current-work"

    def record(name, value):
        return save_binding(authdir, name, value).model_copy(update={"root_id": "current-work"})

    ledger = json.loads(parent.ledger.path.read_bytes())
    campaigns = tmp_path / "campaigns"
    campaigns.mkdir()
    campaign = campaigns / (ledger["campaign_id"] + ".json")
    campaign.write_bytes(parent.ledger.path.read_bytes())
    snapshot = loaded.correction_snapshot("entries", campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"], component_work_scope=scope)
    raw = correction[0].model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v8", kind="cast_role_return", owner="entries",
        correction_ordinal=2, parent_run_id=loaded.parent_run_id, parent_manifest=loaded.parent_manifest.model_dump(mode="json"),
        correction_root_run_id=loaded.parent_run_id, root_manifest=loaded.parent_manifest.model_dump(mode="json"),
        page_id=loaded.page_id, depiction_key=loaded.depiction_key, parent_page_sha256=loaded.prepared_draft.page_sha256,
        work_scope=scope.model_dump(mode="json"), affected_keys=[actor.id],
        allowed_mutations=[dict(target_key=actor.id, field_name="roles")],
        preserved_records=[dict(target_key=k, field_name=f, canonical_sha256=h)
            for (k, f), h in snapshot.record_hashes.items() if (k, f) != (actor.id, "roles")],
        inputs=[r.model_dump(mode="json") for r in loaded.artifact_roles], sources=loaded.source_bindings.model_dump(mode="json"),
        question_revisions=dict(snapshot.question_revisions),
        work_authorization=scope.entries.model_dump(mode="json"), work_review=scope.entries.model_dump(mode="json"))
    raw["required_checks"] = ["owner_validation", "source_qualification", "map_qualification", "selection_finalization",
        "plan_finalization", "draft_preservation", "link_compilation", "source_review", "distinct_view_reader_reviews",
        "cast_validation", "publication_scope"]
    raw["justification"].update(kind="owner_requested_revision", severity="optional", support="supported",
        required_owner="entries", target_keys=[actor.id], original_evidence_ids=list(ids),
        original_artifacts=[scope.entries.model_dump(mode="json")],
        explanation="The owner requests source-owned reconsideration of this exact opening relationship.")
    raw["adjudication"].update(required_owner="entries", target_keys=[actor.id], verdict="optional",
        justification_sha256=digest(raw["justification"]), parent_manifest_raw_sha256=loaded.parent_manifest.raw_sha256,
        page_id=loaded.page_id, page_sha256=loaded.prepared_draft.page_sha256,
        source_bindings_sha256=digest(raw["sources"]), original_evidence_ids=list(ids))
    raw["justification_artifact"] = record("justification.json", raw["justification"]).model_dump(mode="json")
    raw["adjudication_artifact"] = record("adjudication.json", raw["adjudication"]).model_dump(mode="json")

    class RoleRunner(StoryPrefixQualityRunner):
        def response(self, prompt):
            terminal = prompt["enabled_actions"][-1]["name"]
            if terminal in {"submit_cast_role_return", "submit_cast_role_return_assessment"}:
                packet = json.loads(prompt["conversation"][0]["content"])
                self.calls.append(terminal)
                if terminal == "submit_cast_role_return":
                    return dict(name=terminal, arguments=dict(context_sha256=packet["context_sha256"], disposition="ready",
                        rows=[dict(actor_id=actor.id, roles=[dict(audience="shared", relationship="ally", evidence_ids=list(ids),
                            reason="The original states the guardian initially aids both factions.")],
                            no_badge_reason=None, no_badge_evidence_ids=[])], reason="Opening aid is supported."))
                return dict(name=terminal, arguments=dict(context_sha256=packet["context_sha256"],
                    proposal_sha256=packet["proposal_sha256"], disposition="pass", rows=[dict(actor_id=actor.id,
                        supported=True, opening_safe=True, qualification_preserved=True, evidence_ids=list(ids),
                        reason="The independent original reading supports an opening ally.")], reason="Original checked."))
            return super().response(prompt)

    runner = RoleRunner()
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(parent.executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client, "QUALIFIED_CLI_SHA256", sha256(parent.executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    monkeypatch.setattr(guide_corrections, "CodexTokenEstimate", lambda _model: lambda _body: 100)
    settings = AISettings(codex_executable=parent.executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=parent.executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=lambda _body: 100)
    deadline = json.loads((parent.directory / "runtime-state.json").read_bytes())["deadline"]
    child = "research-codex-cast-role"
    configuration = json.loads((parent.directory / "run-manifest.json").read_bytes())["frozen"]["configuration"]
    raw["execution"].update(child_run_id=child, output_path=str(tmp_path / child), campaign_id=ledger["campaign_id"],
        campaign_max_calls=ledger["max_calls"], campaign_max_tokens=ledger["max_tokens"], configuration=configuration,
        profile=execution_profile(client).model_dump(mode="json"), absolute_deadline_unix=min(time.time()+600, deadline))
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    allocation = shared_original_correction_allocation(loaded.owner_inputs, provisional, campaign)
    raw["execution"]["configuration"].update(allocation["remaining"])
    provisional = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    permission = ComponentWorkAuthorization(approval_id="cast-role", authorizer_id="owner", implementer_id="implementer",
        page_id=loaded.page_id, parent_manifest=loaded.parent_manifest, work_identity_sha256=component_work_identity(provisional),
        work_scope_sha256=digest(scope.model_dump(mode="json")), execution_sha256=digest(provisional.execution.model_dump(mode="json")),
        allocation_manifest=loaded.parent_manifest, predecessor_execution_authority=loaded.parent_manifest,
        inherited_public_pairs_remaining=1, max_public_pairs=0,
        deadline=dict(kind="inherited", prior_deadline_unix=deadline), reason="Exact source-owned opening-role correction.")
    raw["work_authorization"] = record("permission.json", permission.model_dump(mode="json")).model_dump(mode="json")
    review = ComponentWorkReview(reviewer_id="independent", implementer_id="implementer",
        authorization_raw_sha256=raw["work_authorization"]["raw_sha256"], work_identity_sha256=permission.work_identity_sha256,
        work_scope_sha256=permission.work_scope_sha256, execution_sha256=permission.execution_sha256, verdict="GO", findings=())
    raw["work_review"] = record("review.json", review.model_dump(mode="json")).model_dump(mode="json")
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    path = authdir / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    before_manifest = (parent.directory / "run-manifest.json").read_bytes()
    before_operations = deepcopy(ledger["operations"])
    result = execute_guide_correction(path, parent.directory, tmp_path / "seed", settings=settings,
        campaign_root=campaigns, lineage_roots={**loaded.artifact_roots, "current-work": authdir})
    assert result.complete, result.report["pages"][loaded.page_id].get("blockers")
    assert runner.calls.count("submit_cast_role_return") == 1
    assert runner.calls.count("submit_cast_role_return_assessment") == 1
    assert runner.calls.count("submit_guide_source_review") == 1
    assert runner.calls.count("submit_guide_reader_review") == 6
    assert not {"submit_guide_body", "submit_guide_draft", "submit_public_selection", "submit_guide_plan",
        "submit_guide_caption", "submit_entry_sources", "submit_cast_research"} & set(runner.calls)
    cold = load_parent_inputs(tmp_path / child, loaded.page_id, seed_root=tmp_path / "cold")
    old, new = loaded.prepared_draft.page.model_dump(mode="json"), cold.prepared_draft.page.model_dump(mode="json")
    assert old["characters"][0]["initial_roles"]["shared"] == "neutral"
    assert new["characters"][0]["initial_roles"]["shared"] == "ally"
    old["characters"][0]["initial_roles"] = new["characters"][0]["initial_roles"]
    assert old == new
    assert cold.plan_proposal == loaded.plan_proposal
    assert cold.selection.inventory_complete == loaded.selection.inventory_complete
    assert cold.selection.inventory_gaps == loaded.selection.inventory_gaps
    assert (parent.directory / "run-manifest.json").read_bytes() == before_manifest
    after = json.loads(campaign.read_bytes())
    assert all(after["operations"][key] == value for key, value in before_operations.items())
