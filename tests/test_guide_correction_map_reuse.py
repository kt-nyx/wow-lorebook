"""A fully requalified map can retain its old immutable witness snapshot."""

import json
from pathlib import Path

import pytest

from pipeline.research.guide_correction_contracts import CorrectionContractProblem
from pipeline.research.guide_correction_entries import _retain_requalified_map
from pipeline.research.guide_maps import MapResolution
from pipeline.research.runtime import canonical_bytes, digest


def test_source_and_story_owners_share_the_existing_static_invitation_access_policy():
    from pipeline.research.guide_entries import (
        ENTRY_SOURCE_INSTRUCTION,
        STORY_SOURCE_FOLLOWUP_INSTRUCTION,
    )
    from pipeline.research.guide_stories import STATIC_INVITATION_ACCESS_POLICY, STORY_INSTRUCTION

    for instruction in (ENTRY_SOURCE_INSTRUCTION, STORY_SOURCE_FOLLOWUP_INSTRUCTION, STORY_INSTRUCTION):
        assert instruction.count(STATIC_INVITATION_ACCESS_POLICY) == 1
    assert "mandatory predecessors, race/class restrictions or contradictory offer conditions material" in STATIC_INVITATION_ACCESS_POLICY


@pytest.fixture
def witness_growth():
    fixture = json.loads((Path(__file__).parent / "fixtures/retained-map-witness-growth.v1.json").read_text(encoding="utf-8"))
    old = MapResolution.model_validate(fixture["old_map"])
    candidate = old.model_copy(deep=True)
    candidate.coordinate_provenance["offer_variant"]["evidence_ids"] = fixture["qualified_candidate_evidence_ids"]
    return fixture["route_key"], old, candidate


def test_actual_fully_requalified_16_to_28_witness_case_retains_exact_old_object(witness_growth):
    route, old, candidate = witness_growth
    before = canonical_bytes(old.model_dump(mode="json"))
    candidate_before = canonical_bytes(candidate.model_dump(mode="json"))
    kept, audit = _retain_requalified_map(old, candidate, route_key=route)
    assert kept is old and canonical_bytes(kept.model_dump(mode="json")) == before
    assert canonical_bytes(candidate.model_dump(mode="json")) == candidate_before
    assert audit["old_witness_count"] == 16 and audit["qualified_witness_count"] == 28
    assert len(audit["additional_evidence_ids"]) == 12
    assert audit["retained_map_sha256"] == digest(old.model_dump(mode="json"))
    assert audit["qualified_candidate_sha256"] == digest(candidate.model_dump(mode="json"))


def test_identical_map_has_no_growth_audit(witness_growth):
    route, old, _ = witness_growth
    kept, audit = _retain_requalified_map(old, old.model_copy(deep=True), route_key=route)
    assert kept is old and audit is None


def test_witness_reordering_alone_preserves_old_snapshot(witness_growth):
    route, old, candidate = witness_growth
    candidate.coordinate_provenance["offer_variant"]["evidence_ids"] = list(reversed(old.coordinate_provenance["offer_variant"]["evidence_ids"]))
    kept, audit = _retain_requalified_map(old, candidate, route_key=route)
    assert kept is old and audit["additional_evidence_ids"] == []


@pytest.mark.parametrize("fault", ["drop-old-proof", "duplicate-proof", "unqualified", "raw-provider", "variant-identity",
    "target-npc", "target-quest", "target-position", "target-map", "faction", "catalog", "top-level-proof", "gap"])
def test_any_missing_old_proof_or_other_map_change_still_stops(witness_growth, fault):
    route, old, candidate = witness_growth
    variant = candidate.coordinate_provenance["offer_variant"]
    if fault == "drop-old-proof":
        variant["evidence_ids"].remove(old.coordinate_provenance["offer_variant"]["evidence_ids"][0])
    elif fault == "duplicate-proof":
        variant["evidence_ids"].append(variant["evidence_ids"][0])
    elif fault == "unqualified":
        variant["status"] = "partial"
    elif fault == "raw-provider":
        candidate.coordinate_provenance["raw_sha256"] = "f" * 64
    elif fault == "variant-identity":
        variant["id"] = "offer-invented"
    elif fault == "faction":
        candidate.faction = "alliance"
    elif fault == "catalog":
        candidate.catalog_sha256 = "e" * 64
    elif fault == "top-level-proof":
        candidate.evidence_ids.append("ev-invented")
    elif fault == "gap":
        candidate.status = "gap"
    else:
        field = {"target-npc": "npc_id", "target-quest": "quest_id", "target-position": "x", "target-map": "ui_map_id"}[fault]
        candidate.target = candidate.target.model_copy(update={field: 0.5 if field == "x" else 999})
    with pytest.raises(CorrectionContractProblem, match="correction_unaffected_map_changed"):
        _retain_requalified_map(old, candidate, route_key=route)


