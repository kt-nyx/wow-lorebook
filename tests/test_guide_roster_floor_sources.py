"""Independent roster questions can read originals before the floor is frozen."""

from types import SimpleNamespace

import pytest
from test_guide_cast import setup
from test_guide_research import boundary

from pipeline.research.guide_cast import CastResearchPayload
from pipeline.research.guide_entries import (
    EntrySourcePayload,
    RosterFloorPayload,
    SelectionProposal,
    finalize_selection,
    research_guide_entries,
)
from pipeline.research.guide_models import GuideCandidateInventory, GuideResearchPayload
from pipeline.research.guide_research import GuideBasis, select_guide_sources
from pipeline.research.models import BoundaryCheckPayload, Question
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import _offered


@pytest.mark.parametrize("resolved", [True, False])
@pytest.mark.parametrize("remaining", [96, 13])
def test_source_enabled_floor_continues_original_within_existing_allowance_and_retains_any_open_question(tmp_path, resolved, remaining):
    _, options = setup(tmp_path, 1)
    library = options["library"]
    complete = library.record(next(iter(options["offered_evidence_ids"])))
    partial = library.read(complete["document_id"], selection=complete["block_id"], max_chars=24)["units"][0]
    eid = partial["evidence_id"]
    metadata = PageMetadata("instance-citadel", "instance", "Observed Citadel", "https://warcraft.wiki.gg/wiki/Observed_Citadel",
        parent_zone_id="zone-citadel")
    research = GuideResearchPayload(brief=options["brief"], candidates=[], coverage=[])
    basis = GuideBasis(metadata, options["brief"], BoundaryCheckPayload.model_validate(boundary(eid)),
        GuideCandidateInventory(subject_page_id=metadata.id, depiction_key="opening", candidates=[], coverage=[]),
        research, frozenset([eid]), frozenset([partial["document_id"]]),
        select_guide_sources(library, offered_evidence_ids=[eid], required_evidence_ids=[eid]), (), (), True)
    question = Question(key="current-roster-context", question="Does the rest of the original confirm the current actor's context?",
        affected_keys=[metadata.id], material=True, status="open", evidence_ids=[eid], resolution_or_null=None,
        next_discriminating_source_or_null="Continue the already offered current-incarnation account.")
    calls = []
    final_question = None

    def phase(page, name, role, model, _instruction, packet, **kwargs):
        nonlocal final_question
        calls.append(name)
        delivered = _offered(packet)[0]
        if name == "guide-entry-sources":
            value = EntrySourcePayload(coverage_evidence_ids=[eid], questions=[], research_notes=[],
                roster_document_ids=[partial["document_id"]])
        elif name == "guide-roster-floor":
            assert kwargs["source_tools"] is True
            assert kwargs["terminal_invalid_limit"] == 4
            assert kwargs["max_turns"] == min(24, remaining - 6)
            assert role == page + "-research"
            assert "candidate_inventory" not in packet and "independent_cast" not in packet
            proof = [eid]
            if resolved:
                continuation = library.read(partial["document_id"], selection=partial["block_id"], start=partial["end"], max_chars=6000)
                new_ids = {unit["evidence_id"] for unit in continuation["units"]}
                assert new_ids and not new_ids & delivered
                delivered |= new_ids
                proof += sorted(new_ids)
                final_question = question.model_copy(update=dict(status="resolved", evidence_ids=proof,
                    resolution_or_null="The continued original identifies the current guardian in the citadel."))
            else:
                final_question = question
            value = RosterFloorPayload(rows=[dict(observed_name="Guard 1", classification="participant", evidence_ids=[eid],
                classification_evidence_ids=proof, reason="An ordinary current guardian is observed.")], inspected_evidence_ids=[eid],
                source_coverage_evidence_ids=proof, questions=[final_question])
        else:
            assert name == "guide-cast-research"
            assert "terminal_invalid_limit" not in kwargs
            row = packet["independent_roster_rows"][0]
            value = CastResearchPayload(rows=[{**row, "actor_keys": [], "reason": "An ordinary guard with no independent story role."}],
                actors=[], source_coverage_evidence_ids=[eid], source_gaps=[])
        kwargs["semantic_validator"](value, delivered)
        return SimpleNamespace(payload=value, offered=delivered, artifact_path=None)

    run = SimpleNamespace(library=library, directory=tmp_path / "run", config=SimpleNamespace(editorial_input_target=40000,
        targeted_research_turns=24), remaining_before_phase=lambda *_: remaining, phase=phase)
    entries = research_guide_entries(run, basis, depiction_key="opening", representation_refs=["retail-citadel"])
    assert calls == ["guide-entry-sources", "guide-roster-floor", "guide-cast-research"]
    assert entries.source_questions == (final_question,)
    proposal = SelectionProposal(landmarks=[], characters=[], questions=list(entries.source_questions), coverage=[dict(
        section="characters", complete=True, evidence_ids=[eid], reason="The inspected ordinary row is explicitly accounted for.")])
    selection = finalize_selection(proposal, basis=basis, entries=entries, library=library)
    assert selection.inventory_complete is resolved
    if not resolved:
        assert question.question in selection.inventory_gaps
