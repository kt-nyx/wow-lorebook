"""New descriptive research and the thin writer view keep separate responsibilities."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_guide_caption import make_run, saved_rows
from test_guide_descriptive import basis_inputs

from pipeline.research.guide_aag_caption import (
    AAG_DRAFT_INSTRUCTION,
    PreparedAagCaptionV2,
    aag_caption_packet,
    authenticate_aag_caption,
    draft_aag_caption,
    validate_aag_caption,
)
from pipeline.research.guide_aag_contracts import (
    AagObservationAssessmentV2,
    AagObservationProposalV2,
    aag_review_originals,
    build_aag_writer_brief,
    phase_origin,
    validate_aag_brief,
    validate_aag_package,
)
from pipeline.research.guide_aag_research import research_aag_package
from pipeline.research.guide_caption import CaptionResult
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.library import SourceLibrary


class AagRunner:
    config = SimpleNamespace(editorial_input_target=12000)
    run_id = "aag-test"

    def __init__(self, library, *, reject=False, fault=None):
        self.library, self.reject, self.fault = library, reject, fault
        self.calls = []

    def phase(self, page, name, role, model, instruction, packet, **kwargs):
        self.calls.append((name, role, deepcopy(packet), kwargs))
        originals = packet_original_records(packet)
        if model is AagObservationProposalV2:
            eid, row = next((eid, row) for eid, row in originals.items() if "green woodland" in row["text"])
            quote = "a green woodland where keepers tend ancient trees"
            start = row["text"].index(quote)
            payload = model.model_validate({"notes": [{"key": "woodland", "kind": "description",
                "text": "Green woodland of ancient trees tended by keepers.",
                "spatial_scope": "The woodland, not an interior.", "evidence_spans": [{
                    "evidence_id": eid, "start": start, "end": start + len(quote), "text": quote}]}],
                "writer_gaps": []})
            if self.fault == "wrong-span":
                payload.notes[0].evidence_spans[0].start += 1
        elif model is AagObservationAssessmentV2:
            payload = model.model_validate({"proposal_sha256": packet["proposal_sha256"],
                "frame_sha256": packet["frame_sha256"], "decisions": [{"note_key": "woodland",
                    "decision": "reject" if self.reject else "approve",
                    "evidence_ids": [packet["proposal"]["notes"][0]["evidence_spans"][0]["evidence_id"]],
                    "reason": "Literal descriptive scope and representation are supported."}], "writer_gaps": []})
        elif model is CaptionResult:
            payload = model.model_validate({"page_id": page, "assignment_sha256": packet["assignment_sha256"],
                "text": "Ancient trees fill a green woodland tended by quiet keepers.",
                "evidence_ids": list(originals), "lore_links": [], "writer_gaps": [],
                "private_rationale": "Tended ancient trees support a cared-for woodland impression."})
        else:
            raise AssertionError(model)
        kwargs["semantic_validator"](payload, set(originals))
        actual = {**packet, **({"source_discovery_leads": [{"document_id": "lead-only"}]}
            if kwargs["source_tools"] else {})}
        return SimpleNamespace(payload=payload, actual_originals=originals,
            history=[{"role": "user", "content": json.dumps(actual)}],
            artifact_path="editorial/zone-grove/" + name + ".json", operation_id="op-" + name)


def aag_inputs(*, reject=False, fault=None):
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    runner = AagRunner(library, reject=reject, fault=fault)
    package = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256="a" * 64, max_turns=2)
    brief = build_aag_writer_brief(package, library=library) if package.ready else None
    return runner, package, brief


def test_brief_crops_real_originals_and_removes_private_time_plot_and_metadata():
    runner, package, brief = aag_inputs()
    assert package.ready and brief is not None
    packet = aag_caption_packet(brief)
    assert not {"frame", "checked_opening", "constraints", "entry_situation", "excerpt_derivations",
        "proposal", "assessment", "writer_gaps"} & packet.keys()
    assert "later fire" in json.dumps(package.model_dump(mode="json"))
    assert "later fire" not in json.dumps(packet)
    assert all(set(row) == {"evidence_id", "document_id", "text", "start", "end"}
        for row in packet["source_records"])
    for binding in brief.excerpt_derivations:
        parent = runner.library.record(binding.parent_evidence_id)
        crop = runner.library.record(binding.evidence_id)
        assert crop["text"] == parent["text"][binding.start:binding.end]
        assert crop["pointer"] is not None
    assert runner.calls[0][3]["source_tools"] and not runner.calls[1][3]["source_tools"]


def test_new_writer_uses_only_new_short_policy_and_prepared_private_package_roundtrips():
    runner, package, brief = aag_inputs()
    caption = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    assert caption.ready and caption.package == package and caption.brief == brief
    assert runner.calls[-1][3]["policy_profile"] == "aag_draft"
    validate_aag_caption(PreparedAagCaptionV2.model_validate_json(caption.model_dump_json()), library=runner.library)
    assert caption.assignment_sha256 == brief.brief_sha256
    changed = caption.model_copy(deep=True)
    changed.result.text = "An entirely different description."
    with pytest.raises(ValueError):
        validate_aag_caption(changed, library=runner.library)


def test_literal_crop_and_checker_frame_are_bindings_not_cached_suggestions():
    with pytest.raises(ValueError, match="span"):
        aag_inputs(fault="wrong-span")
    runner, package, brief = aag_inputs()
    changed = brief.model_copy(deep=True)
    changed.notes[0].text = "A blackened desert."
    with pytest.raises(ValueError, match="differs"):
        validate_aag_brief(changed, package=package, library=runner.library)
    changed_package = package.model_copy(deep=True)
    changed_package.accepted_notes[0].text = "A blackened desert."
    with pytest.raises(ValueError):
        validate_aag_package(changed_package, library=runner.library)


def test_rejected_notes_are_not_promoted_and_full_review_originals_stay_canonical():
    runner, package, brief = aag_inputs(reject=True)
    assert not package.ready and brief is None and not package.accepted_notes
    runner, package, brief = aag_inputs()
    originals = aag_review_originals(package, brief, library=runner.library)
    assert set(packet_original_records(brief.model_dump(mode="json"))) <= originals.keys()
    assert any("later fire" in row["text"] for row in originals.values())


def test_revision_is_explicit_same_brief_and_does_not_change_initial_generation():
    runner, package, brief = aag_inputs()
    first = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    assert "revision_guidance" not in runner.calls[-1][2]
    revised = draft_aag_caption(runner, package=package, brief=brief, max_turns=1,
        previous=first, feedback=["Improve the flow without changing the supported description."])
    assert revised.brief == first.brief and revised.package == first.package
    assert revised.producer.phase_input_sha256 != first.producer.phase_input_sha256
    assert runner.calls[-1][2]["revision_guidance"]["previous_text"] == first.result.text


def test_mixed_original_keeps_literal_description_without_neighbors_or_header_metadata():
    rows = saved_rows()
    rows[0]["section_blocks"][0]["text"] += " Later, a secret ruler burns every tree."
    library = SourceLibrary(rows)
    basis, originals = basis_inputs(library)
    runner = AagRunner(library)
    package = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256="a" * 64, max_turns=1)
    brief = build_aag_writer_brief(package, library=library)
    packet = aag_caption_packet(brief)
    encoded = json.dumps(packet)
    assert "secret ruler" not in encoded and "burns every tree" not in encoded
    assert "headings" not in encoded and "https://" not in encoded and "context_spans" not in encoded
    assert "secret ruler" in json.dumps(package.model_dump(mode="json"))


def test_safe_alias_does_not_disclose_target_identity_through_url_or_other_labels():
    from pipeline.research.guide_authoring import ApprovedLoreTarget

    rows = saved_rows()
    rows[0]["name"] = "Hidden Ruler"
    rows[0]["url"] = "https://warcraft.wiki.gg/wiki/Hidden_Ruler"
    rows[0]["section_blocks"][0]["text"] += " The talking skull rests nearby."
    library = SourceLibrary(rows)
    basis, originals = basis_inputs(library)
    runner = AagRunner(library)
    eid = next(eid for eid, row in originals.items() if "green woodland" in row["text"])
    # Canonical title has an ordinary source-header witness. It remains private:
    # only an explicitly described safe alias is eligible as writer material.
    target = ApprovedLoreTarget(id="hidden-ruler", wiki_url=rows[0]["url"],
        evidence_ids=[eid], labels=["Hidden Ruler"])
    package = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256="a" * 64, max_turns=1, approved_lore_targets=[target])
    brief = build_aag_writer_brief(package, library=library)
    assert not brief.approved_lore_targets
    assert "Hidden_Ruler" not in json.dumps(aag_caption_packet(brief))


def test_bounded_reconsideration_returns_exact_research_feedback_and_proof_to_fresh_checker():
    runner, prior, _ = aag_inputs(reject=True)
    before = prior.model_dump_json()
    original_calls = len(runner.calls)
    runner.reject = False
    result = research_aag_package(runner, basis_inputs(runner.library)[0],
        accepted_originals=packet_original_records(prior.model_dump(mode="json")),
        seed_sha256=prior.seed_sha256, max_turns=3, check_max_turns=1,
        phase_prefix="guide-aag-research-reconsider-1", prior_package=prior,
        feedback=["Reconsider the descriptive basis using the exact independent rejection and source scope."])
    assert prior.model_dump_json() == before and result.ready
    assert len(runner.calls) == original_calls + 2
    source, checker = runner.calls[-2:]
    assert source[0] == "guide-aag-research-reconsider-1"
    assert checker[0] == "guide-aag-research-reconsider-1-check"
    assert source[3]["source_tools"] and not checker[3]["source_tools"]
    assert source[3]["max_turns"] == 3 and checker[3]["max_turns"] == 1
    for call in (source, checker):
        packet = call[2]
        context = packet["descriptive_reconsideration"]
        assert context["previous_proposal"] == prior.proposal.model_dump(mode="json")
        assert context["previous_assessment"] == prior.assessment.model_dump(mode="json")
        assert context["previous_writer_gaps"] == [g.model_dump(mode="json") for g in prior.writer_gaps]
        assert context["previous_package_sha256"] == prior.package_sha256
        delivered = packet_original_records(packet)
        for note in prior.proposal.notes:
            assert all(span.evidence_id in delivered for span in note.evidence_spans)
        assert not {"caption", "previous_text", "manuscript", "prepared_body"} & packet.keys()
    assert result.origins != prior.origins
    brief = build_aag_writer_brief(result, library=runner.library)
    assert "descriptive_reconsideration" not in aag_caption_packet(brief)


@pytest.mark.parametrize("fault", ["same-phase", "other-seed", "no-feedback", "other-frame"])
def test_reconsideration_does_not_overwrite_prior_native_work_or_change_authority(fault):
    runner, prior, _ = aag_inputs(reject=True)
    basis = basis_inputs(runner.library)[0]
    args = {"seed_sha256": prior.seed_sha256, "phase_prefix": "guide-aag-research-reconsider-1",
        "feedback": ["Check the exact prior research decision."], "prior_package": prior}
    if fault == "same-phase":
        args["phase_prefix"] = "guide-aag-research"
    elif fault == "other-seed":
        args["seed_sha256"] = "b" * 64
    elif fault == "no-feedback":
        args["feedback"] = []
    else:
        basis.brief.depiction.label = "A different checked depiction"
    before_calls = len(runner.calls)
    with pytest.raises(ValueError):
        research_aag_package(runner, basis, accepted_originals=packet_original_records(
            prior.model_dump(mode="json")), max_turns=1, **args)
    assert len(runner.calls) == before_calls


def test_real_phase_profiles_replay_and_unverified_native_import_rejected(tmp_path):
    from pipeline.research.guide_correction_inputs import ParentInputProblem
    from pipeline.research.guide_owner_inputs import _current_root
    from pipeline.research.guide_prompts import AAG_DRAFT_BASE_POLICY, CAPTION_BASE_POLICY

    requests = []
    holder = {}

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        packet = json.loads(next(i["content"] for i in body["input"] if i.get("role") == "user"))
        terminals = {"submit_aag_descriptive_notes": AagObservationProposalV2,
            "submit_aag_descriptive_check": AagObservationAssessmentV2, "submit_guide_caption": CaptionResult}
        terminal = next(t["name"] for t in body["tools"] if t["name"] in terminals)
        fake = AagRunner(holder["run"].library)
        result = fake.phase("zone-grove", "fake", "fake", terminals[terminal], "", packet,
            source_tools=False, semantic_validator=lambda p, ids: None).payload
        return httpx.Response(200, json={"id": f"aag-native-{len(requests)}", "status": "completed",
            "output": [{"type": "function_call", "name": terminal, "arguments": result.model_dump_json(),
                "call_id": f"call-{len(requests)}"}], "usage": {"input_tokens": 1000, "output_tokens": 200}})

    run = holder["run"] = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        package = research_aag_package(run, basis, accepted_originals=originals,
            seed_sha256="a" * 64, max_turns=1)
        brief = build_aag_writer_brief(package, library=run.library)
        caption = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        # ScriptedCodex deliberately has no native-process receipts. Host replay
        # is valid, but this must not become authenticated saved-research input.
        with pytest.raises(ParentInputProblem, match="native_delivery_unverified"):
            authenticate_aag_caption(caption, root=_current_root(run), library=run.library)
        assert requests[-1]["instructions"] == AAG_DRAFT_BASE_POLICY + "\n\n" + AAG_DRAFT_INSTRUCTION
        assert CAPTION_BASE_POLICY not in requests[-1]["instructions"]
        replay = draft_aag_caption(run, package=package, brief=brief, max_turns=1)
        assert replay == caption and len(requests) == 3
    finally:
        run.sources.close()


def test_origin_rebuild_uses_real_cold_phase_interface_without_live_only_attributes():
    from pipeline.research.guide_correction_inputs import _Phase

    runner, package, brief = aag_inputs()
    caption = draft_aag_caption(runner, package=package, brief=brief, max_turns=1)
    packet = runner.calls[-1][2]
    history = ({"role": "user", "content": json.dumps(packet)},)
    artifact = {"header": {"model_operation_id": caption.producer.operation_id},
        "payload": caption.result.model_dump(mode="json"), "history": list(history)}
    cold = _Phase(None, caption.producer.artifact_path, artifact, packet,
        frozenset(packet_original_records(packet)), history)
    assert not hasattr(cold, "artifact_path")
    assert not hasattr(cold, "operation_id") and not hasattr(cold, "payload")
    origin = phase_origin(cold, role="writer", packet=packet, run_id=runner.run_id)
    assert origin.artifact_path == caption.producer.artifact_path
    assert origin.operation_id == caption.producer.operation_id
    assert origin.output_sha256 == caption.producer.output_sha256
    assert origin.phase_input_sha256 == caption.producer.phase_input_sha256
    assert origin.original_delivery == caption.original_delivery
    changed = {**packet, "page_name": "Another place"}
    with pytest.raises(ValueError, match="actual native input"):
        phase_origin(cold, role="writer", packet=changed, run_id=runner.run_id)
