"""Independent semantic and provenance checks for compact role decisions."""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_guide_cast import setup as cast_setup

from pipeline.research.guide_cast import finalize_cast_research
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_role_views import (
    MARKER,
    decision_view,
    project_role_decisions,
    verify_role_decision_slot,
)
from pipeline.research.runtime import digest
from pipeline.research.stage import _offered


@pytest.fixture
def qualified_cast(tmp_path):
    payload, options = cast_setup(tmp_path, count=3, first_later_created=True)
    actor = payload.actors[0]
    actor.roles = []
    actor.no_badge_reason = "No relationship exists before this actor takes shape."
    actor.no_badge_evidence_ids = actor.presence_evidence_ids
    actor.presence_kind = "later_created"
    actor.disclosure.presence_is_spoiler = True
    actor.presence_disclosure_evidence_ids = actor.presence_evidence_ids
    actor.disclosure_basis = "explicit_presence_secret"
    return finalize_cast_research(payload, **options).model_dump(mode="json")


def assert_semantics_preserved(full, view):
    assert set(full) - {"schema_version", "source_coverage"} == set(view) - {"source_coverage_evidence_ids"}
    for key in set(full) - {"schema_version"}:
        if key == "source_coverage":
            assert view["source_coverage_evidence_ids"] == [proof["evidence_id"] for proof in full[key]]
        elif key == "inventory":
            assert {k: v for k, v in view[key].items() if k != "actors"} == {
                k: v for k, v in full[key].items() if k not in {"actors", "schema_version"}}
            assert view[key]["actors"] == [{k: v for k, v in actor.items() if k != "source_refs"}
                                           for actor in full[key]["actors"]]
        elif key in {"actors", "rows", "pending_rank_coverage"}:
            assert len(view[key]) == len(full[key])
            for original, projected in zip(full[key], view[key], strict=True):
                assert set(projected) - {"source_evidence_ids"} == set(original) - {"source_evidence"}
                assert {k: v for k, v in projected.items() if k != "source_evidence_ids"} == {
                    k: v for k, v in original.items() if k != "source_evidence"}
                assert projected["source_evidence_ids"] == [proof["evidence_id"] for proof in original["source_evidence"]]
        else:
            assert view[key] == full[key]


def test_protected_later_presence_and_every_other_decision_survive(qualified_cast):
    full = qualified_cast
    before = deepcopy(full)
    view = decision_view(full, kind="cast")
    assert_semantics_preserved(full, view)
    actor = view["actors"][0]["proposal"]
    assert actor["presence_kind"] == "later_created"
    assert actor["disclosure"]["presence_is_spoiler"] is True
    assert actor["roles"] == []
    assert full == before


@pytest.mark.parametrize("attack", ["semantic-and-hash", "omit-actor-and-hash", "missing-marker", "unknown-policy", "different-owner"])
def test_native_view_replay_rejects_rewritten_semantics_even_with_new_local_hash(qualified_cast, attack):
    full = qualified_cast
    packet = {"frozen_cast": deepcopy(full)}
    project_role_decisions(packet)
    verify_role_decision_slot(packet, ("frozen_cast",), full)
    if attack == "semantic-and-hash":
        packet["frozen_cast"]["actors"][0]["proposal"]["disclosure"]["presence_is_spoiler"] = False
        packet[MARKER]["decisions"][0]["view_sha256"] = digest(packet["frozen_cast"])
    elif attack == "omit-actor-and-hash":
        packet["frozen_cast"]["actors"].pop()
        packet[MARKER]["decisions"][0]["view_sha256"] = digest(packet["frozen_cast"])
    elif attack == "missing-marker":
        packet.pop(MARKER)
    elif attack == "unknown-policy":
        packet[MARKER]["policy"] = "unknown"
    else:
        full = deepcopy(full)
        full["actors"][0]["proposal"]["presence_description"] = "An unsupported different opening."
    with pytest.raises(ValueError):
        verify_role_decision_slot(packet, ("frozen_cast",), full)


def test_role_view_cannot_change_originals_or_turn_inspection_metadata_into_evidence(qualified_cast):
    originals = [{"evidence_id": "ev-delivered-only", "document_id": "doc-one",
                  "text": "Opening condition: the masked patron's identity remains unknown.",
                  "context_handles": ["ctx-unchanged"], "headings": ["Opening"]}]
    packet = {"source_records": originals, "frozen_cast": deepcopy(qualified_cast),
              "arbitrary_metadata": {"source_evidence": [{"evidence_id": "ev-not-delivered", "source_ref": {"unaltered": True}}]}}
    before = deepcopy(packet)
    project_role_decisions(packet)
    assert packet["source_records"] == before["source_records"]
    assert packet["arbitrary_metadata"] == before["arbitrary_metadata"]
    assert packet_original_records(packet) == packet_original_records(before)
    assert _offered(packet)[0] <= _offered(before)[0]
    assert _offered(packet)[1] <= _offered(before)[1]
    assert packet_original_records(packet[MARKER]) == {}
    assert _offered(packet[MARKER])[0] == set()
    assert "ev-not-delivered" not in packet_original_records(packet)
