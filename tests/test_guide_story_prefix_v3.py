"""Resume an accepted story partition through native receipts and ordinary checks."""
import json
import time
from copy import deepcopy
from hashlib import sha256

import guide_catalog_fixture
import pytest
from guide_catalog_fixture import PairRunner, complete_pair
from test_guide_accepted_prefix_v3 import PrefixQualityRunner

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_entry_prefix import load_entry_prefix


@pytest.mark.parametrize("form", ["focused", "full", "digest_only", "changed_context", "lost_quest", "wrong_digest", "missing_digest"])
def test_story_supplement_accepts_only_exact_bound_projection(tmp_path, form):
    from test_guide_story_source_followup import setup

    from pipeline.research.guide_correction_inputs import ParentInputProblem
    from pipeline.research.guide_entries import story_source_followup_context
    from pipeline.research.guide_entry_prefix import _validate_story_supplement_projection
    from pipeline.research.runtime import digest

    _, _, quests, basis, _, decisions = setup(tmp_path)
    focused, selected_quests = story_source_followup_context(decisions=decisions, quests=quests, inventory=basis.inventory)
    packet = {"frozen_story_decisions_sha256": digest(decisions.model_dump(mode="json")),
        "provisional_story_decisions": focused,
        "quest_observations": [quest.model_dump(mode="json") for quest in selected_quests]}
    if form == "full":
        packet.update(provisional_story_decisions=decisions.model_dump(mode="json"),
            quest_observations=[quest.model_dump(mode="json") for quest in quests])
    elif form == "digest_only":
        packet.pop("provisional_story_decisions")
    elif form == "changed_context":
        packet["provisional_story_decisions"]["groups"][0]["significance_reason"] = "A different accepted story."
    elif form == "lost_quest":
        packet["quest_observations"] = []
    elif form == "wrong_digest":
        packet["frozen_story_decisions_sha256"] = "0" * 64
    elif form == "missing_digest":
        packet.pop("frozen_story_decisions_sha256")
    if form in {"changed_context", "lost_quest", "wrong_digest", "missing_digest"}:
        with pytest.raises(ParentInputProblem, match="entry_prefix_supplement_has_another"):
            _validate_story_supplement_projection(packet, decisions=decisions, quests=quests, inventory=basis.inventory)
    else:
        _validate_story_supplement_projection(packet, decisions=decisions, quests=quests, inventory=basis.inventory)


class RejectingStoryFollowupRunner(PairRunner):
    """Ask one bounded source question, then submit an invalid second partition."""

    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        packet = json.loads(prompt["conversation"][0]["content"])
        supplement_records = {}
        if terminal == "submit_entry_sources" and "frozen_story_decisions_sha256" in packet:
            from pipeline.research.guide_delivery import packet_original_records
            from pipeline.research.wire import expand_source_records

            supplement_records = packet_original_records(packet)
            results = []
            for row in prompt["conversation"]:
                if row.get("type") == "function_call_output":
                    value = json.loads(row["output"])
                    assert "error" not in value, value
                    units = value.get("units", [])
                    records = expand_source_records(units) if isinstance(units, dict) else units
                    supplement_records.update({r["evidence_id"]: r for r in records})
                    results.extend(value.get("results", []))
            if not any("small routine errand" in row["text"] for row in supplement_records.values()):
                document = next((r["document_id"] for r in results if r.get("name") == "A Small Errand"), None)
                return ({"name": "read_source", "arguments": {"document_id": document, "selection": None,
                    "start": 0, "max_chars": 6000}} if document else
                    {"name": "search_sources", "arguments": {"query": "A Small Errand", "limit": 5}})
        if terminal == "submit_story_decisions" and "provisional_story_decisions" in packet:
            self.calls.append(terminal)
            # Repeat the same rejected answer through the finite submission
            # ceiling. PairRunner otherwise raises on intentional host feedback.
            return {"name": terminal, "arguments": {"groups": [], "omissions": [],
                "pair_decisions": [], "source_gaps": packet["prior_source_questions"], "research_notes": []}}
        result = super().response(prompt)
        if terminal == "submit_story_decisions":
            if "provisional_story_decisions" in packet:
                # Dropping the observed quest is an actual invalid native answer.
                result["arguments"].update(omissions=[], source_gaps=packet["prior_source_questions"])
            else:
                result["arguments"]["source_gaps"] = [{"key": "errand-significance",
                    "question": "Does this errand have wider regional significance?",
                    "affected_keys": ["zone-grove"], "material": True,
                    "next_discriminating_source_or_null": "The original errand description",
                    "status": "open", "evidence_ids": [], "resolution_or_null": None}]
        elif terminal == "submit_entry_sources" and "frozen_story_decisions_sha256" in packet:
            proof = next(eid for eid, row in supplement_records.items() if "small routine errand" in row["text"])
            question = deepcopy(packet["prior_source_questions"][0])
            question.update(status="resolved", evidence_ids=[proof],
                resolution_or_null="The original explicitly calls it a small routine errand.")
            result["arguments"]["questions"] = [question]
        return result


