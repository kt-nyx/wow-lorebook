"""A later source judgment closes only the exact inventory obligations it owns."""
import json
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_codex_research_client import Runner
from test_guide_entries import basis_for, entries_for
from test_guide_inventory import candidate, source
from test_research_stage import _sources

from pipeline.ai import codex_research_client as codex
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_correction_inputs import _completed_phase, _Root
from pipeline.research.guide_delivery import packet_original_records, phase_original_records
from pipeline.research.guide_entries import (
    EntrySourcePayload,
    EntrySourceReconciliationPayloadV2,
    SelectionProposal,
    apply_entry_source_coverage,
    apply_entry_source_reconciliation,
    entry_source_coverage_context,
    entry_source_coverage_evidence,
    entry_source_reconciliation_scope,
    finalize_selection,
    reconcile_entry_source_coverage,
)
from pipeline.research.guide_inventory import finalize_inventory
from pipeline.research.guide_models import ResearchCoverage
from pipeline.research.guide_owner_inputs import verify_native_producer
from pipeline.research.guide_stories import StoryDecisionPayload
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import ResearchConfiguration, _prepare


def inputs(library, metadata, *, candidates=(), depiction="standing", refs=("selected",)):
    basis = basis_for(library, metadata, candidates=candidates, depiction=depiction, representation=refs[0])
    eid = next(iter(library._records))
    keys = [item.key for item in candidates]
    rows = [ResearchCoverage(key=key, section="story_invitations", status="gap", candidate_keys=keys,
        evidence_ids=[eid], reason=reason, required=True) for key, reason in [
            ("opening-survey", "The intended starting offers and their locations still need qualification."),
            ("selected-access", "An alternative arrival is uncertain; the story owner must choose a supported opening.")]]
    research = basis.research.model_copy(update={"coverage": rows}, deep=True)
    inventory = finalize_inventory(research, library=library, subject_page_id=metadata.id, depiction_key=depiction,
        offered_evidence_ids=basis.offered_evidence_ids, offered_documents=basis.offered_documents,
        applicable_representation_refs=refs)
    basis = replace(basis, research=research, inventory=inventory)
    entries = replace(entries_for(basis), candidate_inventory=inventory,
        story_decisions=StoryDecisionPayload(groups=[], omissions=[], pair_decisions=[], source_gaps=[], research_notes=[]))
    return SimpleNamespace(basis=basis, entries=entries, library=library, refs=refs, depiction=depiction, eid=eid)


def fixture(tmp_path):
    library, reads = source(tmp_path)
    site = candidate(reads, "Sunspire", name="Sunspire", key="sunspire", scope={
        "depiction_key": "current-frame", "applicability": "current", "representation_refs": ["selected"],
        "evidence_ids": [next(iter(library._records))], "qualification": None})
    return inputs(library, PageMetadata("zone-valley", "zone", "Observed Valley",
        "https://warcraft.wiki.gg/wiki/Observed_Valley"), candidates=[site], depiction="current-frame")


def response(f, *, unresolved=False):
    return EntrySourcePayload(coverage_evidence_ids=[f.eid], questions=list(f.entries.source_questions), research_notes=[],
        coverage=[row.proposal.model_copy(update={"status": "gap" if unresolved else "source_backed",
            "reason": "Delivered originals support the selected scope; the unselected alternative remains unknown."}, deep=True)
            for row in f.entries.candidate_inventory.coverage])


def apply(f, payload, *, delivered=None):
    return apply_entry_source_coverage(f.basis, f.entries, payload, library=f.library,
        delivered_evidence_ids=f.entries.offered_evidence_ids if delivered is None else delivered,
        depiction_key=f.depiction, representation_refs=f.refs)


