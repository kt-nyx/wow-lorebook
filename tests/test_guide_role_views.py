"""Role handoffs keep full decisions and originals without repeating host pointers."""
from copy import deepcopy

import pytest
from test_guide_cast import setup
from test_guide_cast_rank_coverage import pending_setup

from pipeline.research.guide_authoring import planner_packet_projection
from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_entries import (
    entry_source_coverage_model_view,
    selection_packet_projection,
)
from pipeline.research.guide_models import FinalizedCandidate, GuideCandidateInventory
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.guide_role_views import (
    MARKER,
    decision_view,
    project_role_decisions,
    verify_role_decision_slot,
)
from pipeline.research.guide_source_review_context import (
    cast_decision_view,
    inventory_decision_view,
)
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _offered


def complete_cast(tmp_path, *, pending=False):
    payload, options = pending_setup(tmp_path) if pending else setup(tmp_path)
    return finalize_cast_research(payload, **options)


def inventory_for(cast):
    return GuideCandidateInventory(subject_page_id="instance-citadel", depiction_key="opening", candidates=[
        FinalizedCandidate(id=actor.id, identity_key=actor.id, proposal=actor.proposal.candidate,
            observed_wiki_url=actor.proposal.candidate.wiki_url, source_evidence=actor.source_evidence)
        for actor in cast.actors], coverage=[])


def test_cast_view_reuses_full_duty_editorial_schema_and_retains_every_decision(tmp_path):
    cast = complete_cast(tmp_path, pending=True)
    original = cast.model_dump(mode="json")
    view = decision_view(original, kind="cast")
    assert view == cast_decision_view(cast).model_dump(mode="json")
    assert referenced_evidence(view) == referenced_evidence(cast)
    assert [row["proposal"] for row in view["rows"]] == [row["proposal"] for row in original["rows"]]
    assert [row["proposal"] for row in view["actors"]] == [row["proposal"] for row in original["actors"]]
    assert view["required_roster_keys"] == original["required_roster_keys"]
    assert view["observed_roster_keys"] == original["observed_roster_keys"]
    for small, full in zip(view["pending_rank_coverage"], original["pending_rank_coverage"], strict=True):
        assert small["original_questions"] == full["original_questions"]
        assert small["question_bindings"] == full["question_bindings"]
    for small, full in zip(view["inventory"]["actors"], original["inventory"]["actors"], strict=True):
        assert small == {key: value for key, value in full.items() if key != "source_refs"}
    assert len(canonical_bytes(view)) < len(canonical_bytes(original))
    assert cast.model_dump(mode="json") == original


def test_coverage_reuses_complete_cast_view_but_keeps_host_inventory_and_originals(tmp_path):
    payload, options = setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    inventory = inventory_for(cast)
    packet = {"frozen_cast": cast.model_dump(mode="json"),
        "prior_candidate_inventory": inventory.model_dump(mode="json"), "required_coverage": [],
        **select_guide_sources(options["library"], offered_evidence_ids=options["offered_evidence_ids"],
            required_evidence_ids=referenced_evidence(cast))}
    before = deepcopy(packet)
    view = entry_source_coverage_model_view(packet)
    assert packet == before
    assert view["source_records"] == packet["source_records"]
    assert _offered(view)[0] == _offered(packet)[0]
    assert view["prior_candidate_inventory"] == packet["prior_candidate_inventory"]
    assert view["frozen_cast"] == cast_decision_view(cast).model_dump(mode="json")
    verify_role_decision_slot(view, ("frozen_cast",), cast)
    with pytest.raises(ValueError, match="qualified source assessments"):
        entry_source_coverage_model_view(packet, accepted_question_assessments=[{}])


@pytest.mark.parametrize("consumer", [selection_packet_projection, planner_packet_projection])
def test_each_handoff_keeps_exact_originals_coverage_and_source_authority(tmp_path, consumer):
    payload, options = setup(tmp_path)
    cast = finalize_cast_research(payload, **options)
    inventory = inventory_for(cast)
    packet = {"frozen_cast": cast.model_dump(mode="json"), "candidate_inventory": inventory.model_dump(mode="json"),
        **select_guide_sources(options["library"], offered_evidence_ids=options["offered_evidence_ids"],
            required_evidence_ids=referenced_evidence(cast))}
    before = deepcopy(packet)
    projected, audit = consumer(packet, audit_path="editorial/page/audit.json", decision_views=True)
    assert packet == before
    assert projected["source_records"] == packet["source_records"]
    assert _offered(projected)[0] == _offered(packet)[0]
    assert referenced_evidence(cast) <= _offered(projected)[0]
    assert referenced_evidence(projected["frozen_cast"]) == referenced_evidence(cast)
    assert projected["candidate_inventory"] == inventory_decision_view(inventory).model_dump(mode="json")
    assert MARKER in projected
    assert digest(projected[MARKER]) in {digest(value) for value in (
        audit.get(MARKER), audit.get("removed_metadata", {}).get(MARKER))}
    verify_role_decision_slot(projected, ("frozen_cast",), cast)
    verify_role_decision_slot(projected, ("candidate_inventory",), inventory)


@pytest.mark.parametrize("defect", ["role", "scope", "disclosure", "row", "required", "owner-hash", "view-hash", "duplicate", "policy", "missing"])
def test_projected_predecessor_cannot_change_a_semantic_decision_or_binding(tmp_path, defect):
    cast = complete_cast(tmp_path)
    packet = {"frozen_cast": cast.model_dump(mode="json")}
    project_role_decisions(packet)
    if defect == "role":
        packet["frozen_cast"]["actors"][0]["proposal"]["roles"][0]["relationship"] = "enemy"
    elif defect == "scope":
        packet["frozen_cast"]["inventory"]["actors"][0]["presence_scope"] = "Another place"
    elif defect == "disclosure":
        packet["frozen_cast"]["actors"][0]["proposal"]["disclosure"]["presence_is_spoiler"] = True
    elif defect == "row":
        packet["frozen_cast"]["rows"].pop()
    elif defect == "required":
        packet["frozen_cast"]["required_roster_keys"] = []
    elif defect in {"owner-hash", "view-hash"}:
        packet[MARKER]["decisions"][0]["full_sha256" if defect == "owner-hash" else "view_sha256"] = "0" * 64
    elif defect == "duplicate":
        packet[MARKER]["decisions"].append(deepcopy(packet[MARKER]["decisions"][0]))
    elif defect == "policy":
        packet[MARKER]["policy"] = "unknown"
    else:
        packet.pop(MARKER)
    with pytest.raises(ValueError):
        verify_role_decision_slot(packet, ("frozen_cast",), cast)


def test_legacy_projection_and_null_cast_remain_unchanged(tmp_path):
    cast = complete_cast(tmp_path)
    full = cast.model_dump(mode="json")
    packet = {"frozen_cast": full, "source_selection": {}}
    projected, _ = selection_packet_projection(packet, audit_path="audit.json")
    assert MARKER not in projected and projected["frozen_cast"] == full
    verify_role_decision_slot(projected, ("frozen_cast",), cast)
    absent = {"frozen_cast": None}
    assert project_role_decisions(absent) is None and absent == {"frozen_cast": None}