class StoryPrefixQualityRunner(PrefixQualityRunner):
    def response(self, prompt):
        terminal = prompt["enabled_actions"][-1]["name"]
        if terminal == "submit_caption_observations":
            from pipeline.research.guide_delivery import packet_original_records

            packet = json.loads(prompt["conversation"][0]["content"])
            records = packet_original_records(packet)
            proof = next(eid for eid, row in records.items() if "ancient trees" in row["text"])
            self.calls.append(terminal)
            return {"name": terminal, "arguments": {"observations": [{"key": "ancient-grove",
                "statement": "The Grove's institution tends ancient trees.", "spatial_scope": "The Grove.",
                "temporal_scope": "The checked opening.", "eligibility_reason": "Literal original description.",
                "evidence_ids": [proof]}], "writer_gaps": []}}
        result = super().response(prompt)
        if result["name"] == "submit_guide_caption":
            result["arguments"]["text"] = "Ancient trees endure under the Grove's care."
        if result["name"] == "submit_guide_selection":
            packet = json.loads(prompt["conversation"][0]["content"])
            result["arguments"]["questions"] = packet.get("prior_source_questions", [])
        if result["name"] == "submit_story_decisions":
            packet = json.loads(prompt["conversation"][0]["content"])
            result["arguments"]["source_gaps"] = packet.get("prior_source_questions", [])
            if "owned_result_domain" in packet:
                result["arguments"].update(
                    decision_context_sha256=packet["proposal_protocol"]["decision_context_sha256"],
                    base_revision_sha256=packet["proposal_protocol"]["base_revision_sha256"])
        return result


@pytest.fixture
def story_parent(tmp_path, monkeypatch):
    campaign_root = tmp_path / "campaigns"
    monkeypatch.setattr(guide_catalog_fixture, "CodexCampaignLedger", lambda _path, campaign_id, **kwargs:
        CodexCampaignLedger(campaign_root / f"{campaign_id}.json", campaign_id, **kwargs))
    monkeypatch.setattr(guide_catalog_fixture, "PairRunner", RejectingStoryFollowupRunner)
    parent = complete_pair(tmp_path / "parent", monkeypatch)
    parent.ledger.close_run(parent.directory.name, "incomplete")
    parent.campaign_root = campaign_root
    return parent


def test_story_prefix_authenticates_partition_supplement_and_original_quest_universe(story_parent, tmp_path):
    parent = story_parent
    page = parent.directory / "editorial/zone-grove"
    assert (page / "guide-major-stories.json").is_file(), parent.report
    assert (page / "guide-story-sources.json").is_file(), parent.report
    assert (page / "guide-major-stories-followup-failed.json").is_file(), parent.report
    before_manifest = (parent.directory / "run-manifest.json").read_bytes()
    before_ledger, before_calls = parent.ledger.path.read_bytes(), len(parent.runner.dispatches)
    prefix = load_entry_prefix(parent.directory, "zone-grove", seed_root=tmp_path / "seed",
        accepted_boundary="story_followup")
    prefix.validate()
    assert prefix.next_owner == "story_followup"
    assert [child.id for child in prefix.child_guides] == ["instance-school"]
    assert len(prefix.initial_story_quests) == 1
    assert [p.path.rsplit("/", 1)[-1] for p in prefix.accepted_predecessor_phases] == [
        "guide-major-stories.json", "guide-story-sources.json"]
    assert all("followup-failed" not in ref.path for ref in prefix.native_phases)
    assert before_manifest == (parent.directory / "run-manifest.json").read_bytes()
    assert before_ledger == parent.ledger.path.read_bytes()
    assert before_calls == len(parent.runner.dispatches)


