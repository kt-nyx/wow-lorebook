"""Retained provider proof is readable through the normal role ACL, not a grant."""
from copy import copy
from types import SimpleNamespace

import httpx
import pytest
from test_guide_correction_inputs import retained_proof_fixture
from test_guide_entries import basis_for
from test_guide_stories import payload_for

from pipeline.research.guide_coordinates import LiveWowheadNPCClient
from pipeline.research.guide_correction_contracts import GuideCorrectionMutation
from pipeline.research.guide_correction_inputs import (
    restore_parent_inputs,
    retained_entry_offer_reread_leads,
)
from pipeline.research.guide_entries import story_source_followup_packet
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_stories import StoryDecisionPayload, story_family_id
from pipeline.research.models import Question
from pipeline.research.packets import referenced_evidence
from pipeline.research.projection import PageMetadata
from pipeline.research.stage import _offered


def scoped_fixture(tmp_path, *, flaw=None):
    old, child, inputs, archive, action, args, quest, variant, delivered, calls = retained_proof_fixture(tmp_path, flaw=flaw)
    restore_parent_inputs(child, inputs)
    initial = set(action.offered_evidence_ids)
    prior_quest = quest.model_copy(update={"offer_variants": []})
    decisions = StoryDecisionPayload.model_validate(payload_for([prior_quest]))
    group, = decisions.groups
    entry, = group.entries
    entry.kind, entry.giver_name = "unresolved", variant.giver_name
    page = "zone-fixture"
    route = story_family_id(page, prior_quest) + "-" + entry.route_key
    request = SimpleNamespace(owner="entries", kind="missing_entry", page_id=page,
        affected_keys=(group.key, entry.route_key, prior_quest.key, route),
        allowed_mutations=(GuideCorrectionMutation(target_key=group.key, field_name="entries"),
                           GuideCorrectionMutation(target_key=route, field_name="map_resolutions")))
    inputs.entries = SimpleNamespace(story_decisions=decisions, quests=(prior_quest,))
    original_reader = copy(child.library)
    original_reader._records = {eid: child.library._records[eid] for eid in initial}
    basis = basis_for(original_reader, PageMetadata(page, "zone", "Western Plaguelands",
        "https://warcraft.wiki.gg/wiki/Western_Plaguelands"))
    question = Question(key="entry-eligibility", question="Who can receive this original introductory offer?",
        affected_keys=[group.key, entry.route_key, prior_quest.key], material=True,
        evidence_ids=[args["giver_evidence_id"]], status="open", resolution_or_null=None,
        next_discriminating_source_or_null="Read the retained original offer proof.")
    body = {"subject": {"id": page, "name": basis.metadata.name, "wiki_url": basis.metadata.wiki_url},
        "independent_boundary": basis.boundary.model_dump(mode="json"),
        **select_guide_sources(child.library, offered_evidence_ids=initial,
            required_evidence_ids=referenced_evidence(basis.boundary, question), max_chars=180000)}
    packet = story_source_followup_packet(library=child.library, body=body, decisions=decisions,
        quests=(prior_quest,), inventory=basis.inventory, questions=[question], offered_evidence_ids=initial,
        max_chars=180000)
    return SimpleNamespace(old=old, child=child, inputs=inputs, request=request, packet=packet,
        variant=variant, calls=calls)


def test_exact_retained_dependencies_need_read_leads_then_real_execute_without_http(tmp_path, monkeypatch):
    f = scoped_fixture(tmp_path)
    monkeypatch.setattr(httpx.Client, "request", lambda *a, **k: pytest.fail("No HTTP for retained proof"))
    monkeypatch.setattr(LiveWowheadNPCClient, "_fetch", lambda *a, **k: pytest.fail("No provider retrieval"))
    try:
        initial, docs, refs = _offered(f.packet)
        missing = set(f.variant.evidence_ids) - refs
        assert missing and f.child.quest_offer_variants(initial) == []
        eid = sorted(missing)[0]
        denied = f.child.execute("reread_evidence", {"evidence_id": eid}, operation_id="not-offered",
            role="zone-fixture-research", documents=docs, references=refs, offered_evidence_ids=initial)
        assert denied == {"status": "invalid_request", "error": "Source handle was not offered to this role"}
        leads = retained_entry_offer_reread_leads(f.inputs, f.request, library=f.child.library, packet=f.packet)
        assert leads and set(leads[0]["omitted_evidence_ids"]) == set(f.variant.evidence_ids) - initial
        packet = {**f.packet, "retained_offer_reread_leads": leads}
        offered, new_docs, references = _offered(packet)
        assert offered == initial and new_docs == docs
        assert f.child.quest_offer_variants(offered) == []
        for index, dependency in enumerate(f.variant.evidence_ids):
            result = f.child.execute("reread_evidence", {"evidence_id": dependency}, operation_id=f"exact-{index}",
                role="zone-fixture-research", documents=new_docs, references=references, offered_evidence_ids=offered)
            assert _offered(result)[0] == {dependency}
            offered |= _offered(result)[0]
        variants = f.child.quest_offer_variants(offered)
        assert variants == [f.variant]
        assert f.child.coordinate_observation(f.variant.external_coordinate_id).npc_id == f.variant.npc_id
        assert len(f.calls) == 2 and not (f.child.directory / "coordinates").exists()
        assert not (f.child.directory / "http-budget").exists()
    finally:
        f.child.close()
        f.old.close()


@pytest.mark.parametrize("defect", ["unavailable", "unqualified", "other_source", "unlisted_route", "other_offer"])
def test_retained_read_leads_exclude_unavailable_or_unscoped_proof(tmp_path, defect):
    f = scoped_fixture(tmp_path, flaw="faction" if defect == "unqualified" else None)
    try:
        if defect == "unavailable":
            missing = set(f.variant.evidence_ids) - _offered(f.packet)[0]
            f.child.library._records.pop(sorted(missing)[0])
        elif defect == "other_source":
            f.inputs.entries.quests[0].document_id = "doc-another-source"
        elif defect == "unlisted_route":
            f.request.allowed_mutations = f.request.allowed_mutations[:1]
        elif defect == "other_offer":
            f.inputs.entries.story_decisions.groups[0].entries[0].offer_variant_id = "offer-another"
        assert retained_entry_offer_reread_leads(f.inputs, f.request, library=f.child.library, packet=f.packet) == []
    finally:
        f.child.close()
        f.old.close()