def test_same_key_source_judgment_closes_selection_without_rewriting_candidate_facts(tmp_path):
    f = fixture(tmp_path)
    original = deepcopy(f.entries.candidate_inventory.model_dump(mode="json"))
    proposal = SelectionProposal(landmarks=[], characters=[], questions=[], coverage=[{
        "section": section, "complete": True, "evidence_ids": [f.eid], "reason": "The fictional source inventory was considered.",
        "provisional_obligations": []} for section in ("landmarks", "story_invitations")])
    before = finalize_selection(proposal, basis=f.basis, entries=f.entries, library=f.library)
    assert not before.inventory_complete
    updated = apply(f, response(f))
    after = finalize_selection(proposal, basis=f.basis, entries=replace(f.entries, candidate_inventory=updated), library=f.library)
    assert after.inventory_complete and not after.inventory_gaps
    assert updated.candidates == f.entries.candidate_inventory.candidates
    assert f.entries.candidate_inventory.model_dump(mode="json") == original
    assert all(row.proposal.required for row in updated.coverage)


@pytest.mark.parametrize("fault", ["missing_key", "extra_key", "duplicate", "required", "section", "candidate_scope",
    "old_proof", "new_candidate", "roster", "questions", "unreceived"])
def test_reconciliation_cannot_expand_scope_or_borrow_source_authority(tmp_path, fault):
    f = fixture(tmp_path)
    payload = response(f)
    if fault == "missing_key":
        payload.coverage.pop()
    elif fault == "extra_key":
        payload.coverage.append(payload.coverage[0].model_copy(update={"key": "unrelated"}))
    elif fault == "duplicate":
        payload.coverage.append(payload.coverage[0].model_copy(deep=True))
    elif fault == "required":
        payload.coverage[0].required = False
    elif fault == "section":
        payload.coverage[0].section = "history"
    elif fault == "candidate_scope":
        payload.coverage[0].candidate_keys = []
    elif fault == "old_proof":
        alternate = next(eid for eid in f.entries.offered_evidence_ids if eid != f.eid)
        payload.coverage[0].evidence_ids = [alternate]
    elif fault == "new_candidate":
        payload.candidates = [f.entries.candidate_inventory.candidates[0].proposal]
    elif fault == "roster":
        payload.roster_document_ids = [next(iter(f.library.documents))]
    elif fault == "questions":
        payload.questions = [f.basis.brief.open_questions[0]] if f.basis.brief.open_questions else []
        if not payload.questions:
            from test_guide_owner_question_chronology import question
            payload.questions = [question([f.eid])]
    with pytest.raises(ValueError):
        apply(f, payload, delivered=set() if fault == "unreceived" else None)


def test_an_explicit_unresolved_source_judgment_stays_a_required_gap(tmp_path):
    f = fixture(tmp_path)
    updated = apply(f, response(f, unresolved=True))
    assert all(row.proposal.required and row.proposal.status == "gap" for row in updated.coverage)
    with pytest.raises(ValueError, match="every exact required gap"):
        apply(f, EntrySourcePayload(coverage_evidence_ids=[f.eid], questions=[], research_notes=[]))


@pytest.mark.parametrize("quality,has_gap", [(False, True), (True, False)])
def test_historical_runs_and_already_resolved_inventory_do_not_add_a_call(tmp_path, quality, has_gap):
    f = fixture(tmp_path)
    if not has_gap:
        f.entries = replace(f.entries, candidate_inventory=apply(f, response(f)))
    run = SimpleNamespace(manifest={"frozen": {"guide_quality_policy": "guide_quality.v1"} if quality else {}},
        phase=lambda *args, **kwargs: pytest.fail("No source reconciliation needed"))
    assert reconcile_entry_source_coverage(run, f.basis, f.entries, depiction_key=f.depiction,
        representation_refs=f.refs) is f.entries


