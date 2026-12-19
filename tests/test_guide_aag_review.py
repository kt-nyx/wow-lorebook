"""Real local model-transport phases for the two section-specific judgments."""
import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_aag_evaluation import source_payload, style_payload
from test_guide_caption import make_run, saved_rows
from test_guide_descriptive import basis_inputs

from pipeline.evaluation.aag import AAG_REVIEW_BASE_POLICY, SOURCE_INSTRUCTION, STYLE_INSTRUCTION
from pipeline.research.guide_aag_caption import (
    aag_caption_packet,
    finalize_aag_caption,
)
from pipeline.research.guide_aag_contracts import (
    DescriptiveResearchPackageV2,
    build_aag_writer_brief,
)
from pipeline.research.guide_aag_review import (
    PreparedAagReview,
    authenticate_prepared_aag_review,
    review_at_a_glance,
    review_at_a_glance_source,
    review_summary,
    source_review_packet,
    style_review_packet,
    validate_prepared_aag_review,
)
from pipeline.research.guide_caption import CaptionResult
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_descriptive import _frame
from pipeline.research.library import SourceLibrary
from pipeline.research.runtime import digest


def component(library):
    basis, originals = basis_inputs(library)
    eid, row = next((eid, row) for eid, row in originals.items() if "green woodland" in row["text"])
    text = row["text"]
    proposal = {"notes": [{"key": "woodland", "kind": "description", "text": "Keepers tend ancient trees in green woodland.",
        "spatial_scope": "The region's woodland.",
        "evidence_spans": [{"evidence_id": eid, "start": 0, "end": len(text), "text": text}]}], "writer_gaps": []}
    frame = _frame(basis)
    value = {"schema_version": "descriptive_research_package.v2", "page_id": "zone-grove", "page_kind": "zone",
        "page_name": "The Grove", "depiction_key": "standing", "seed_sha256": "a" * 64,
        "frame": frame, "frame_sha256": digest(frame), "proposal": proposal,
        "assessment": {"proposal_sha256": digest(proposal), "frame_sha256": digest(frame),
            "decisions": [{"note_key": "woodland", "decision": "approve", "evidence_ids": [eid],
                "reason": "An original overall description."}], "writer_gaps": []},
        "accepted_notes": proposal["notes"], "writer_gaps": [], "source_records": list(originals.values()),
        "approved_lore_targets": [], "origins": [{"role": role, "run_id": "fixture", "operation_id": role,
            "artifact_path": role + ".json", "phase_input_sha256": "a" * 64, "output_sha256": "a" * 64,
            "original_delivery": {}} for role in ("source", "independent_check")]}
    package = DescriptiveResearchPackageV2.model_validate({**value, "package_sha256": digest(value)})
    brief = build_aag_writer_brief(package, library=library)
    packet = aag_caption_packet(brief)
    result = CaptionResult.model_validate({"page_id": "zone-grove", "assignment_sha256": brief.brief_sha256,
        "text": "Ancient trees shelter a green woodland tended by patient keepers.",
        "evidence_ids": list(packet_original_records(packet)), "lore_links": [], "writer_gaps": [],
        "private_rationale": "PRIVATE WRITER RATIONALE."})
    phase = SimpleNamespace(payload=result, actual_originals=packet_original_records(packet),
        artifact_path="editorial/zone-grove/caption.json", operation_id="fixture-writer",
        history=[{"role": "user", "content": json.dumps(packet)}])
    return package, brief, finalize_aag_caption(phase, package=package, brief=brief, library=library)


class ReviewProvider:
    def __init__(self, *, source_fail=False, style_score=4):
        self.requests, self.source_fail, self.style_score = [], source_fail, style_score

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        terminal = body["tools"][0]["name"]
        if terminal == "submit_aag_source_review":
            eid, quote = next(iter(packet["writer_excerpt_texts"].items()))
            result = source_payload(packet["public_caption"]["text"], eid=eid, quote=quote)
            result["context_sha256"] = packet["context_sha256"]
            if self.source_fail:
                result["gates"][1].update(state="fail", correction="Use representative regional details.")
        else:
            result = style_payload(packet["caption"]["text"], score=self.style_score)
        return httpx.Response(200, json={"id": "review-" + str(len(self.requests)), "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": json.dumps(result),
                "call_id": "review-call-" + str(len(self.requests))}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})


