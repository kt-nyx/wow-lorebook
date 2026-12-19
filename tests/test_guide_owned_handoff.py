"""New native episodes preserve old proof without granting it to new commands."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_codex_research_client import Runner, _client
from test_research_stage import _sources

from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_cast import CastResearchPayload
from pipeline.research.guide_correction_inputs import _completed_phase, _Root
from pipeline.research.guide_delivery import history_original_records
from pipeline.research.guide_owned_handoff import verify_owned_phase_result
from pipeline.research.stage import ResearchConfiguration, _prepare


@pytest.mark.parametrize("extra_provisional_repair", [False, True])
def test_native_owned_phase_handoff_revalidates_all_rows_and_rejects_borrowed_old_delivery(tmp_path, monkeypatch, extra_provisional_repair):
    original_id = document = None
    prompts = []
    valid_repairs = 0

    class RepairRunner(Runner):
        def __call__(self, args, **kwargs):
            nonlocal valid_repairs
            if "exec" in args:
                prompt = json.loads(kwargs["input"])
                prompts.append(deepcopy(prompt))
                packet = json.loads(prompt["conversation"][0]["content"])
                protocol = packet["proposal_protocol"]
                for item in prompt["conversation"]:
                    if item.get("type") == "function_call_output":
                        protocol = json.loads(item["output"]).get("proposal_protocol", protocol)
                if "owned_provisional_predecessor" not in packet:
                    value = {key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")}
                    value.update(rows=[], actors=[], source_coverage_evidence_ids=[original_id], source_gaps=["A source decision needs correction."])
                    self.action = {"name": "submit_cast_research", "arguments": value}
                else:
                    originals = history_original_records(prompt["conversation"])
                    if len(prompt["conversation"]) > 1 and original_id not in originals:
                        self.action = {"name": "read_source", "arguments": {
                            "document_id": document, "selection": None, "start": 0, "max_chars": 6000}}
                    else:
                        if original_id in originals:
                            valid_repairs += 1
                        self.action = {"name": "submit_cast_research", "arguments": {
                            **{key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")},
                            "actor_changes": [], "actor_additions": [], "row_changes": [], "row_additions": [],
                            "source_coverage_evidence_ids": [original_id],
                            "source_gaps_or_null": ["A second source decision needs correction."]
                                if extra_provisional_repair and valid_repairs == 1 else []}}
            return super().__call__(args, **kwargs)

    source = _sources(tmp_path / "source")
    client, ledger, runner = _client(tmp_path, monkeypatch, runner=RepairRunner())
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "handoff", max_calls=60, max_tokens=2_000_000)
    client.ledger = ledger
    # A deterministic counter makes the first invalid whole-response retry too
    # large. It never grants additional calls or tokens to the new episode.
    def count(body):
        history = body["prompt"]["conversation"]
        packet = json.loads(history[0]["content"])
        return client.max_input_tokens + 1 if len(history) > 1 and "owned_provisional_predecessor" not in packet else 100

    client.input_counter.counter = count
    run = _prepare(source, tmp_path / "run", client, ledger, "one",
        ResearchConfiguration(publication_format="guide-v2", codex_run_max_calls=60,
            codex_run_max_tokens=2_000_000), False, quality_contract="guide_quality.v1")
    row = run.library.orientation("zone-grove", max_chars=6000)["units"][0]
    original_id, document = row["evidence_id"], row["document_id"]
    packet = {"subject": {"id": "zone-grove"}, "depiction_key": "standing", "source_records": [row]}

    def validate(value, offered):
        if value.source_gaps:
            raise ValueError("The complete provisional result still has its original source gap")
        assert original_id in offered

    try:
        result = run.phase("zone-grove", "owned-cast", "zone-grove-research", CastResearchPayload,
            "Inspect the supplied originals.", packet, terminal="submit_cast_research", max_turns=6,
            source_tools=True, semantic_validator=validate)
        assert result.payload.source_gaps == []
        assert len(prompts) == 4 + int(extra_provisional_repair)
        assert run.state.data["counters"]["zone-grove-research"] == len(prompts)
        assert "owned_provisional_predecessor" in json.loads(prompts[1]["conversation"][0]["content"])
        assert original_id not in history_original_records(prompts[1]["conversation"])
        assert "Unknown evidence IDs" in prompts[2]["conversation"][-1]["output"]
        saved = json.loads((run.directory / result.artifact_path).read_bytes())
        assert saved["schema_version"] == "owned_phase_result.v1"
        assert len(saved["proposal_audit"]["commands"]) == 2 + int(extra_provisional_repair)
        root = _Root("owned", run.directory)
        originals, history = verify_owned_phase_result(root, saved, library=run.library)
        assert original_id in originals
        assert len(history) > len(saved["history"])
        cold = _completed_phase(root, result.artifact_path)
        assert original_id in cold.delivered
    finally:
        run.sources.close()


def test_cross_record_structural_failure_remains_provisional_and_can_be_repaired():
    from pipeline.research.guide_owned_results import OwnedResultAdapter
    from pipeline.research.proposals import ProposalSession
    from pipeline.research.runtime import digest

    adapter = OwnedResultAdapter(owner="cast", context={"subject": {"id": "instance-fixture"}})
    session = ProposalSession(adapter, CastResearchPayload)
    row = dict(key="old-statue", observed_name="Old Statue", classification="historical", actor_keys=[],
        evidence_ids=["original"], classification_evidence_ids=["original"], reason="A historical monument.", rank_only_coverage=None)
    initial = dict(decision_context_sha256=adapter.context_sha256, base_revision_sha256=digest(session.state),
        rows=[row, row], actors=[], source_coverage_evidence_ids=["original"], source_gaps=[])
    with pytest.raises(ValueError, match="Duplicate roster"):
        session.apply(initial, operation_id="initial", call_id="initial")
    assert session.state["initialized"] and len(session.state["payload"]["rows"]) == 2
    repair = dict(decision_context_sha256=adapter.context_sha256, base_revision_sha256=digest(session.state),
        row_changes=[dict(index=1, expected_sha256=digest(row), replacement=None)], row_additions=[],
        actor_changes=[], actor_additions=[], source_coverage_evidence_ids=None, source_gaps_or_null=None)
    result = session.apply(repair, operation_id="repair", call_id="repair")
    assert len(result.rows) == 1
    history = [{"type": "function_call", "name": "submit", "call_id": key, "arguments": json.dumps(value)}
        for key, value in (("initial", initial), ("repair", repair))]
    restored = ProposalSession(OwnedResultAdapter(owner="cast", context={"subject": {"id": "instance-fixture"}}), CastResearchPayload)
    restored.verify_completed(session.audit(), history, terminal="submit", payload=result.model_dump(mode="json"))


@pytest.mark.parametrize("targets", [["base-second", "base-second-route"], ["invented-route"], ["foreign-page-group"]])
def test_small_native_story_repair_can_reference_only_its_current_base_addresses(tmp_path, monkeypatch, targets):
    from types import SimpleNamespace

    from test_guide_stories import payload_for

    from pipeline.research.guide_stories import StoryDecisionPayload
    from pipeline.research.runtime import ResearchRuntimeError

    original_id = None
    expected_groups = None
    replies = 0

    class AddressRunner(Runner):
        def __call__(self, args, **kwargs):
            nonlocal replies, expected_groups
            if "exec" in args:
                replies += 1
                prompt = json.loads(kwargs["input"])
                packet = json.loads(prompt["conversation"][0]["content"])
                protocol = packet["proposal_protocol"]
                for item in prompt["conversation"]:
                    if item.get("type") == "function_call_output":
                        protocol = json.loads(item["output"]).get("proposal_protocol", protocol)
                controls = {key: protocol[key] for key in ("decision_context_sha256", "base_revision_sha256")}
                if replies == 1:
                    quests = [SimpleNamespace(key="quest-one", faction="shared", field_evidence={"description": [original_id]})]
                    value = payload_for(quests)
                    second = deepcopy(value["groups"][0])
                    second.update(key="base-second", identity_anchor_quest_key="quest-two", member_quest_keys=["quest-two"])
                    second["entries"][0].update(route_key="base-second-route", quest_key="quest-two")
                    value["groups"].append(second)
                    value["research_notes"] = []
                    value = StoryDecisionPayload.model_validate(value).model_dump(mode="json")
                    expected_groups = deepcopy(value["groups"])
                else:
                    value = {"group_changes": [], "group_additions": [], "omissions_or_null": None,
                        "pair_decisions_or_null": None, "research_notes_or_null": None,
                        "source_gaps_or_null": [{"key": "retained-question", "question": "Does this account need another source?",
                            "affected_keys": targets, "material": False, "next_discriminating_source_or_null": None,
                            "status": "open", "evidence_ids": [original_id], "resolution_or_null": None}]}
                self.action = {"name": "submit_story_decisions", "arguments": {**controls, **value}}
            return super().__call__(args, **kwargs)

    source = _sources(tmp_path / "source")
    client, ledger, runner = _client(tmp_path, monkeypatch, runner=AddressRunner())
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "address-repair", max_calls=60, max_tokens=2_000_000)
    client.ledger = ledger
    run = _prepare(source, tmp_path / "run", client, ledger, "address-repair",
        ResearchConfiguration(publication_format="guide-v2", codex_run_max_calls=60,
            codex_run_max_tokens=2_000_000), False, quality_contract="guide_quality.v1")
    original = run.library.orientation("zone-grove", max_chars=6000)["units"][0]
    original_id = original["evidence_id"]
    observed = []

    def validate(value, offered):
        observed.append(value.model_dump(mode="json"))
        assert original_id in offered
        assert value.model_dump(mode="json")["groups"] == expected_groups
        if not value.source_gaps:
            raise ValueError("The complete provisional result still needs its structured question")

    try:
        options = dict(terminal="submit_story_decisions", max_turns=2, source_tools=False, semantic_validator=validate)
        packet = {"subject": {"id": "zone-grove"}, "source_records": [original]}
        if targets[0] == "base-second":
            result = run.phase("zone-grove", "address-repair", "zone-grove-research", StoryDecisionPayload,
                "Retain the source meaning and repair its question.", packet, **options)
            assert result.payload.source_gaps[0].affected_keys == targets
            assert len(observed) == 2  # The full assembled result is revalidated.
        else:
            with pytest.raises(ResearchRuntimeError):
                run.phase("zone-grove", "address-repair", "zone-grove-research", StoryDecisionPayload,
                    "Retain the source meaning and repair its question.", packet, **options)
            failed = json.loads((run.directory / "editorial/zone-grove/address-repair-failed.json").read_bytes())
            assert "Unknown affected_keys references" in failed["last_error"]
            assert all(not value["source_gaps"] for value in observed)
        assert len(runner.dispatches) == 2
    finally:
        run.sources.close()