def test_actual_native_coverage_producer_cold_authenticates_and_replays_without_another_call(tmp_path, monkeypatch):
    source_path = _sources(tmp_path / "source")
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"native coverage reconciliation fixture")
    monkeypatch.setattr(codex, "QUALIFIED_CLI_SHA256", sha256(executable.read_bytes()).hexdigest())

    class NativeCoverageRunner(Runner):
        def __call__(self, arguments, **kwargs):
            if "exec" in arguments:
                prompt = json.loads(kwargs["input"])
                packet = json.loads(prompt["conversation"][0]["content"])
                assert prompt["enabled_actions"][-1]["name"] == "submit_entry_sources"
                originals = packet_original_records(packet)
                assert all(set(row["evidence_ids"]) <= originals.keys() for row in packet["required_coverage"])
                self.action = {"name": "submit_entry_sources", "arguments": {
                    "coverage_evidence_ids": sorted(originals), "questions": packet["prior_source_questions"],
                    "research_notes": ["The selected opening's proof resolves the earlier coverage question."],
                    "candidates": [], "roster_document_ids": [], "coverage": [{**row,
                        "status": "source_backed", "reason": "The delivered original describes the supported selected scope."}
                        for row in packet["required_coverage"]]}}
            return super().__call__(arguments, **kwargs)

    runner = NativeCoverageRunner()
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "coverage-native", max_calls=20, max_tokens=2000000)
    client = codex.CodexResearchClient(ledger, executable=executable, runner=runner, input_counter=lambda _: 100)
    config = ResearchConfiguration(publication_format="guide-v2", codex_run_max_calls=20, codex_run_max_tokens=2000000)
    run = _prepare(source_path, tmp_path / "run", client, ledger, "native-coverage-reconciliation", config, False,
        quality_contract="guide_quality.v1")
    try:
        for doc in run.library.documents:
            run.library.read(doc)
        f = inputs(run.library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
        original = f.entries.candidate_inventory.model_dump(mode="json")
        updated = reconcile_entry_source_coverage(run, f.basis, f.entries, depiction_key=f.depiction,
            representation_refs=f.refs)
        assert len(runner.dispatches) == 1
        root = _Root("coverage-run", run.directory)
        phase = _completed_phase(root, updated.phase_paths[-1])
        verify_native_producer(root, phase)
        assert phase.packet["prior_candidate_inventory"] == original
        assert all(phase.packet[key] == value for key, value in entry_source_coverage_context(
            f.basis, f.entries, depiction_key=f.depiction, representation_refs=f.refs).items())
        restored = EntrySourcePayload.model_validate(phase.artifact["payload"])
        cold = apply(f, restored, delivered=set(phase_original_records(phase)))
        assert cold == updated.candidate_inventory
        assert all(row.proposal.status == "source_backed" for row in cold.coverage)
        assert f.entries.candidate_inventory.model_dump(mode="json") == original
        assert len(runner.dispatches) == 1
    finally:
        run.sources.close()


def story_fixture(tmp_path):
    from test_guide_inventory import literal_source

    from pipeline.research.guide_stories import observe_quests
    from pipeline.research.models import Question

    raw = """{{Questbox|name=The Beacon Watch|id=551|faction=Both|start=[[Keeper Lysa]]}}
The Beacon Watch in Observed Valley asks for lamp oil to keep passing ships safe.
Keeper Lysa already tends the light to spare sailors the wreck that took her own life.
"""
    library, cap, doc, units = literal_source(tmp_path, raw, title="The Beacon Watch")
    for field in cap.fields:
        if field.text:
            library.read(doc, selection="field:" + field.id)
    reads = {row["text"]: row for row in library._records.values()}
    item = candidate(reads, "{{Questbox", name="The Beacon Watch", key="beacon-watch", kind="story",
        required=True, required_evidence_ids=[units[0]["evidence_id"]], identifiers=[{
            "kind": "quest", "value": 551, "evidence_ids": [units[0]["evidence_id"]]}],
        wiki_url="https://warcraft.wiki.gg/wiki/The_Beacon_Watch", scope={"depiction_key": "current-frame",
            "applicability": "current", "representation_refs": ["selected"],
            "evidence_ids": [units[0]["evidence_id"]], "qualification": "The offer exists; its separate editorial importance is provisional."})
    basis = basis_for(library, PageMetadata("zone-valley", "zone", "Observed Valley",
        "https://warcraft.wiki.gg/wiki/Observed_Valley"), candidates=[item], depiction="current-frame", representation="selected")
    quests = tuple(observe_quests(library, set(library._records)))
    assert len(quests) == 1 and not quests[0].entry_gaps
    decisions = StoryDecisionPayload(groups=[{"key": "beacon-duty", "identity_anchor_quest_key": quests[0].key,
        "member_quest_keys": [quests[0].key], "disposition": "supporting", "entries": [], "joins": [], "gaps": [],
        "significance_reason": "The duty explains the landmark without developing a distinct major story.",
        "evidence_ids": [units[0]["evidence_id"]]}], omissions=[], pair_decisions=[], source_gaps=[], research_notes=[])
    entries = replace(entries_for(basis), candidate_inventory=basis.inventory, quests=quests, story_decisions=decisions)
    candidate_id = basis.inventory.candidates[0].id
    question = Question(key="beacon-invitation-map", question="Where can the required beacon invitation begin?",
        affected_keys=[candidate_id], material=True, evidence_ids=[units[0]["evidence_id"]], status="open",
        next_discriminating_source_or_null="The exact initial contact location.", resolution_or_null=None)
    return SimpleNamespace(basis=basis, entries=entries, library=library, refs=("selected",), depiction="current-frame",
        eid=units[0]["evidence_id"], candidate_id=candidate_id, question=question)


def story_response(f, *, keep_required=False, resolve=True):
    context = entry_source_coverage_context(f.basis, f.entries, depiction_key=f.depiction,
        representation_refs=f.refs, prior_selection_questions=[f.question])
    item = context["story_requiredness_inputs"][0]
    reason = "The supported personal history belongs with the beacon; no separate story-card obligation remains."
    questions = [f.question.model_copy(deep=True)]
    resolutions = []
    if resolve:
        resolutions = [{"question_key": f.question.key, "candidate_id": f.candidate_id,
            "story_group_key": item["story_group_key"], "disposition": "editorial_requirement_withdrawn",
            "evidence_ids": item["evidence_ids"], "reason": reason}]
        questions = [f.question.model_copy(update={"status": "resolved", "next_discriminating_source_or_null": None,
            "evidence_ids": list(dict.fromkeys([*f.question.evidence_ids, *item["evidence_ids"]])),
            "resolution_or_null": context["question_relevance_inputs"][0]["resolution_prefix"] + reason}, deep=True)]
    return EntrySourceReconciliationPayloadV2(coverage_evidence_ids=item["evidence_ids"], questions=questions,
        research_notes=[], coverage=[], story_requiredness=[{"candidate_id": f.candidate_id,
            "candidate_key": item["candidate_key"], "prior_required": True, "required": keep_required,
            "story_group_key": item["story_group_key"], "evidence_ids": item["evidence_ids"], "reason": reason}],
        question_relevance_resolutions=resolutions)


def apply_story(f, payload):
    return apply_entry_source_reconciliation(f.basis, f.entries, payload, library=f.library,
        delivered_evidence_ids=f.entries.offered_evidence_ids, depiction_key=f.depiction,
        representation_refs=f.refs, prior_selection_questions=[f.question])


def test_story_owner_return_preserves_facts_and_honestly_closes_only_obsolete_map_demand(tmp_path):
    f = story_fixture(tmp_path)
    before = f.entries.candidate_inventory.model_dump(mode="json")
    scope = entry_source_reconciliation_scope(f.entries, prior_selection_questions=[f.question])
    assert scope == {"coverage_keys": [], "story_requiredness_keys": [f.candidate_id],
        "question_relevance_keys": [f.question.key]}
    updated = apply_story(f, story_response(f))
    assert not updated.candidate_inventory.candidates[0].proposal.required
    assert updated.source_questions[0].material
    assert updated.source_questions[0].question == f.question.question
    assert "exact starting location remains unknown" in updated.source_questions[0].resolution_or_null
    assert f.question.status == "open" and f.entries.candidate_inventory.model_dump(mode="json") == before
    before["candidates"][0]["proposal"]["required"] = False
    assert updated.candidate_inventory.model_dump(mode="json") == before
    assert updated.story_decisions == f.entries.story_decisions and not updated.story_cards


@pytest.mark.parametrize("fault", ["unproved", "wrong_candidate", "wrong_group", "retain_but_resolve", "changed_question",
    "invented_coordinate", "mixed_question", "candidate_fact", "cast_kind", "major_story"])
def test_story_return_cannot_retire_factual_or_other_functional_authority(tmp_path, fault):
    f = story_fixture(tmp_path)
    payload = story_response(f)
    if fault == "unproved":
        payload.story_requiredness[0].evidence_ids = [next(eid for eid in f.entries.offered_evidence_ids if eid != f.eid)]
    elif fault == "wrong_candidate":
        payload.story_requiredness[0].candidate_id = "unknown-candidate"
    elif fault == "wrong_group":
        payload.story_requiredness[0].story_group_key = "unrelated-group"
    elif fault == "retain_but_resolve":
        payload.story_requiredness[0].required = True
    elif fault == "changed_question":
        payload.questions[0].material = False
    elif fault == "invented_coordinate":
        payload.questions[0].resolution_or_null = "The keeper stands at 12, 34."
    elif fault == "mixed_question":
        f.question = f.question.model_copy(update={"affected_keys": [f.candidate_id, "required-child-navigation"]})
    elif fault == "candidate_fact":
        payload.candidates = [f.entries.candidate_inventory.candidates[0].proposal.model_copy(update={"local_relation": "An invented history."})]
    elif fault == "cast_kind":
        inventory = f.entries.candidate_inventory.model_copy(deep=True)
        inventory.candidates[0].proposal.kind = "character"
        f.entries = replace(f.entries, candidate_inventory=inventory)
    else:
        decisions = f.entries.story_decisions.model_copy(deep=True)
        decisions.groups[0].disposition = "major"
        f.entries = replace(f.entries, story_decisions=decisions)
    with pytest.raises(ValueError):
        apply_story(f, payload)


def test_source_owner_can_keep_the_story_required_without_answering_its_map_question(tmp_path):
    f = story_fixture(tmp_path)
    updated = apply_story(f, story_response(f, keep_required=True, resolve=False))
    assert updated.candidate_inventory.candidates[0].proposal.required
    assert updated.source_questions[0] == f.question and f.question.status == "open"


def test_context_projection_keeps_full_replay_inventory_without_forwarding_unrelated_quest_structs(tmp_path):
    f = story_fixture(tmp_path)
    context = entry_source_coverage_context(f.basis, f.entries, depiction_key=f.depiction,
        representation_refs=f.refs, prior_selection_questions=[f.question])
    assert context["prior_candidate_inventory"] == f.entries.candidate_inventory.model_dump(mode="json")
    assert context["quest_observations"] == []  # No principal entry was selected.
    assert entry_source_coverage_evidence(context) <= f.entries.offered_evidence_ids
    assert context["entry_source_coverage_reconciliation"]["schema_version"] == "entry_source_coverage_reconciliation.v2"
    legacy = EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[])
    assert "story_requiredness" not in legacy.model_dump(mode="json")
    old = entry_source_coverage_context(f.basis, f.entries, depiction_key=f.depiction,
        representation_refs=f.refs, prior_selection_questions=[f.question], reconcile_editorial=False)
    assert old["entry_source_coverage_reconciliation"]["schema_version"] == "entry_source_coverage_reconciliation.v1"
    assert "story_requiredness_inputs" not in old