def test_source_packet_has_private_frame_but_style_packet_only_has_text_and_place():
    library = SourceLibrary(saved_rows())
    package, brief, caption = component(library)
    source = source_review_packet(caption=caption, package=package, brief=brief, library=library)
    style = style_review_packet(text=caption.result.text, page_name=package.page_name, page_kind=package.page_kind)
    assert source["checked_frame"] == package.frame
    assert source["public_caption"]["field"] == "/at_a_glance/text"
    assert "later fire" in json.dumps(source)
    assert source["writer_excerpt_texts"] == {eid: row["text"] for eid, row in
        packet_original_records(brief.model_dump(mode="json")).items()}
    assert set(style) == {"page_name", "page_kind", "caption", "caption_sha256", "profile_sha256",
        "review_profile", "score_anchors", "generation_policy"}
    assert "PRIVATE WRITER RATIONALE" not in json.dumps(source)
    assert "later fire" not in json.dumps(style)
    assert "woodland" not in json.dumps(style["score_anchors"])


@pytest.mark.parametrize("source_fail,style_score,status", [(False, 4, "pass"), (False, 3, "revise"), (True, 4, "blocked")])
def test_real_phases_preserve_both_judgments_and_replay_without_new_dispatch(tmp_path, source_fail, style_score, status):
    provider = ReviewProvider(source_fail=source_fail, style_score=style_score)
    run = make_run(tmp_path, provider)
    try:
        package, brief, caption = component(run.library)
        result = review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=2)
        validate_prepared_aag_review(result, caption=caption, package=package, brief=brief, library=run.library)
        assert len(provider.requests) == 2
        assert result.status == status
        assert result.passed == (status == "pass")
        assert review_summary(result)["publication_approval"] is False
        for body, instruction in zip(provider.requests, (SOURCE_INSTRUCTION, STYLE_INSTRUCTION), strict=True):
            assert body["instructions"] == AAG_REVIEW_BASE_POLICY + "\n\n" + instruction
            assert len(body["tools"]) == 1
        source_request = provider.requests[0]
        source_packet = json.loads(source_request["input"][0]["content"])
        assert source_packet["public_caption"]["field"] == "/at_a_glance/text"
        assert 'EVERY gate and EVERY assertion' in source_request["instructions"]
        assert 'ref_id="/at_a_glance/text"' in source_request["instructions"]
        assert '"public_caption" itself is not a reference ID' in source_request["instructions"]
        replay = review_at_a_glance(run, caption=caption, package=package, brief=brief, max_turns=2)
        assert replay == result and len(provider.requests) == 2
        from pipeline.research.guide_correction_inputs import _Root
        root = _Root("test-review", run.directory)
        # Local scripted calls prove host routing/replay, not real subscription
        # delivery. The import boundary must preserve that distinction.
        with pytest.raises(ValueError, match="native_delivery_unverified"):
            authenticate_prepared_aag_review(result, caption=caption, package=package, brief=brief,
                library=run.library, root=root)
        altered = result.model_dump(mode="json")
        altered["passed"] = not altered["passed"]
        altered["review_sha256"] = digest({k: v for k, v in altered.items() if k != "review_sha256"})
        with pytest.raises(ValueError, match="status differs"):
            PreparedAagReview.model_validate(altered)
    finally:
        run.sources.close()


def test_source_only_compatibility_recheck_keeps_original_writer_and_rejects_new_opening(tmp_path):
    provider = ReviewProvider()
    run = make_run(tmp_path, provider)
    try:
        package, brief, caption = component(run.library)
        before = caption.model_dump(mode="json")
        current = deepcopy(package.frame)
        current["constraints"][0]["reason"] += " Additional checked qualification."
        record = review_at_a_glance_source(run, caption=caption, package=package, brief=brief,
            max_turns=1, name_prefix="assembly", current_frame=current,
            current_originals=packet_original_records(package.model_dump(mode="json")))
        assert record.source_safe and len(provider.requests) == 1
        assert caption.model_dump(mode="json") == before
        current["entry_situation"] = "A different opening."
        with pytest.raises(ValueError, match="place or opening"):
            source_review_packet(caption=caption, package=package, brief=brief, library=run.library,
                current_frame=current, current_originals={})
    finally:
        run.sources.close()
