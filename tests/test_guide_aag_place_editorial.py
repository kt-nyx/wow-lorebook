"""The actual writer/reader/source phases preserve public meaning and old profiles."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_aag_place_evaluation import place_source_payload, place_style_payload
from test_guide_aag_review import component
from test_guide_caption import make_run
from test_guide_descriptive import basis_inputs

from pipeline.research.guide_aag_caption import (
    PreparedAagCaptionV4,
    aag_caption_packet,
    decode_aag_caption,
    draft_aag_caption,
)
from pipeline.research.guide_aag_contracts import (
    DescriptiveResearchPackageV4,
    PlaceResearchAssessmentV1,
    PlaceResearchProposalV1,
    build_aag_writer_brief,
)
from pipeline.research.guide_aag_review import (
    PreparedAagReviewV2,
    decode_aag_review,
    review_at_a_glance,
    review_at_a_glance_source,
    source_review_packet,
    validate_prepared_aag_review,
)
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.place_research import prepare_place_research_input
from pipeline.research.runtime import digest


def place_component(library, *, limited=False):
    """A checked generic account; actual phases below still build real requests."""
    old, _, _ = component(library)
    basis, _ = basis_inputs(library)
    understanding = {"text": "An ancient woodland shaped by the quiet care of its keepers.",
        "support_note_keys": ["woodland"],
        "representative_basis": "The source describes the woodland itself and its ordinary tending.",
        "scope_limits": ["The woodland; no claim about every individual clearing."]}
    proposal = PlaceResearchProposalV1.model_validate({"notes": old.proposal.model_dump(mode="json")["notes"],
        "understanding": understanding,
        "limitations": ["Only the woodland is described."] if limited else [], "writer_gaps": []})
    assessment = PlaceResearchAssessmentV1.model_validate({
        "proposal_sha256": digest(proposal.model_dump(mode="json")), "frame_sha256": old.frame_sha256,
        "decisions": old.assessment.model_dump(mode="json")["decisions"],
        "understanding_decision": "approve", "descriptive_adequacy": "limited" if limited else "sufficient",
        "adequacy_reason": "A supported account of the woodland and its character.", "writer_gaps": []})
    value = old.model_dump(mode="json", exclude={"package_sha256"})
    value.update(schema_version="descriptive_research_package.v4", proposal=proposal, assessment=assessment,
        accepted_notes=proposal.notes, accepted_understanding=proposal.understanding,
        limitations=proposal.limitations,
        research_input=prepare_place_research_input(SimpleNamespace(library=library), basis,
            seed_sha256=old.seed_sha256, frame_sha256=old.frame_sha256))
    unsigned = DescriptiveResearchPackageV4(**value, package_sha256="0" * 64)
    package = unsigned.model_copy(update={"package_sha256": digest(unsigned.model_dump(mode="json", exclude={"package_sha256"}))})
    return package, build_aag_writer_brief(package, library=library)


class PlaceEditorialProvider:
    def __init__(self, *, owner=None):
        self.requests, self.owner = [], owner

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        terminal = body["tools"][0]["name"]
        if terminal == "submit_guide_caption":
            result = {"schema_version": "caption_result.v1", "page_id": packet["page_id"], "assignment_sha256": packet["assignment_sha256"],
                "text": "Ancient trees shelter a green woodland tended by patient keepers.",
                "evidence_ids": list(packet_original_records(packet)), "lore_links": [],
                "writer_gaps": [], "private_rationale": "The tending and ancient trees make one picture."}
        elif terminal == "submit_aag_style_review":
            result = place_style_payload(packet["caption"]["text"])
        else:
            eid, quote = next(iter(packet["writer_excerpt_texts"].items()))
            result = place_source_payload(packet["public_caption"]["text"], eid=eid, quote=quote, owner=self.owner)
            result["context_sha256"] = packet["context_sha256"]
        return httpx.Response(200, json={"id": f"place-editorial-{len(self.requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": json.dumps(result),
                "call_id": f"place-editorial-call-{len(self.requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})


@pytest.mark.parametrize("owner", [None, "research", "writing"])
def test_real_requests_run_reader_first_keep_adequacy_separate_and_replay(tmp_path, owner):
    provider = PlaceEditorialProvider(owner=owner)
    run = make_run(tmp_path, provider)
    try:
        package, brief = place_component(run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        assert isinstance(caption, PreparedAagCaptionV4)
        assert decode_aag_caption(caption.model_dump(mode="json")) == caption
        review = review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=1)
        assert isinstance(review, PreparedAagReviewV2)
        assert review.source_safe and review.passed == (owner is None)
        assert review.status == ("pass" if owner is None else "revise")
        assert decode_aag_review(review.model_dump(mode="json")) == review
        validate_prepared_aag_review(review, caption=caption, package=package, brief=brief, library=run.library)
        terminals = [body["tools"][0]["name"] for body in provider.requests]
        assert terminals == ["submit_guide_caption", "submit_aag_style_review", "submit_aag_source_review"]
        writer, reader, source = [json.loads(body["input"][0]["content"]) for body in provider.requests]
        assert writer["understanding"] == brief.understanding.model_dump(mode="json")
        assert "checked_frame" not in writer and "frame" not in writer and "orientation" not in writer
        assert "later fire" not in json.dumps(reader) and "understanding" not in reader
        assert source["reader_review"] == review.style_review.payload.model_dump(mode="json")
        assert source["place_understanding"] == brief.understanding.model_dump(mode="json")
        assert "Source: Plank paths" not in provider.requests[0]["instructions"]
        assert draft_aag_caption(run, package=package, brief=brief, max_turns=1) == caption
        assert review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=1) == review
        assert len(provider.requests) == 3
    finally:
        run.sources.close()


def test_limited_basis_and_qualifications_reach_writer_without_automatic_quality_success(tmp_path):
    provider = PlaceEditorialProvider(owner="research")
    run = make_run(tmp_path, provider)
    try:
        package, brief = place_component(run.library, limited=True)
        assert package.ready and not package.adequate
        packet = aag_caption_packet(brief)
        assert packet["limitations"] == package.limitations
        assert packet["understanding"]["scope_limits"] == brief.understanding.scope_limits
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        review = review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=1)
        assert caption.ready and review.source_safe and not review.passed
    finally:
        run.sources.close()


def test_source_only_recheck_reuses_exact_pinned_reader_without_a_third_role(tmp_path):
    provider = PlaceEditorialProvider()
    run = make_run(tmp_path, provider)
    try:
        package, brief = place_component(run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        review = review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=1)
        current = deepcopy(package.frame)
        current["constraints"][0]["reason"] += " Additional checked qualification."
        kwargs = dict(caption=caption, package=package, brief=brief, library=run.library,
            current_frame=current, current_originals=packet_original_records(package.model_dump(mode="json")))
        with pytest.raises(ValueError, match="pinned caption-only"):
            source_review_packet(**kwargs)
        before = len(provider.requests)
        record = review_at_a_glance_source(run, caption=caption, package=package, brief=brief,
            max_turns=1, name_prefix="assembly", current_frame=current,
            current_originals=kwargs["current_originals"], reader_review=review.style_review)
        assert record.source_safe and len(provider.requests) == before + 1
        packet = json.loads(provider.requests[-1]["input"][0]["content"])
        assert packet["reader_review"] == review.style_review.payload.model_dump(mode="json")
        changed_impression = review.style_review.payload.reader_impression.model_copy(
            update={"text": "A different unrecorded interpretation."})
        changed = review.style_review.model_copy(update={"payload": review.style_review.payload.model_copy(
            update={"reader_impression": changed_impression})})
        with pytest.raises(ValueError, match="caption-only request"):
            source_review_packet(**kwargs, reader_review=changed)
    finally:
        run.sources.close()


def test_safety_only_packet_keeps_source_context_without_reader_or_section_bypass(tmp_path):
    provider = PlaceEditorialProvider()
    run = make_run(tmp_path, provider)
    try:
        package, brief = place_component(run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        before = len(provider.requests)
        packet = source_review_packet(caption=caption, package=package, brief=brief,
            library=run.library, safety_only=True)
        assert packet["review_scope"] == "source_safety_only"
        assert packet["editorial_comparison_performed"] is False and "reader_review" not in packet
        assert packet["checked_frame"] == package.frame
        assert packet["public_caption"]["text"] == caption.result.text
        assert packet["writer_excerpt_texts"] == {
            eid: row["text"] for eid, row in packet_original_records(brief.model_dump(mode="json")).items()}
        assert "later fire" in json.dumps(packet)
        assert packet["visual_observations"] == packet["writer_visual_observations"] == []
        assert packet["image_assets"] == []
        # Normal review cannot use this integration-only escape from the reader.
        with pytest.raises(ValueError, match="pinned caption-only"):
            source_review_packet(caption=caption, package=package, brief=brief, library=run.library)
        with pytest.raises(ValueError, match="pinned caption-only"):
            review_at_a_glance_source(run, caption=caption, package=package, brief=brief,
                max_turns=1, name_prefix="reader-required")
        assert len(provider.requests) == before
    finally:
        run.sources.close()