def test_duplicate_numeric_quest_identity_in_one_group_cannot_retire_a_requirement(tmp_path):
    f = story_fixture(tmp_path)
    payload = story_response(f)
    original = f.entries.quests[0]
    other = original.model_copy(update={"key": "quest-551-other-source", "document_id": "other-source",
        "wiki_url": "https://warcraft.wiki.gg/wiki/Another_Observed_Offer"}, deep=True)
    inventory = f.entries.candidate_inventory.model_copy(deep=True)
    inventory.candidates[0].observed_wiki_url = None
    inventory.candidates[0].proposal.wiki_url = None
    decisions = f.entries.story_decisions.model_copy(deep=True)
    decisions.groups[0].member_quest_keys.append(other.key)
    f.entries = replace(f.entries, quests=(*f.entries.quests, other), candidate_inventory=inventory, story_decisions=decisions)
    assert not original.entry_gaps and not other.entry_gaps
    assert entry_source_reconciliation_scope(f.entries)["story_requiredness_keys"] == []
    with pytest.raises(ValueError, match="exact provisional story"):
        apply_story(f, payload)


def test_exact_observed_url_precedes_a_different_offer_with_the_same_number(tmp_path):
    f = story_fixture(tmp_path)
    other = f.entries.quests[0].model_copy(update={"key": "quest-551-other-source", "document_id": "other-source",
        "wiki_url": "https://warcraft.wiki.gg/wiki/Another_Observed_Offer"}, deep=True)
    decisions = f.entries.story_decisions.model_copy(deep=True)
    decisions.groups[0].member_quest_keys.append(other.key)
    f.entries = replace(f.entries, quests=(*f.entries.quests, other), story_decisions=decisions)
    assert entry_source_reconciliation_scope(f.entries)["story_requiredness_keys"] == [f.candidate_id]