@pytest.fixture
def synchronized_witness_growth():
    fixture = json.loads((Path(__file__).parent / "fixtures/retained-map-synchronized-witness-growth.v1.json").read_text(encoding="utf-8"))
    retained, candidate = MapResolution.model_validate(fixture["retained"]), MapResolution.model_validate(fixture["qualified_candidate"])
    assert digest(retained.model_dump(mode="json")) == fixture["retained_sha256"]
    assert digest(candidate.model_dump(mode="json")) == fixture["qualified_candidate_sha256"]
    return fixture["route"], retained, candidate


def test_actual_same_eight_witnesses_enrich_offer_and_its_map_closure(synchronized_witness_growth):
    route, retained, candidate = synchronized_witness_growth
    old_bytes, candidate_bytes = canonical_bytes(retained.model_dump(mode="json")), canonical_bytes(candidate.model_dump(mode="json"))
    old_inner, new_inner = retained.coordinate_provenance["offer_variant"]["evidence_ids"], candidate.coordinate_provenance["offer_variant"]["evidence_ids"]
    assert (len(old_inner), len(new_inner), len(retained.evidence_ids), len(candidate.evidence_ids)) == (16, 24, 32, 40)
    assert set(new_inner) - set(old_inner) == set(candidate.evidence_ids) - set(retained.evidence_ids)
    kept, audit = _retain_requalified_map(retained, candidate, route_key=route)
    assert kept is retained and canonical_bytes(kept.model_dump(mode="json")) == old_bytes
    assert canonical_bytes(candidate.model_dump(mode="json")) == candidate_bytes
    assert audit["changed_fields"] == ["/coordinate_provenance/offer_variant/evidence_ids", "/evidence_ids"]
    assert "only_changed_field" not in audit
    assert audit["old_map_evidence_count"] == 32 and audit["qualified_map_evidence_count"] == 40
    assert len(audit["additional_map_evidence_ids"]) == 8
    assert audit["additional_map_evidence_ids"] == audit["additional_evidence_ids"]


@pytest.mark.parametrize("fault", ["unrelated-outer", "drop-old-outer", "duplicate-outer", "drop-old-inner", "duplicate-inner",
    "target", "raw", "phase", "identity", "catalog"])
def test_synchronized_closure_growth_preserves_all_other_guards(synchronized_witness_growth, fault):
    route, retained, candidate = synchronized_witness_growth
    if fault == "unrelated-outer":
        candidate.evidence_ids.append("ev-unrelated")
    elif fault == "drop-old-outer":
        candidate.evidence_ids.remove(retained.evidence_ids[0])
    elif fault == "duplicate-outer":
        candidate.evidence_ids.append(candidate.evidence_ids[0])
    elif fault == "drop-old-inner":
        candidate.coordinate_provenance["offer_variant"]["evidence_ids"].remove(retained.coordinate_provenance["offer_variant"]["evidence_ids"][0])
    elif fault == "duplicate-inner":
        candidate.coordinate_provenance["offer_variant"]["evidence_ids"].append(candidate.coordinate_provenance["offer_variant"]["evidence_ids"][0])
    elif fault == "target":
        candidate.target = candidate.target.model_copy(update={"x": 0.5})
    elif fault == "raw":
        candidate.coordinate_provenance["raw_sha256"] = "f" * 64
    elif fault == "phase":
        candidate.coordinate_provenance["quest_start"]["phase"] = "different-phase"
    elif fault == "identity":
        candidate.coordinate_provenance["offer_variant"]["id"] = "offer-unrelated"
    else:
        candidate.catalog_sha256 = "e" * 64
    with pytest.raises(CorrectionContractProblem, match="correction_unaffected_map_changed"):
        _retain_requalified_map(retained, candidate, route_key=route)
