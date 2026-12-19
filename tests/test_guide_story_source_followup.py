"""Question-focused acquisition keeps frozen continuity without laundering proof."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_entries import basis_for
from test_guide_research import boundary
from test_guide_stories import payload_for, quest_library

from pipeline.research.capture_library import CaptureLibrary
from pipeline.research.captures import CaptureStore, SourceIdentity, SourceView
from pipeline.research.guide_entries import (
    EntrySourcePayload,
    research_guide_entries,
    story_source_followup_packet,
)
from pipeline.research.guide_models import FinalizedCandidate, GuideCandidate, ResearchCoverage
from pipeline.research.guide_stories import StoryDecisionPayload, observe_quests
from pipeline.research.models import BoundaryCheckPayload, Question
from pipeline.research.normalization import normalize_wikitext
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json, digest
from pipeline.research.stage import _offered
from pipeline.research.wire import expand_source_records


def setup(tmp_path):
    library, offered = quest_library(tmp_path, [
        dict(id=101, title="The Local Appeal", side="Both", previous="None"),
        dict(id=202, title="A Separate Concern", side="Both", previous="None"),
    ])
    quests = observe_quests(library, offered)
    local = quests[0].field_evidence["description"][0]
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    basis = replace(basis, boundary=BoundaryCheckPayload.model_validate(boundary(local)))
    question = Question(key="local-start", question="Is this the local independent start?", affected_keys=[quests[0].key],
        material=True, status="open", evidence_ids=[local], next_discriminating_source_or_null="The earlier original offer",
        resolution_or_null=None)
    decision = StoryDecisionPayload.model_validate(payload_for(quests, members=[quests[0].key]))
    decision.source_gaps = [question]
    return library, set(offered), quests, basis, question, decision


def test_followup_scopes_available_originals_even_when_optional_packing_has_room(tmp_path):
    library, offered, quests, basis, question, decision = setup(tmp_path)
    before = deepcopy((decision.model_dump(), basis.inventory.model_dump()))
    body = dict(subject=dict(id=basis.metadata.id), depiction_key="standing", representation_refs=["requested-zone-grove"],
                independent_boundary=basis.boundary.model_dump(mode="json"),
                irrelevant_originals="Do not copy the grouping packet wholesale")
    focused = story_source_followup_packet(library=library, body=body, decisions=decision, quests=quests,
        inventory=basis.inventory, questions=[question], offered_evidence_ids=offered, max_chars=10_000_000)
    rows = expand_source_records(focused["source_records"])
    delivered = {row["evidence_id"] for row in rows}
    assert set(quests[0].evidence_ids) <= delivered
    assert not set(quests[1].evidence_ids) & delivered
    assert focused["prior_source_questions"] == [question.model_dump(mode="json")]
    assert [quest["key"] for quest in focused["quest_observations"]] == [quests[0].key]
    assert "irrelevant_originals" not in focused and "candidate_inventory" not in focused
    assert focused["frozen_story_decisions_sha256"] == digest(decision.model_dump(mode="json"))
    assert focused["frozen_candidate_inventory_sha256"] == digest(basis.inventory.model_dump(mode="json"))
    assert before == (decision.model_dump(), basis.inventory.model_dump())
    with pytest.raises(ValueError, match="unread original"):
        story_source_followup_packet(library=library, body=body, decisions=decision, quests=quests,
            inventory=basis.inventory, questions=[question], offered_evidence_ids=set(), max_chars=1000)


def test_followup_retains_prior_resolved_question_and_its_original_proof(tmp_path):
    library, offered, quests, basis, question, decision = setup(tmp_path)
    retained = question.model_copy(update=dict(key="earlier-answer", status="resolved", evidence_ids=quests[1].evidence_ids,
                                              resolution_or_null="The earlier original settles this question."))
    focused = story_source_followup_packet(library=library, body={}, decisions=decision, quests=quests,
        inventory=basis.inventory, questions=[retained, question], offered_evidence_ids=offered, max_chars=1)
    assert focused["prior_source_questions"] == [retained.model_dump(mode="json"), question.model_dump(mode="json")]
    assert set(retained.evidence_ids) <= _offered(focused)[0]


@pytest.mark.parametrize("target", ["shared-main", "local-appeal", "story-local-appeal"])
def test_followup_resolves_route_and_frozen_candidate_targets_to_their_original_quest_group(tmp_path, target):
    library, offered, quests, basis, question, decision = setup(tmp_path)
    identity = quests[0].field_evidence["id"]
    candidate = GuideCandidate(key="local-appeal", kind="story", observed_name=quests[0].title,
        identity_evidence_ids=identity, type_description="Regional appeal", type_evidence_ids=identity,
        local_relation="An appeal in the grove", local_relation_evidence_ids=identity,
        scope=dict(depiction_key="standing", representation_refs=["requested-zone-grove"], applicability="current",
            evidence_ids=identity, qualification=None), identifiers=[dict(kind="quest", value=101, evidence_ids=identity)])
    inventory = basis.inventory.model_copy(update={"candidates": [FinalizedCandidate(id="story-local-appeal",
        identity_key=quests[0].wiki_url, proposal=candidate, observed_wiki_url=quests[0].wiki_url, source_evidence=[])]})
    # The question's own proof does not incidentally carry the relevant group.
    question = question.model_copy(update={"affected_keys": [target], "evidence_ids": []})
    decision.source_gaps = [question]
    focused = story_source_followup_packet(library=library, body={}, decisions=decision, quests=quests,
        inventory=inventory, questions=[question], offered_evidence_ids=offered, max_chars=10_000_000)
    assert [group["key"] for group in focused["provisional_story_decisions"]["groups"]] == [decision.groups[0].key]
    assert [item["key"] for item in focused["quest_observations"]] == [quests[0].key]
    assert set(quests[0].evidence_ids) <= _offered(focused)[0]
    assert not set(quests[1].evidence_ids) & _offered(focused)[0]


def test_focused_followup_keeps_relevant_read_offer_and_notes_but_not_cached_or_unrelated_prose(tmp_path):
    store, caps = CaptureStore(tmp_path / "objects"), []
    for index in range(2):
        raw = (f"{{{{Questbox|id={101 + index}|name=Local Appeal {index}|start=[[Warden Lysa]]|previous=None|description=The local appeal.}}}}\n"
               "==Objectives==\nSpeak to the warden.\n==Description==\nThe flood threatens the records.\n"
               "==Notes==\nThe appeal is independent of the messenger.\n"
               "\nUNREAD: a later cached account.\n==Trivia==\nPublication trivia.\n")
        cap = normalize_wikitext(raw, identity=SourceIdentity(wiki_id="warcraft-en", page_id=80 + index,
            revision_id=90 + index, canonical_title=f"Local Appeal {index}",
            canonical_url=f"https://warcraft.wiki.gg/wiki/Local_Appeal_{index}"), raw_object_hash=store.put_raw(raw.encode()))
        store.put_capture(cap)
        caps.append(cap)
    library = CaptureLibrary(store, SourceView(capture_digests=tuple(cap.digest for cap in caps)))
    offered, expected, excluded = set(), set(), set()
    for doc, cap in library._captures.items():
        for field in cap.fields:
            if field.text:
                offered.update(unit["evidence_id"] for unit in library.read(doc, selection=f"field:{field.id}")["units"])
        for block in cap.blocks:
            ids = {unit["evidence_id"] for unit in library.read(doc, selection=block.id)["units"]}
            if "UNREAD:" not in block.text:
                offered.update(ids)
            if doc != next(iter(library.documents)) or "UNREAD:" in block.text or "trivia" in block.text.casefold():
                excluded.update(ids)
            elif any(text in block.text for text in ("Speak to the warden", "The flood threatens", "The appeal is independent")):
                expected.update(ids)
    quests = observe_quests(library, offered)
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    decision = StoryDecisionPayload.model_validate(payload_for(quests, members=[quests[0].key]))
    question = Question(key="local-start", question="Is the appeal independent?", affected_keys=[quests[0].key],
        material=True, status="open", evidence_ids=[], next_discriminating_source_or_null="The original local offer", resolution_or_null=None)
    decision.source_gaps = [question]
    focused = story_source_followup_packet(library=library, body={}, decisions=decision, quests=quests,
        inventory=basis.inventory, questions=[question], offered_evidence_ids=offered, max_chars=1)
    rows = expand_source_records(focused["source_records"])
    delivered = {row["evidence_id"] for row in rows}
    assert expected and expected <= delivered
    assert not excluded & delivered
    assert "The appeal is independent of the messenger." in "\n".join(row["text"] for row in rows)


def test_actual_followup_validates_only_new_claims_against_current_delivered_originals(tmp_path):
    library, offered, quests, basis, question, decision = setup(tmp_path)
    hidden = quests[1].field_evidence["description"][0]
    previous = EntrySourcePayload(coverage_evidence_ids=[hidden], questions=[], research_notes=[], coverage=[ResearchCoverage(
        key="earlier-coverage", section="landmarks", status="source_backed", candidate_keys=[], evidence_ids=[hidden],
        reason="Previously verified source coverage retained by the host", required=True)])
    before = deepcopy(previous.model_dump())
    calls = []

    class FollowupObserved(Exception):
        pass

    def phase(_page, name, _role, _model, _instruction, packet, **kwargs):
        calls.append(name)
        if name == "guide-entry-sources":
            return SimpleNamespace(payload=previous, offered=offered, artifact_path=None)
        if name == "guide-major-stories":
            return SimpleNamespace(payload=decision, offered=_offered(packet)[0], artifact_path=None)
        assert name == "guide-story-sources"
        delivered = _offered(packet)[0]
        assert hidden not in delivered
        good = EntrySourcePayload(coverage_evidence_ids=[], questions=[question], research_notes=[])
        # Unchanged earlier coverage can still be checked from frozen host proof.
        kwargs["semantic_validator"](good, delivered)
        new_coverage = good.model_copy(update={"coverage": [previous.coverage[0].model_copy(update={"key": "new-claim"})]})
        resolution = good.model_copy(update={"questions": [question.model_copy(update=dict(status="resolved",
            evidence_ids=[*question.evidence_ids, hidden], resolution_or_null="An unoffered earlier record was reused."))]})
        new_candidate = good.model_copy(update={"candidates": [GuideCandidate(key="new-place", kind="landmark",
            observed_name="New Place", identity_evidence_ids=[hidden], type_description="Town", type_evidence_ids=[hidden],
            local_relation="In The Grove", local_relation_evidence_ids=[hidden], scope=dict(depiction_key="standing",
                representation_refs=["requested-zone-grove"], applicability="current", evidence_ids=[hidden], qualification=None))]})
        for value in (new_coverage, resolution, new_candidate):
            with pytest.raises(ValueError, match="not delivered to this followup"):
                kwargs["semantic_validator"](value, delivered)
        assert previous.model_dump() == before
        raise FollowupObserved

    run = SimpleNamespace(library=library, config=SimpleNamespace(editorial_input_target=10_000_000, targeted_research_turns=2),
        directory=tmp_path / "run", remaining_before_phase=lambda *_: 96, phase=phase,
        save=lambda path, value: atomic_json(tmp_path / "run" / path, value))
    with pytest.raises(FollowupObserved):
        research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"])
    assert calls == ["guide-entry-sources", "guide-major-stories", "guide-story-sources"]
