"""Lossless private citation references leave source-review content and authority intact."""

from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_review import (
    GuideSourceReview,
    review_guide,
    source_review_packet_projection,
)
from pipeline.research.runtime import digest
from pipeline.research.stage import _offered
from tests.test_guide_review import ReviewRun, fixture


def expanded(projected, audit):
    """Independently restore the complete original packet, including its manifest."""
    restored = deepcopy(projected)
    definitions = restored.pop("source_pointer_definitions", [])
    reference = restored.pop("source_review_metadata_audit")
    assert reference["artifact_digest"] == digest(audit)
    for occurrence in audit["source_pointer_occurrences"]:
        owner = restored
        for key in occurrence["path"][:-1]:
            owner = owner[key]
        ref = owner[occurrence["path"][-1]]
        assert set(ref) == {"source_pointer_ref"}
        original = definitions[ref["source_pointer_ref"]]
        assert original == occurrence["value"]
        owner[occurrence["path"][-1]] = deepcopy(original)
    if "source_selection" in audit:
        restored["source_selection"] = deepcopy(audit["source_selection"])
    assert digest(restored) == audit["original_packet_digest"]
    return restored


def test_pointer_dictionary_roundtrip_is_exact_and_does_not_rewrite_public_or_original_lookalikes():
    pointer = SourcePointer(source_id="source-one", locator="block:2:0:40", revision_id="revision:7", excerpt_hash="excerpt-one").model_dump()
    other = {**pointer, "excerpt_hash": "excerpt-two"}
    evidence = {"evidence_id": "original-proof", "document_id": "original-doc", "text": "The full original remains.",
        "source_ref": deepcopy(pointer)}
    packet = {
        "source_records": [evidence],
        "source_selection": {"policy": "original_passages.v1", "mandatory_evidence_ids": ["original-proof"],
            "selected_evidence_ids": ["original-proof"], "omitted_evidence_ids": ["reread-proof"], "mandatory_overflow": True,
            "source_max_chars": 180000, "omitted_documents": [{"document_id": "omitted-doc"}]},
        "authored_fields": [{"field_path": "/history_sections/0/body/text", "text": "The full chapter remains.",
            "writer_source_refs": [deepcopy(pointer), deepcopy(other)]}],
        "chapter_plan": {"plan": {"chapters": [{"source_refs": [deepcopy(pointer)]}]},
            "single_chapter_sources": [deepcopy(other)]},
        "story_context": {"candidate_inventory": {"candidates": [{"source_evidence": [{"source_ref": deepcopy(pointer)}]}],
            "coverage": [{"source_evidence": [{"source_ref": deepcopy(other)}]}]},
            "map_resolutions": {"provenance": {"source_ref": deepcopy(pointer)}}, "prose_extension": deepcopy(pointer)},
        "independent_cast": {"inventory": {"actors": [{"source_refs": [deepcopy(pointer)]}]},
            "actors": [{"source_evidence": [{"source_ref": deepcopy(other)}]}]},
        "public_page": {"references": [deepcopy(pointer)]}, "projection_displays": {"view": deepcopy(pointer)},
        "projections": [{"key": "six-view-metadata", "context": {"faction": "Alliance"}}],
        "checked_basis": {"open_questions": [{"key": "unanswered", "material": True, "status": "open"}]},
    }
    original = deepcopy(packet)
    projected, audit = source_review_packet_projection(packet, audit_path="editorial/source-audit.json")
    assert packet == original
    assert projected["source_pointer_definitions"] == [pointer, other]
    assert len(audit["source_pointer_occurrences"]) == 8
    assert expanded(projected, audit) == original
    assert _offered(projected) == _offered(original)
    assert _offered(projected["source_review_metadata_audit"]) == (set(), set(), set())
    for key in ("source_records", "public_page", "projection_displays", "projections", "checked_basis"):
        assert projected[key] == original[key]
    assert projected["story_context"]["map_resolutions"] == original["story_context"]["map_resolutions"]
    assert projected["story_context"]["prose_extension"] == original["story_context"]["prose_extension"]
    assert projected["source_selection"]["omitted_evidence_ids"] == ["reread-proof"]
    assert projected["source_selection"]["mandatory_evidence_count"] == 1
    assert projected["source_selection"]["selected_evidence_count"] == 1
    projected["source_pointer_definitions"][0]["locator"] = "Changed copy"
    assert audit["source_pointer_occurrences"][0]["value"] == pointer
    assert packet == original


@pytest.mark.parametrize("fault", ["missing_field", "unsupported_field", "missing_projection"])
def test_full_source_decision_still_requires_all_supported_fields_and_views(tmp_path, fault):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    original_basis = deepcopy(basis.source_packet)

    def change(model, data, _packet):
        if model is not GuideSourceReview:
            return
        if fault == "missing_field":
            data["fields"][0]["field_paths"].pop()
        elif fault == "missing_projection":
            data["projections"][0]["view_keys"].pop()
        else:
            data["fields"][0].update(verdict="uncertain", reason="An actual original does not establish this assertion.")
            data["disposition"] = "blocked"

    run = ReviewRun(eid, change)
    if fault == "unsupported_field":
        result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
        assert not result.passed
        assert any("does not establish" in gap for gap in result.gaps)
        packet = run.calls[0][2]
        audit = run.saved[packet["source_review_metadata_audit"]["artifact_path"]]
        restored = expanded(packet, audit)
        assert result.source_packet_sha256 == digest(restored)
        assert restored["public_page"] == draft.page.model_dump(mode="json")
        assert len(restored["projections"]) == 6
    else:
        with pytest.raises(ValueError, match="every exact authored field|all six exact projections"):
            review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert basis.source_packet == original_basis