def test_other_selected_principal_dependency_keeps_the_question_even_when_its_separate_card_is_retired(tmp_path):
    from pipeline.research.guide_stories import StoryEntry

    f = story_fixture(tmp_path)
    invalid_resolution = story_response(f)
    old_quest = f.entries.quests[0]
    other = old_quest.model_copy(update={"key": "quest-552", "quest_id": 552,
        "wiki_url": "https://warcraft.wiki.gg/wiki/The_Other_Story"}, deep=True)
    entry = StoryEntry(route_key="other-opening", quest_key=other.key, kind="principal", faction="shared",
        principal_evidence_ids=[f.eid], reason="A separately selected major story.", title="The Other Story",
        call_to_action="Aid the wardens.", safe_surface_evidence_ids=[f.eid], prerequisite_dispositions=[{
            "target_url": old_quest.wiki_url, "disposition": "mandatory", "story_relation": "external",
            "evidence_ids": [f.eid], "reason": "The existing qualified route depends on the earlier offer."}])
    decisions = f.entries.story_decisions.model_copy(deep=True)
    decisions.groups.append(decisions.groups[0].model_copy(update={"key": "other-story", "disposition": "major",
        "identity_anchor_quest_key": other.key, "member_quest_keys": [other.key], "entries": [entry]}, deep=True))
    f.entries = replace(f.entries, quests=(*f.entries.quests, other), story_decisions=decisions)
    scope = entry_source_reconciliation_scope(f.entries, prior_selection_questions=[f.question])
    assert scope["story_requiredness_keys"] == [f.candidate_id]
    assert scope["question_relevance_keys"] == []
    with pytest.raises(ValueError, match="unrelated or mixed"):
        apply_story(f, invalid_resolution)
    updated = apply_story(f, story_response(f, resolve=False))
    assert not updated.candidate_inventory.candidates[0].proposal.required
    assert updated.source_questions[0].status == "open" and updated.source_questions[0].material
