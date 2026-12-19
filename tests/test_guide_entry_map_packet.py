"""Coordinate research gets principal-entry originals without the full survey."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_entries import basis_for
from test_guide_maps import observation, qualified_catalog
from test_guide_research import boundary
from test_guide_stories import payload_for, quest_library
from test_research_packets import Reader, record

from pipeline.research.guide_entries import (
    EntryMapPayload,
    EntrySourcePayload,
    entry_map_source_packet,
    research_guide_entries,
    story_source_followup_packet,
)
from pipeline.research.guide_models import GuideCandidateInventory
from pipeline.research.guide_quest_fields import project_quest_fields
from pipeline.research.guide_stories import EntryPrerequisite, StoryDecisionPayload, observe_quests
from pipeline.research.models import BoundaryCheckPayload, Question
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import atomic_json
from pipeline.research.stage import _offered
from pipeline.research.wire import expand_source_records


def setup(tmp_path):
    library, offered = quest_library(tmp_path, [
        dict(id=101, title="The Local Appeal", side="Both", previous="None"),
        dict(id=202, title="The Other Concern", side="Both", previous="None"),
    ])
    quests = observe_quests(library, offered)
    decisions = StoryDecisionPayload.model_validate(payload_for(quests, members=[quests[0].key]))
    principals = {"story-local-shared-main": decisions.groups[0].entries[0]}
    return library, set(offered), quests, decisions, principals


def test_map_packet_retains_routes_prerequisite_and_all_question_proofs_without_optional_refill(tmp_path):
    library, offered, quests, decisions, principals = setup(tmp_path)
    question_proof = quests[1].field_evidence["description"]
    questions = [Question(key="earlier-answer", question="Was the earlier source checked?", affected_keys=["earlier-target"],
        material=True, status="resolved", evidence_ids=question_proof,
        next_discriminating_source_or_null=None, resolution_or_null="The original confirms the earlier disposition.")]
    principals[next(iter(principals))].prerequisite_dispositions = [EntryPrerequisite(target_url=quests[1].wiki_url,
        disposition="nonblocking", evidence_ids=quests[1].field_evidence["previous"], reason="The original requirement is nonblocking.")]
    body = dict(subject=dict(id="zone-grove", name="The Grove"), depiction_key="standing", representation_refs=["requested-zone-grove"],
        independent_boundary=boundary(quests[0].field_evidence["description"][0]),
        quest_field_projection=dict(artifact_path="projection.json", artifact_digest="a" * 64, diagnostics=[]))
    before = deepcopy((decisions.model_dump(), [quest.model_dump() for quest in quests], questions[0].model_dump(), body))
    packet = entry_map_source_packet(library=library, body=body, principals=principals, quests=quests, questions=questions,
        offered_evidence_ids=offered, projection_lineage=[], qualified_map_candidates=qualified_catalog().rows,
        catalog_build=qualified_catalog().build, max_chars=10_000_000)
    delivered = _offered(packet)[0]
    assert set(quests[0].evidence_ids) <= delivered
    assert set(question_proof + quests[1].field_evidence["previous"]) <= delivered
    assert not set(quests[1].field_evidence["start"]) & delivered
    assert packet["prior_source_questions"] == [question.model_dump(mode="json") for question in questions]
    assert packet["quest_observations"] == [quests[0].model_dump(mode="json")]
    assert packet["principal_routes"] == [{"key": key, "entry": entry.model_dump(mode="json")} for key, entry in principals.items()]
    assert packet["quest_field_projection"] == body["quest_field_projection"]
    assert packet["qualified_map_candidates"] == qualified_catalog().rows
    assert before == (decisions.model_dump(), [quest.model_dump() for quest in quests], questions[0].model_dump(), body)
    with pytest.raises(ValueError, match="unread original"):
        entry_map_source_packet(library=library, body=body, principals=principals, quests=quests, questions=questions,
            offered_evidence_ids=set(), projection_lineage=[], qualified_map_candidates=[], catalog_build="fixture", max_chars=1)


def test_map_packet_retains_only_relevant_projected_fields_and_their_original_lineage(tmp_path):
    library, _, _, _, _ = setup(tmp_path)
    raw = {unit["evidence_id"] for doc in library.documents for unit in library.read(doc)["units"]}
    projected = project_quest_fields(library, raw)
    offered = raw | set(projected.additional_evidence_ids)
    quests = observe_quests(library, offered)
    decisions = StoryDecisionPayload.model_validate(payload_for(quests, members=[quests[0].key]))
    principals = {"story-local-shared-main": decisions.groups[0].entries[0]}
    packet = entry_map_source_packet(library=library, body={}, principals=principals, quests=quests, questions=[],
        offered_evidence_ids=offered, projection_lineage=projected.lineage, qualified_map_candidates=[], catalog_build="fixture", max_chars=1)
    relevant = [item for item in projected.lineage if item["document_id"] == quests[0].document_id]
    assert relevant and packet["quest_field_lineage"] == relevant
    assert {item["original_evidence_id"] for item in relevant} <= _offered(packet)[0]
    assert {item["field_evidence_id"] for item in relevant} <= _offered(packet)[0]
    assert not {item["original_evidence_id"] for item in projected.lineage if item not in relevant} & _offered(packet)[0]


def test_actual_map_phase_cannot_borrow_undelivered_old_coordinates_and_keeps_host_quest_decisions(tmp_path):
    library, offered, quests, decisions, _ = setup(tmp_path)
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    basis = replace(basis, boundary=BoundaryCheckPayload.model_validate(boundary(quests[0].giver_evidence_ids[0])))
    before = deepcopy(decisions.model_dump())
    calls = []

    def phase(_page, name, _role, _model, _instruction, packet, **kwargs):
        calls.append(name)
        if name == "guide-entry-sources":
            payload = EntrySourcePayload(coverage_evidence_ids=[], questions=[], research_notes=[])
        elif name == "guide-major-stories":
            payload = decisions
        else:
            assert name == "guide-entry-maps"
            ids = _offered(packet)[0]
            old_coordinate = quests[1].giver_evidence_ids[0]
            assert old_coordinate not in ids
            coordinates = observation(quests[0])
            coordinates.coordinate_evidence_id = old_coordinate
            route = packet["principal_routes"][0]["key"]
            payload = EntryMapPayload.model_validate(dict(entries=[dict(route_key=route,
                coordinates=coordinates.model_dump(mode="json"), external_coordinate_id=None)], questions=[]))
            with pytest.raises(ValueError, match="not actually offered"):
                kwargs["semantic_validator"](payload, ids)
            payload.entries[0].coordinates = observation(quests[0])
            assert kwargs["semantic_validator"](payload, ids)[route].status == "resolved"
        return SimpleNamespace(payload=payload, offered=offered if name == "guide-entry-sources" else _offered(packet)[0], artifact_path=None)

    run = SimpleNamespace(library=library, config=SimpleNamespace(editorial_input_target=10_000_000, targeted_research_turns=16),
        directory=tmp_path / "run", remaining_before_phase=lambda *_: 96, phase=phase,
        save=lambda path, value: atomic_json(tmp_path / "run" / path, value))
    result = research_guide_entries(run, basis, depiction_key="standing", representation_refs=["requested-zone-grove"], map_catalog=qualified_catalog())
    assert calls == ["guide-entry-sources", "guide-major-stories", "guide-entry-maps"]
    assert [quest.key for quest in result.quests] == [quest.key for quest in quests]
    assert result.story_decisions.model_dump() == before
    assert all(item.status == "resolved" for item in result.map_resolutions.values())


@pytest.mark.parametrize("phase", ["map", "story"])
def test_focused_packet_keeps_only_offered_attached_context_chain_with_its_original_citable_status(phase):
    passage = record("ev-cited", context_handles=["ctx-attribution", "ctx-unread"])
    note_text = "This is a vision account rather than an eyewitness report. " * 12
    note = record("ev-note", block_index=None, context_handle="ctx-attribution", context_handles=["ctx-exception"],
        text=note_text, end=len(note_text))
    qualification = record("ev-qualification", block_index=None, context_handle="ctx-exception", context_handles=[],
        pointer_status="context_only", pointer=None, text="The report's timing remains uncertain.")
    unrelated = record("ev-unrelated", context_handle="ctx-other", context_handles=[])
    unread = record("ev-unread", context_handle="ctx-unread", context_handles=[])
    library = Reader(passage, note, qualification, unrelated, unread)
    before = deepcopy(library.records)
    offered = {"ev-cited", "ev-note", "ev-qualification", "ev-unrelated"}
    body = {"independent_boundary": {"entry_basis_evidence_ids": ["ev-cited"]}}
    if phase == "map":
        packet = entry_map_source_packet(library=library, body=body, principals={}, quests=[], questions=[],
            offered_evidence_ids=offered, projection_lineage=[], qualified_map_candidates=[], catalog_build="fixture", max_chars=100000)
    else:
        decisions = StoryDecisionPayload(groups=[], omissions=[], pair_decisions=[], source_gaps=[])
        inventory = GuideCandidateInventory(subject_page_id="zone-grove", depiction_key="standing", candidates=[], coverage=[])
        packet = story_source_followup_packet(library=library, body=body, decisions=decisions, quests=[], inventory=inventory,
            questions=[], offered_evidence_ids=offered, max_chars=100000)
    delivered = {row["evidence_id"]: row for row in expand_source_records(packet["source_records"])}
    # The existing wire format omits physical pointers; their original backing
    # and citable status stay intact in the reader and delivered metadata.
    assert delivered == {row["evidence_id"]: {key: value for key, value in row.items() if key != "pointer"}
                         for row in (passage, note, qualification)}
    assert len(delivered["ev-note"]["text"]) > 240
    assert delivered["ev-qualification"]["pointer_status"] == "context_only" and delivered["ev-qualification"].get("pointer") is None
    assert library.records == before
