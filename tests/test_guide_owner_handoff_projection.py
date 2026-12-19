"""All model-facing handoffs audit authority without changing literal sources."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline.ai.codex_research_client import CodexInputCounter
from pipeline.ai.research_tokens import CodexTokenEstimate
from pipeline.research.guide_authoring import planner_packet_projection, writer_packet_projection
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_entries import selection_packet_projection
from pipeline.research.guide_owner_inputs import project_owner_handoff_receipt
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import _offered


def receipt():
    return {"schema_version": "guide_owner_handoff.v1", "owner_state_sha256": "a" * 64,
        "required_originals_sha256": "b" * 64, "current_role_required_ids": ["ev-original"],
        "retained_required_ids_by_owner": {"entries": ["ev-original"], "selection": ["ev-original"]}}


@pytest.mark.parametrize("role", ["selection", "planning", "writing"])
def test_general_projection_keeps_complete_receipt_in_audit_and_preserves_sources(role):
    packet = {"source_records": [{"evidence_id": "ev-original", "document_id": "doc-original",
        "text": "This offer applies only to the initial situation.", "headings": ["Opening"],
        "context_handles": ["ctx-original"], "context_spans": [{"kind": "quest_phase", "text": "initial"}]}],
        "owner_input_handoff": receipt(), "qualified_story_cards": [{"id": "protected-story"}]}
    original = deepcopy(packet)
    path = "editorial/zone-example/phase-metadata-audit.json"
    if role == "selection":
        projected, audit = selection_packet_projection(packet, audit_path=path)
        retained = audit["owner_input_handoff"]
        marker = projected["selection_metadata_audit"]
    elif role == "planning":
        projected, audit = planner_packet_projection(packet, audit_path=path)
        retained = audit["removed_metadata"]["owner_input_handoff"]
        marker = projected["planner_metadata_audit"]
    else:
        projected, audit = writer_packet_projection(packet, library=None, audit_path=path)
        retained = audit["removed_metadata"]["owner_input_handoff"]
        marker = projected["writer_metadata_audit"]
    assert retained == original["owner_input_handoff"]
    assert marker["artifact_digest"] == digest(audit)
    assert "owner_input_handoff" not in projected
    assert projected["source_records"] == original["source_records"]
    assert packet_original_records(projected) == packet_original_records(original)
    assert not packet_original_records(marker) and not _offered(marker)[0]
    assert packet == original


def test_projection_does_not_accept_an_unknown_receipt_as_a_known_policy():
    with pytest.raises(ValueError, match="Unknown owner handoff receipt"):
        project_owner_handoff_receipt({"owner_input_handoff": {"schema_version": "unknown"}})


_H_REQUEST = Path(__file__).resolve().parents[1] / "artifacts/owner-input-handoff-20261124/final-05/h-real-planning-request.json"


@pytest.mark.skipif(not _H_REQUEST.is_file(), reason="Exact saved H planning request is an optional diagnostic artifact")
def test_actual_h_472_originals_and_context_survive_with_smaller_full_request():
    # This is the archived real request only. No H plan response or writer
    # outcome is fabricated, and no importer/client/ledger is constructed.
    body = json.loads(_H_REQUEST.read_text(encoding="utf-8"))
    packet = json.loads(body["input"][0]["content"])
    before = deepcopy(packet)
    projected, audit = planner_packet_projection(packet,
        audit_path=packet["planner_metadata_audit"]["artifact_path"])
    assert len(packet_original_records(packet)) == 472
    assert packet_original_records(projected) == packet_original_records(packet)
    assert projected["source_records"] == packet["source_records"]
    assert audit["removed_metadata"]["owner_input_handoff"] == packet["owner_input_handoff"]
    smaller = deepcopy(body)
    smaller["input"][0]["content"] = canonical_bytes(projected).decode()
    counter = CodexInputCounter(CodexTokenEstimate("gpt-6.2-sol"))
    assert counter(body) == 247212
    assert counter(smaller) < counter(body) - 10000
    assert packet == before
