"""New descriptive captions keep source checks without inheriting History duties."""
import json
from copy import deepcopy

import httpx
import pytest
from test_guide_authoring import draft_for, plain_page, plan_for
from test_guide_review import ReviewRun, basis_for, fixture, reader_answer, source_answer
from test_research_stage import _client, _sources

from pipeline.research.guide_aag_stage import AAG_STAGE_PROFILE, LEGACY_AAG_STAGE_PROFILE
from pipeline.research.guide_authoring import finalize_author_draft
from pipeline.research.guide_prompts import POLICY
from pipeline.research.guide_review import (
    AAG_APPLICABILITY_INSTRUCTION,
    AAG_APPLICABILITY_VERSION,
    READER_INSTRUCTION,
    SOURCE_INSTRUCTION,
    GuideSourceReview,
    review_guide,
)
from pipeline.research.runtime import digest
from pipeline.research.stage import ResearchConfiguration, _prepare


@pytest.mark.parametrize("stage_profile", [AAG_STAGE_PROFILE, LEGACY_AAG_STAGE_PROFILE])
def test_new_full_guide_review_scopes_history_duties_without_removing_caption_fields_or_checks(tmp_path, stage_profile):
    draft, selection, plan, basis, eid = fixture(tmp_path)
    legacy = ReviewRun(eid)
    review_guide(legacy, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    current = ReviewRun(eid)
    current.manifest = {"frozen": {"aag_stage_profile": stage_profile}}
    result = review_guide(current, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert result.passed and len(current.calls) == 7
    for old, new in zip(legacy.calls, current.calls, strict=True):
        packet = deepcopy(new[2])
        applicability = packet.pop("section_applicability")
        assert applicability["schema_version"] == AAG_APPLICABILITY_VERSION
        assert applicability["policy_sha256"] == digest(AAG_APPLICABILITY_INSTRUCTION)
        assert not applicability["historical_teaching_duties"]
        assert applicability["whole_guide_source_and_safety_checks"] == "unchanged"
        # Only the new scope annotation and its audit digest may differ.
        if "source_review_metadata_audit" in packet:
            assert packet["source_review_metadata_audit"]["artifact_path"] == old[2]["source_review_metadata_audit"]["artifact_path"]
            packet["source_review_metadata_audit"] = old[2]["source_review_metadata_audit"]
        assert packet == old[2]
    assert legacy.instructions == [SOURCE_INSTRUCTION] + [READER_INSTRUCTION] * 6
    assert current.instructions == [instruction + "\n\n" + AAG_APPLICABILITY_INSTRUCTION
        for instruction in legacy.instructions]
    assert "/at_a_glance/text" in {row["field_path"] for row in current.calls[0][2]["authored_fields"]}


@pytest.mark.parametrize("verdict", ["revise", "uncertain"])
def test_new_scope_preserves_source_failures_for_at_a_glance(tmp_path, verdict):
    draft, selection, plan, basis, eid = fixture(tmp_path)

    def change(model, data, packet):
        if model is GuideSourceReview:
            data["disposition"] = "revise"
            data["fields"] = [{"field_paths": [row["field_path"]],
                "verdict": verdict if row["field_path"] == "/at_a_glance/text" else "supported",
                "evidence_ids": [eid], "reason": "Caption claim lacks checked source support."
                if row["field_path"] == "/at_a_glance/text" else "Other field supported."}
                for row in packet["authored_fields"]]

    run = ReviewRun(eid, change)
    run.manifest = {"frozen": {"aag_stage_profile": AAG_STAGE_PROFILE}}
    result = review_guide(run, prepared_draft=draft, selection=selection, prepared_plan=plan, basis=basis)
    assert not result.passed
    assert "Caption claim lacks checked source support." in result.gaps


@pytest.mark.parametrize("new_profile", [False, True])
def test_final_model_requests_include_only_versioned_applicability_for_new_profile(tmp_path, new_profile):
    requests = []

    def provider(request):
        body = json.loads(request.content)
        packet = json.loads(body["input"][-1]["content"])
        terminal = body["tools"][-1]["name"]
        requests.append(body)
        data = source_answer(packet, eid) if terminal == "submit_guide_source_review" else reader_answer()
        return httpx.Response(200, json={"id": f"review-{len(requests)}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(data), "call_id": f"call-{len(requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client, ledger = _client(tmp_path, provider)
    run = _prepare(_sources(tmp_path / "source"), tmp_path / "run", client, ledger, "guide-review",
        ResearchConfiguration(publication_format="guide-v2"), False)
    # This comparison preserves historical reviewer requests. New preparation
    # now defaults to fresh web AAG; opt that marker out explicitly rather than
    # mistaking the new default for an archive with no AAG applicability policy.
    run.manifest["frozen"].pop("aag_pipeline", None)
    if new_profile:
        run.manifest["frozen"]["aag_stage_profile"] = AAG_STAGE_PROFILE
    units = run.library.orientation("zone-grove", max_chars=6000)["units"]
    eid = units[0]["evidence_id"]
    page = plain_page()
    page.zone_id, page.name = "zone-grove", "The Grove"
    page.landmarks, page.story_invitations = [], []
    selection, plan, _ = plan_for(page, run.library, units)
    prepared = finalize_author_draft(draft_for(page, eid), prepared_plan=plan, selection=selection,
        library=run.library, offered_evidence_ids=set(run.library._records), lore_targets=[])
    try:
        result = review_guide(run, prepared_draft=prepared, selection=selection, prepared_plan=plan,
            basis=basis_for(run.library, units), max_turns=1)
        assert result.passed and len(requests) == 7
        for index, body in enumerate(requests):
            instruction = SOURCE_INSTRUCTION if index == 0 else READER_INSTRUCTION
            expected = POLICY + "\n\n" + instruction
            if new_profile:
                expected += "\n\n" + AAG_APPLICABILITY_INSTRUCTION
            assert body["instructions"] == expected
            packet = json.loads(body["input"][0]["content"])
            assert ("section_applicability" in packet) is new_profile
    finally:
        run.sources.close()
