"""Selected writing material changes delivery without rewriting historical proof."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_guide_aag_descriptive import AagRunner, aag_inputs
from test_guide_caption import make_run, saved_rows
from test_guide_descriptive import basis_inputs
from test_visual_evidence import _acquisition

from pipeline.research.guide_aag_caption import (
    AAG_DRAFT_CORE_V3,
    AAG_DRAFT_EXAMPLES_V3,
    AAG_DRAFT_INSTRUCTION_V3,
    PreparedAagCaptionV3,
    aag_caption_packet,
    aag_caption_policy_sha256,
    decode_aag_caption,
    draft_aag_caption,
    finalize_aag_caption,
    validate_aag_caption,
)
from pipeline.research.guide_aag_contracts import (
    AagObservationAssessmentV3,
    AagObservationProposalV3,
    DescriptiveResearchPackageV3,
    DescriptiveWriterBriefV2,
    build_aag_writer_brief,
    decode_aag_brief,
    decode_aag_package,
    validate_aag_assessment,
    validate_aag_brief,
    validate_aag_package,
    validate_aag_proposal,
)
from pipeline.research.guide_aag_research import research_aag_package
from pipeline.research.guide_caption import CaptionResult
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.library import SourceLibrary
from pipeline.research.runtime import digest
from pipeline.research.visual_evidence import (
    AagVisualObservationV1,
    ImageApplicabilityV1,
    ImageDeliveryItemV1,
    ImageDeliveryReceiptV1,
    applicability_digest,
)


class EditorialRunner(AagRunner):
    def __init__(self, library, *, selected=None, rejected=(), thin=False, material=False):
        super().__init__(library)
        self.selected = ["woodland"] if selected is None else selected
        self.rejected, self.thin, self.material = set(rejected), thin, material

    def phase(self, page, name, role, model, instruction, packet, **kwargs):
        if model not in {AagObservationProposalV3, AagObservationAssessmentV3}:
            return super().phase(page, name, role, model, instruction, packet, **kwargs)
        self.calls.append((name, role, deepcopy(packet), kwargs))
        originals = packet_original_records(packet)
        if model is AagObservationProposalV3:
            eid, row = next((eid, row) for eid, row in originals.items() if "green woodland" in row["text"])
            notes = []
            for key, quote in (("woodland", "a green woodland where keepers tend ancient trees"),
                    ("bell", "A bronze bell hangs from the gate."),
                    ("banner", "A red banner hangs above the bridge.")):
                start = row["text"].index(quote)
                notes.append({"key": key, "kind": "description", "text": key,
                    "spatial_scope": "The woodland only.", "evidence_spans": [{
                        "evidence_id": eid, "start": start, "end": start + len(quote), "text": quote}]})
            gaps = ([{"key": "limited", "field_path": "/at_a_glance/text",
                "explanation": "Only a limited descriptive basis is available.",
                "material": self.material, "evidence_ids": [eid]}] if self.thin or self.material else [])
            payload = model.model_validate({"notes": notes, "selected_note_keys": self.selected,
                "orientation": {"text": "Tended trees give the woodland its character.",
                    "note_keys": self.selected} if self.selected else None,
                "writer_gaps": gaps})
        else:
            payload = model.model_validate({"proposal_sha256": packet["proposal_sha256"],
                "frame_sha256": packet["frame_sha256"], "decisions": [{
                    "note_key": n["key"], "decision": "reject" if n["key"] in self.rejected else "approve",
                    "evidence_ids": [n["evidence_spans"][0]["evidence_id"]],
                    "reason": "The exact passage has checked support and scope."}
                    for n in packet["proposal"]["notes"]], "orientation_decision":
                    "approve" if packet["proposal"]["orientation"] else None, "writer_gaps": []})
        kwargs["semantic_validator"](payload, set(originals))
        return SimpleNamespace(payload=payload, actual_originals=originals,
            history=[{"role": "user", "content": json.dumps(packet)}],
            artifact_path="editorial/zone-grove/" + name + ".json", operation_id="op-" + name)


def editorial_inputs(**kwargs):
    rows = saved_rows()
    rows[0]["section_blocks"][0]["text"] += " A bronze bell hangs from the gate. A red banner hangs above the bridge."
    library = SourceLibrary(rows)
    basis, originals = basis_inputs(library)
    runner = EditorialRunner(library, **kwargs)
    package = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256="a" * 64, max_turns=2, semantic_version=3)
    return runner, package, build_aag_writer_brief(package, library=library) if package.ready else None


def test_only_the_explicit_selected_passages_reach_the_writer_with_full_meaning():
    runner, package, brief = editorial_inputs()
    assert isinstance(package, DescriptiveResearchPackageV3)
    assert isinstance(brief, DescriptiveWriterBriefV2)
    assert len(package.accepted_notes) == 3 and [n.key for n in brief.notes] == ["woodland"]
    packet = aag_caption_packet(brief)
    assert "bronze bell" not in json.dumps(packet) and "red banner" not in json.dumps(packet)
    assert "green woodland" in json.dumps(packet)  # Absent from the compressed note text.
    assert not {"frame", "assessment", "proposal", "writer_gaps", "excerpt_derivations"} & packet.keys()
    assert packet["orientation"]["note_keys"] == ["woodland"]
    assert decode_aag_package(package.model_dump(mode="json")) == package
    assert decode_aag_brief(brief.model_dump(mode="json")) == brief


def test_safety_exclusion_keeps_surviving_selection_without_substitution_or_stale_orientation():
    _, package, brief = editorial_inputs(selected=["banner", "woodland"], rejected=["banner"])
    assert package.selected_note_keys == ["woodland"]
    assert package.excluded_selected_keys == ["banner"]
    assert package.assessment.decisions[2].reason
    assert package.ready and [n.key for n in brief.notes] == ["woodland"]
    assert package.accepted_orientation is None and brief.orientation is None
    assert "bell" not in package.selected_note_keys


def test_selection_order_is_preserved():
    _, package, brief = editorial_inputs(selected=["banner", "woodland"])
    assert package.selected_note_keys == ["banner", "woodland"]
    assert [n.key for n in brief.notes] == ["banner", "woodland"]


def test_all_selected_rejected_does_not_fall_back_to_approved_unselected_candidates():
    runner, package, brief = editorial_inputs(rejected=["woodland"])
    assert not package.ready and brief is None
    assert {n.key for n in package.accepted_notes} == {"bell", "banner"}
    assert package.writer_gaps[-1].material
    assert len(runner.calls) == 2


@pytest.mark.parametrize("material", [False, True])
def test_safe_thin_is_draftable_but_true_material_gap_stops(material):
    runner, package, brief = editorial_inputs(thin=True, material=material)
    assert package.ready is not material
    if material:
        assert brief is None and len(runner.calls) == 2
    else:
        caption = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
        assert caption.ready and isinstance(caption, PreparedAagCaptionV3)
        assert decode_aag_caption(caption.model_dump(mode="json")) == caption
        validate_aag_caption(caption, library=runner.library)
        assert "limited" not in json.dumps(runner.calls[-1][2])


@pytest.mark.parametrize("fault", ["duplicate", "unknown", "orientation", "span", "visual"])
def test_invalid_selection_or_literal_proof_is_rejected(fault):
    runner, package, _ = editorial_inputs()
    proposal = package.proposal.model_copy(deep=True)
    if fault == "duplicate":
        proposal.selected_note_keys.append("woodland")
    elif fault == "unknown":
        proposal.selected_note_keys.append("missing")
    elif fault == "orientation":
        proposal.orientation.note_keys.append("bell")
    elif fault == "span":
        proposal.notes[0].evidence_spans[0].text = "X" + proposal.notes[0].evidence_spans[0].text[1:]
    else:
        proposal.notes[0].visual_observation_ids = ["unavailable"]
    with pytest.raises(ValueError):
        validate_aag_proposal(proposal, originals=packet_original_records(package.model_dump(mode="json")))


@pytest.mark.parametrize("fault", ["selection", "exclusion", "orientation"])
def test_self_consistent_package_rehash_cannot_change_checked_projection(fault):
    runner, package, _ = editorial_inputs()
    changed = package.model_copy(deep=True)
    if fault == "selection":
        changed.selected_note_keys.append("bell")
    elif fault == "exclusion":
        changed.excluded_selected_keys.append("bell")
    else:
        changed.accepted_orientation.text = "A fabricated relation."
    changed.package_sha256 = digest(changed.model_dump(mode="json", exclude={"package_sha256"}))
    with pytest.raises(ValueError):
        validate_aag_package(changed, library=runner.library)


def test_caption_binding_rejects_mutation_and_a_foreign_brief():
    runner, package, brief = editorial_inputs()
    caption = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    changed = caption.model_copy(deep=True)
    changed.result.text = "A different portrait fills the page."
    changed.result_sha256 = digest(changed.result.model_dump(mode="json"))
    changed.component_sha256 = digest(changed.model_dump(mode="json", exclude={"component_sha256"}))
    with pytest.raises(ValueError):
        validate_aag_caption(changed, library=runner.library)
    foreign = brief.model_copy(deep=True)
    foreign.notes.reverse()
    foreign.orientation.text = "An invented suggestion."
    with pytest.raises(ValueError):
        validate_aag_brief(foreign, package=package, library=runner.library)


def test_historical_models_and_prompt_hash_keep_their_exact_old_defaults():
    runner, package, brief = aag_inputs()
    before = package.model_dump_json()
    caption = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    assert package.model_dump_json() == before
    assert "selected_note_keys" not in before and "visual_observation_ids" not in before
    assert "orientation" not in brief.model_dump(mode="json")
    assert caption.schema_version == "prepared_aag_caption.v2"
    assert aag_caption_policy_sha256(2) == "b77aeff745b696681a21254076d8c9ed83620bf207bcbf72f2ca5f3df9cce0f1"
    validate_aag_caption(decode_aag_caption(caption.model_dump(mode="json")), library=runner.library)


def test_new_core_and_fictional_demonstrations_are_separate_from_mechanics():
    assert len(AAG_DRAFT_CORE_V3.split()) == 125
    assert "Reeds taller than a traveller" in AAG_DRAFT_EXAMPLES_V3
    assert "Manuscripts ride between them in baskets on ropes." in AAG_DRAFT_EXAMPLES_V3
    assert AAG_DRAFT_INSTRUCTION_V3.count("Return the supplied page_id") == 1
    runner, package, brief = editorial_inputs()
    draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    assert aag_caption_packet(brief)["caption_policy"] == "aag_description_writer.v3"


def test_new_models_cross_the_real_wire_and_replay_exact_writer_request(tmp_path, monkeypatch):
    import test_guide_caption

    rows = saved_rows()
    rows[0]["section_blocks"][0]["text"] += " A bronze bell hangs from the gate. A red banner hangs above the bridge."
    monkeypatch.setattr(test_guide_caption, "saved_rows", lambda: deepcopy(rows))
    requests, holder = [], {}

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        models = {"submit_aag_descriptive_notes": AagObservationProposalV3,
            "submit_aag_descriptive_check": AagObservationAssessmentV3,
            "submit_guide_caption": CaptionResult}
        terminal = next(tool["name"] for tool in body["tools"] if tool["name"] in models)
        fake = EditorialRunner(holder["run"].library)
        payload = fake.phase("zone-grove", "fake", "fake", models[terminal], "", packet,
            source_tools=False, semantic_validator=lambda p, ids: None).payload
        return httpx.Response(200, json={"id": f"editorial-{len(requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal,
                "arguments": payload.model_dump_json(), "call_id": f"call-{len(requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 200}})

    run = holder["run"] = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        package = research_aag_package(run, basis, accepted_originals=originals,
            seed_sha256="a" * 64, max_turns=1, semantic_version=3)
        brief = build_aag_writer_brief(package, library=run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        assert caption.ready and len(requests) == 3
        assert "bronze bell" not in json.dumps(json.loads(requests[-1]["input"][0]["content"]))
        assert AAG_DRAFT_INSTRUCTION_V3.replace("{place}", brief.page_name) in requests[-1]["instructions"]
        assert draft_aag_caption(run, package=package, brief=brief, max_turns=1) == caption
        assert len(requests) == 3
    finally:
        run.sources.close()


def test_visual_only_caption_uses_typed_pointer_and_never_fabricates_text_originals(tmp_path):
    # Mock acquisition/receipts test typed closure only. Native pixel qualification and
    # operation authentication have separate integration tests and are not inferred here.
    runner, original, _ = editorial_inputs()
    value = original.model_dump(mode="json", exclude={"package_sha256"})
    eid = next(iter(packet_original_records(value)))
    acquisition, store, _ = _acquisition(tmp_path)
    asset = acquisition.acquire("File:Test.png", operation_id="caption-image-test")
    runner.library.store = store
    metadata_ref = "metadata:" + asset.metadata_sha256 + "#/query/pages/0/revisions/0/slots/main/content"
    app = ImageApplicabilityV1(image_id=asset.id, frame_sha256=original.frame_sha256,
        depiction_key=original.depiction_key, subject="The Grove", spatial_scope="This view only.",
        location_evidence_ids=[eid], depiction_evidence_ids=[metadata_ref], opening_evidence_ids=[eid],
        status="qualified", reason="Mock source fixture, not a native scene judgment.")
    observation = AagVisualObservationV1(id="grove-view", image_ids=[asset.id],
        text="A teal rectangle fills the view.", subject="The Grove", spatial_scope="This view only.",
        use_qualification="No regional prevalence is implied.",
        applicability_sha256=applicability_digest([asset.id], [app]))
    note = value["proposal"]["notes"][0]
    note.update(text="The teal view.", evidence_spans=[], visual_observation_ids=[observation.id])
    value["proposal"]["visual_observations"] = [observation.model_dump(mode="json")]
    value["assessment"]["proposal_sha256"] = digest(value["proposal"])
    value["assessment"]["decisions"][0].update(evidence_ids=[], visual_observation_ids=[observation.id])
    value["accepted_notes"][0] = deepcopy(note)
    value.update(visual_observations=[observation.model_dump(mode="json")],
        image_assets=[asset.model_dump(mode="json")], image_applicabilities=[app.model_dump(mode="json")],
        image_deliveries=[ImageDeliveryReceiptV1(run_id=origin.run_id,
            operation_id=origin.operation_id, role="zone-grove-" + origin.role,
            request_fingerprint="e" * 64, attachments=[ImageDeliveryItemV1(ordinal=1,
                asset_id=asset.id, bytes_sha256=asset.bytes_sha256, byte_length=asset.byte_length,
                mime_type=asset.mime_type, width=asset.width, height=asset.height,
                retained_path="input-images/grove.png")]).model_dump(mode="json")
            for origin in original.origins])
    package = decode_aag_package({**value, "package_sha256": digest(value)})
    brief = build_aag_writer_brief(package, library=runner.library)
    assert not brief.source_records and brief.visual_observations == [observation]
    packet = aag_caption_packet(brief)
    result = CaptionResult(page_id=brief.page_id, assignment_sha256=brief.brief_sha256,
        text="A teal rectangle fills the view.", evidence_ids=[observation.id], lore_links=[],
        writer_gaps=[], private_rationale="Describes the checked mock-source observation.")
    phase = SimpleNamespace(payload=result, actual_originals={},
        history=[{"role": "user", "content": json.dumps(packet)}],
        artifact_path="editorial/zone-grove/synthetic-writer.json", operation_id="synthetic-writer")
    caption = finalize_aag_caption(phase, package=package, brief=brief, library=runner.library)
    assert caption.original_delivery["evidence_ids"] == []
    assert caption.field_evidence[0].evidence_ids == [observation.id]
    assert caption.field_sources["/at_a_glance/text"][0].locator.startswith("image:" + asset.bytes_sha256)
    assert packet_original_records(packet) == {}
    changed = caption.model_copy(deep=True)
    changed.field_sources["/at_a_glance/text"] = []
    changed.component_sha256 = digest(changed.model_dump(mode="json", exclude={"component_sha256"}))
    with pytest.raises(ValueError, match="field sources"):
        validate_aag_caption(changed, library=runner.library)


@pytest.mark.parametrize("fault", ["explanation", "material", "evidence_ids"])
def test_assessment_rejects_rewritten_owner_gap_before_terminal_acceptance(fault):
    _, package, _ = editorial_inputs(thin=True)
    assessment = package.assessment.model_copy(deep=True)
    gap = package.proposal.writer_gaps[0].model_copy(deep=True)
    if fault == "explanation":
        gap.explanation = "A paraphrase of the existing owner's limitation."
    elif fault == "material":
        gap.material = True
    else:
        gap.evidence_ids = []
    assessment.writer_gaps = [gap]
    with pytest.raises(ValueError, match="rewrote a source-owner gap: limited"):
        validate_aag_assessment(assessment, proposal=package.proposal,
            frame_sha256=package.frame_sha256,
            originals=packet_original_records(package.model_dump(mode="json")))


def test_assessment_can_repeat_exact_owner_gap_or_add_distinct_finding():
    _, package, _ = editorial_inputs(thin=True)
    originals = packet_original_records(package.model_dump(mode="json"))
    assessment = package.assessment.model_copy(deep=True)
    assessment.writer_gaps = [package.proposal.writer_gaps[0].model_copy(deep=True)]
    validate_aag_assessment(assessment, proposal=package.proposal,
        frame_sha256=package.frame_sha256, originals=originals)
    assessment.writer_gaps.append(package.proposal.writer_gaps[0].model_copy(update={"key": "independent-limit"}))
    validate_aag_assessment(assessment, proposal=package.proposal,
        frame_sha256=package.frame_sha256, originals=originals)


def test_real_checker_phase_corrects_gap_conflict_within_existing_allowance(tmp_path, monkeypatch):
    import test_guide_caption

    rows = saved_rows()
    rows[0]["section_blocks"][0]["text"] += " A bronze bell hangs from the gate. A red banner hangs above the bridge."
    monkeypatch.setattr(test_guide_caption, "saved_rows", lambda: deepcopy(rows))
    requests, holder = [], {}
    check_count = 0

    def provider(request):
        nonlocal check_count
        body = json.loads(request.content)
        requests.append(body)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        models = {"submit_aag_descriptive_notes": AagObservationProposalV3,
            "submit_aag_descriptive_check": AagObservationAssessmentV3,
            "submit_guide_caption": CaptionResult}
        terminal = next(tool["name"] for tool in body["tools"] if tool["name"] in models)
        fake = EditorialRunner(holder["run"].library, thin=True)
        payload = fake.phase("zone-grove", "fake", "fake", models[terminal], "", packet,
            source_tools=False, semantic_validator=lambda p, ids: None).payload
        if terminal == "submit_aag_descriptive_check":
            check_count += 1
            if check_count == 1:
                gap = deepcopy(packet["proposal"]["writer_gaps"][0])
                gap["explanation"] = "A paraphrase of the original nonmaterial limitation."
                payload = models[terminal].model_validate({**payload.model_dump(mode="json"), "writer_gaps": [gap]})
            else:
                feedback = [json.loads(item["output"]) for item in body["input"]
                    if item.get("type") == "function_call_output"]
                assert any(item.get("status") == "invalid_request" and "source-owner gap: limited" in item.get("error", "")
                    for item in feedback)
        return httpx.Response(200, json={"id": f"gap-protocol-{len(requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal,
                "arguments": payload.model_dump_json(), "call_id": f"call-{len(requests)}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 200}})

    run = holder["run"] = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        package = research_aag_package(run, basis, accepted_originals=originals,
            seed_sha256="a" * 64, max_turns=1, check_max_turns=2, semantic_version=3)
        assert check_count == 2 and package.ready
        assert package.writer_gaps == package.proposal.writer_gaps
        assert package.assessment.writer_gaps == []
        brief = build_aag_writer_brief(package, library=run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        assert caption.ready and len(requests) == 4
        assert run.state.data["counters"]["zone-grove-boundary"] == 2
        artifact = json.loads((run.directory / package.origins[1].artifact_path).read_bytes())
        results = [json.loads(item["output"]) for item in artifact["history"] if item.get("type") == "function_call_output"]
        assert results[-1]["status"] == "accepted"
        assert sum(item.get("status") == "invalid_request" for item in results) == 1
    finally:
        run.sources.close()