def test_story_prefix_service_resumes_only_followup_and_cold_qualifies_zone(story_parent, tmp_path, monkeypatch):
    from test_guide_correction_contracts import save_binding

    from pipeline.ai import codex_research_client
    from pipeline.ai import config as ai_config
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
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

    parent = story_parent
    prefix = load_entry_prefix(parent.directory, "zone-grove", seed_root=tmp_path / "seed",
        accepted_boundary="story_followup")
    manifest_before = (parent.directory / "run-manifest.json").read_bytes()
    ledger_before = json.loads(parent.ledger.path.read_bytes())
    child_id = "research-codex-accepted-story-grove"
    allocation = entry_prefix_allocation(prefix, parent.ledger.path, child_run_id=child_id)
    config = json.loads(manifest_before)["frozen"]["configuration"]
    config.update(allocation["remaining"])
    runner = StoryPrefixQualityRunner()
    executable = tmp_path / "parent/codex.exe"
    monkeypatch.setattr(ai_config, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    settings = AISettings(codex_executable=executable)
    client = codex_research_client.CodexResearchClient(parent.ledger, executable=executable,
        model=settings.model, reasoning_effort=settings.reasoning_effort, timeout_seconds=settings.request_timeout_seconds,
        input_counter=CodexTokenEstimate(settings.model), max_input_tokens=config["max_input_tokens"],
        max_output_tokens=config["max_output_tokens"])
    execution = GuideCorrectionExecution(child_run_id=child_id, output_path=str(tmp_path / child_id),
        campaign_id=ledger_before["campaign_id"], campaign_max_calls=ledger_before["max_calls"],
        campaign_max_tokens=ledger_before["max_tokens"], configuration=config,
        profile=execution_profile(client), absolute_deadline_unix=time.time() + 180)
    authority = tmp_path / "authorization"

    def record(name, value):
        return save_binding(authority, name, value).model_copy(update={"root_id": "authorization"})

    approval = record("owner.json", {"authorized_plan": "docs/guide-quality-implementation-plan.md",
        "owner_instruction": "Fixture authorization of the reviewed accepted story checkpoint.",
        "publication_approval": False, "next_owner": "story_followup",
        "scope": "verified accepted entry checkpoint; unfinished owner and full downstream checks; original shared accounting retained"})
    request = AcceptedEntryPrefixRequest(parent_manifest=prefix.parent_manifest, page_id=prefix.page_id,
        prefix_sha256=prefix.snapshot_sha256, next_owner="story_followup", owner_approval=approval,
        independent_review=approval, execution=execution)
    review = EntryPrefixContinuationReview(request_scope_sha256=entry_prefix_request_scope(request),
        reviewer_id="independent-fixture-reviewer", approved=True, reason="Accepted originals and unfinished boundary checked.")
    request = request.model_copy(update={"independent_review": record("review.json", review.model_dump(mode="json"))})
    path = authority / "request.json"
    path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    result = execute_entry_prefix_continuation(path, parent.directory, tmp_path / "seed", settings=settings,
        campaign_root=parent.campaign_root)
    assert result.report["complete"], result.report
    page_report = result.report["pages"]["zone-grove"]
    assert page_report["source_disposition"] == "pass"
    assert page_report["reader_dispositions"] == ["pass"] * 6
    assert runner.calls[0] == "submit_story_decisions"
    assert runner.calls.count("submit_story_decisions") == 1
    assert "submit_entry_sources" not in runner.calls
    cold = load_parent_inputs(tmp_path / child_id, "zone-grove", seed_root=tmp_path / "cold")
    producers = cold.owner_inputs.provenance.producers
    bindings = cold.owner_inputs.producer_bindings
    initial = next(ref for ref in bindings if ref.path.endswith("/guide-major-stories.json"))
    followup = next(ref for ref in bindings if ref.path.endswith("/guide-major-stories-followup.json"))
    assert initial.root_id == producers.basis_root_id
    assert followup.root_id == producers.entries.root_id != initial.root_id
    assert cold.authoring_artifacts.schema_version == "guide_authoring_artifacts.v2"
    assert cold.selection.landmarks[0].target_guide_id == "instance-school"
    assert manifest_before == (parent.directory / "run-manifest.json").read_bytes()
    after = json.loads(parent.ledger.path.read_bytes())
    assert all(after["operations"][key] == value for key, value in ledger_before["operations"].items())
