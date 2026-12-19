"""Accepted-roster prefix uses actual native predecessors, never failed actors."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest
from guide_catalog_fixture import PairRunner, complete_pair

from pipeline.research.guide_correction_inputs import ParentInputProblem
from pipeline.research.guide_entry_prefix import load_entry_prefix


class RejectingCastRunner(PairRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal == "submit_cast_research" and hasattr(self, "rejected_cast"):
            self.calls.append(terminal)
            return deepcopy(self.rejected_cast)
        result = super().response(prompt)
        if result["name"] == "submit_cast_research":
            result["arguments"]["actors"][0]["candidate"]["observed_name"] = "Unattested Guardian"
            self.rejected_cast = deepcopy(result)
        return result


class PrefixQualityRunner(PairRunner):
    """Simulate native answers, retaining real source/owner/compiler checks."""

    def response(self, prompt):
        from pipeline.research.guide_delivery import packet_original_records
        from pipeline.research.runtime import digest

        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        records = packet_original_records(packet)
        if terminal == "submit_public_selection":
            value = {"decisions": [{"obligation_id": row["obligation_id"], "decision": "retain",
                "public_meaning": {"statement": row["minimum_meaning"], "section": "history",
                    "necessary_context": [], "qualifications": row["required_qualifications"],
                    "evidence_ids": row["evidence_ids"]}, "evidence_ids": row["evidence_ids"],
                "reason": "The source-backed institutional meaning explains this fixture."} for row in packet["obligations"]]}
        elif terminal == "submit_public_selection_check":
            value = {"proposal_sha256": packet["proposal_sha256"], "decisions": [{"obligation_id": row["obligation_id"],
                "source_supported": True, "opening_safe": True, "necessary_meaning_preserved": True,
                "context_and_qualification_preserved": True, "evidence_ids": list(records)[:1],
                "reason": "Independent original fixture assessment."} for row in packet["proposal"]["decisions"]],
                "no_missing_important_meaning": True, "source_authorities_compatible": True,
                "findings": [], "evidence_ids": list(records)[:1], "disposition": "pass"}
        elif terminal == "submit_caption_observations":
            proof = next(eid for eid, row in records.items() if "The School is a dungeon" in row["text"])
            value = {"observations": [{"key": "local-school", "statement": "A school within the Grove.",
                "spatial_scope": "The school, with no extrapolated interior details.", "temporal_scope": "The checked opening.",
                "eligibility_reason": "Literal original description.", "evidence_ids": [proof]}], "writer_gaps": []}
        elif terminal == "submit_caption_observation_check":
            value = {"proposal_sha256": packet["proposal_sha256"], "frame_sha256": packet["frame_sha256"],
                "decisions": [{"observation_key": row["key"], "decision": "approve", "evidence_ids": row["evidence_ids"],
                    "reason": "The fictional source describes this school."} for row in packet["proposal"]["observations"]],
                "writer_gaps": []}
        elif terminal == "submit_guide_caption":
            value = {"schema_version": "caption_result.v1", "page_id": packet["page_id"], "assignment_sha256": packet["assignment_sha256"],
                "text": "A local school stands within the Grove.",
                "evidence_ids": sorted({eid for row in packet["observations"] for eid in row["evidence_ids"]}),
                "lore_links": [], "writer_gaps": [], "private_rationale": "A finite supported fixture description."}
        elif terminal == "submit_cast_research" and "owned_result_domain" in packet:
            result = super().response(prompt)
            return {"name": terminal, "arguments": {**result["arguments"],
                "decision_context_sha256": packet["proposal_protocol"]["decision_context_sha256"],
                "base_revision_sha256": packet["proposal_protocol"]["base_revision_sha256"]}}
        elif terminal in {"submit_guide_plan", "submit_guide_body"}:
            adapted = deepcopy(prompt)
            adapted["enabled_actions"][-1]["name"] = "submit_guide_draft" if terminal == "submit_guide_body" else terminal
            result = super().response(adapted)
            value = result["arguments"]
            if terminal == "submit_guide_plan":
                for key in ("unresolved_questions", "single_chapter_justification", "single_chapter_evidence_ids"):
                    value.pop(key)
                value.update(schema_version="guide_plan_proposal.v2", question_dependencies=[], source_gap_requests=[])
                for chapter in value["chapters"]:
                    chapter["account_keys"] = packet["required_chapter_account_keys"]
            else:
                value["page"].pop("at_a_glance")
                value["field_evidence"] = [row for row in value["field_evidence"] if row["field_path"] != "/at_a_glance/text"]
                value["schema_version"] = "guide_body_draft.v1"
            return {"name": terminal, "arguments": value}
        else:
            return super().response(prompt)
        self.calls.append(terminal)
        assert digest(value)
        return {"name": terminal, "arguments": value}


def test_real_accepted_roster_prefix_keeps_original_proof_and_rejects_legacy_scope(tmp_path, monkeypatch):
    import guide_catalog_fixture

    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", RejectingCastRunner)
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    page = parent.directory / "editorial/instance-school"
    assert (page / "guide-roster-floor.json").is_file()
    assert (page / "guide-cast-research-failed.json").is_file()
    assert not (page / "guide-cast-research.json").exists()
    before = parent.ledger.path.read_bytes()
    dispatches = len(parent.runner.dispatches)
    with pytest.raises(ParentInputProblem, match="later_accepted_work"):
        load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / "legacy")
    prefix = load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / "accepted",
        accepted_boundary="cast")
    prefix.validate()
    assert prefix.next_owner == "cast"
    assert len(prefix.accepted_predecessor_phases) == 1
    floor = prefix.accepted_predecessor_phases[0]
    assert floor.path.endswith("/guide-roster-floor.json")
    assert floor.path in prefix.parent_phase_paths
    assert floor.artifact["payload"]["rows"][0]["observed_name"] == "Captain Rook"
    assert prefix.failed_source_prefix.artifact.path.endswith("/guide-cast-research-failed.json")
    assert all("cast-research" not in ref.path for ref in prefix.native_phases)
    assert before == parent.ledger.path.read_bytes()
    assert dispatches == len(parent.runner.dispatches)
    with pytest.raises(ParentInputProblem, match="changed_after_qualification"):
        replace(prefix, next_owner="roster").validate()


def test_unknown_request_version_rejects_before_any_dispatch():
    from pipeline.research.guide_entry_prefix_service import parse_entry_prefix_request

    with pytest.raises(ValueError, match="Unknown entry prefix request"):
        parse_entry_prefix_request({"schema_version": "guide_entry_prefix_request.v999"})


def test_v3_service_starts_with_cast_and_cold_qualifies_composed_output(tmp_path, monkeypatch):
    import time
    from hashlib import sha256

    import guide_catalog_fixture
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.guide_correction_contracts import GuideCorrectionExecution
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_entry_prefix_service import (
        AcceptedEntryPrefixRequest,
        EntryPrefixContinuationReview,
        entry_prefix_allocation,
        entry_prefix_request_scope,
        execute_entry_prefix_continuation,
    )
    from pipeline.research.runtime import canonical_bytes

    campaign_root = tmp_path / "campaigns"
    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs))
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", RejectingCastRunner)
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    prefix = load_entry_prefix(parent.directory, "instance-school", seed_root=tmp_path / "seed", accepted_boundary="cast")
    child_id = "research-codex-accepted-cast-school"
    allocation = entry_prefix_allocation(prefix, parent.ledger.path, child_run_id=child_id)
    parent_manifest = (parent.directory / "run-manifest.json").read_bytes()
    original_ledger = json.loads(parent.ledger.path.read_bytes())
    config = json.loads(parent_manifest)["frozen"]["configuration"]
    config.update(allocation["remaining"])
    runner = PrefixQualityRunner()
    executable = tmp_path / "parent/codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=config["max_input_tokens"],
        max_output_tokens=config["max_output_tokens"])
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=original_ledger["campaign_id"], campaign_max_calls=original_ledger["max_calls"],
        campaign_max_tokens=original_ledger["max_tokens"], configuration=config,
        profile=execution_profile(client), absolute_deadline_unix=time.time() + 180)
    authority = tmp_path / "authorization"

    def record(name, value):
        return save_binding(authority, name, value).model_copy(update={"root_id": "authorization"})

    approval = record("owner.json", {"authorized_plan": "docs/guide-quality-implementation-plan.md",
        "owner_instruction": "Fixture authorization of the reviewed accepted checkpoint implementation.",
        "publication_approval": False, "next_owner": "cast",
        "scope": "verified accepted entry checkpoint; unfinished owner and full downstream checks; original shared accounting retained"})
    request = AcceptedEntryPrefixRequest(parent_manifest=prefix.parent_manifest, page_id=prefix.page_id,
        prefix_sha256=prefix.snapshot_sha256, next_owner="cast", owner_approval=approval,
        independent_review=approval, execution=execution)
    review = EntryPrefixContinuationReview(request_scope_sha256=entry_prefix_request_scope(request),
        reviewer_id="independent-fixture-reviewer", approved=True, reason="The finite accepted floor is checked.")
    request = request.model_copy(update={"independent_review": record("review.json", review.model_dump(mode="json"))})
    path = authority / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_entry_prefix_continuation(path, parent.directory, tmp_path / "seed", settings=settings,
        campaign_root=campaign_root)
    assert result.report["complete"], result.report
    assert runner.calls[0] == "submit_cast_research"
    assert "submit_roster_floor" not in runner.calls and "submit_entry_sources" not in runner.calls
    cold = load_parent_inputs(tmp_path / child_id, "instance-school", seed_root=tmp_path / "cold")
    producers = cold.owner_inputs.provenance.producers
    assert producers.roster_floor.root_id == producers.basis_root_id
    assert producers.cast.root_id == producers.entries.root_id != producers.roster_floor.root_id
    assert cold.authoring_artifacts.schema_version == "guide_authoring_artifacts.v2"
    assert parent_manifest == (parent.directory / "run-manifest.json").read_bytes()
    current_ledger = json.loads(parent.ledger.path.read_bytes())
    assert all(current_ledger["operations"][key] == value for key, value in original_ledger["operations"].items())


@pytest.mark.parametrize("changed", [None, "motive", "presence", "required", "membership", "coverage"])
def test_identity_requalification_cannot_change_story_or_membership(changed):
    from pipeline.research.guide_entry_prefix import inventory_identity_transition

    prior = {"subject_page_id": "instance-school", "depiction_key": "opening",
        "candidates": [{"id": "old-scoped", "identity_key": "scoped:source", "observed_wiki_url": None,
            "proposal": {"local_relation": "Keeps the school", "presence": "present", "required": True},
            "source_evidence": [{"evidence_id": "original-identity"}]}],
        "coverage": [{"candidate_ids": ["old-scoped"], "required": True}]}
    current = deepcopy(prior)
    current["candidates"][0].update(id="observed-person", identity_key="observed:person",
        observed_wiki_url="https://warcraft.wiki.gg/wiki/Observed_Person")
    current["coverage"][0]["candidate_ids"] = ["observed-person"]
    if changed == "motive":
        current["candidates"][0]["proposal"]["local_relation"] = "Seeks the school's ruin"
    elif changed in {"presence", "required"}:
        current["candidates"][0]["proposal"][changed] = False
    elif changed == "membership":
        current["candidates"] = []
    elif changed == "coverage":
        current["coverage"][0]["required"] = False
    if changed is None:
        receipt = inventory_identity_transition(prior, current)
        assert receipt["historical_inventory"] == prior
        assert receipt["current_inventory"] == current
        assert receipt["candidate_id_transitions"] == [{"prior_id": "old-scoped", "current_id": "observed-person"}]
    else:
        with pytest.raises(ParentInputProblem, match="identity_transition_changed"):
            inventory_identity_transition(prior, current)
