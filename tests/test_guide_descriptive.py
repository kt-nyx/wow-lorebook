"""Caption observations arise from source phases, not supplied pilot impressions."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from test_guide_caption import inputs as caption_inputs
from test_guide_caption import make_run, saved_rows
from test_guide_entries import basis_for

from pipeline.research.guide_authoring import WriterGap
from pipeline.research.guide_caption import CAPTION_FIELD
from pipeline.research.guide_delivery import original_delivery_receipt, packet_original_records
from pipeline.research.guide_descriptive import (
    CaptionObservationAssessment,
    CaptionObservationProposal,
    research_caption_observations,
)
from pipeline.research.guide_models import GuideBoundaryCheckPayload
from pipeline.research.library import SourceLibrary
from pipeline.research.projection import PageMetadata
from pipeline.research.runtime import ResearchRuntimeError, digest


def basis_inputs(library):
    values = caption_inputs(library)
    basis = basis_for(library, PageMetadata("zone-grove", "zone", "The Grove", "https://warcraft.wiki.gg/wiki/The_Grove"))
    brief = basis.brief.model_copy(update={"depiction": values["checked_opening"]}, deep=True)
    boundary = GuideBoundaryCheckPayload.model_validate(values["boundary"].model_dump(mode="json"))
    basis = replace(basis, brief=brief, boundary=boundary,
        research=basis.research.model_copy(update={"brief": brief}, deep=True))
    return basis, values["accepted_originals"]


def proposal_for(packet):
    originals = packet_original_records(packet)
    proof = next(eid for eid, row in originals.items() if "green woodland" in row["text"])
    return CaptionObservationProposal.model_validate({"observations": [{"key": "living-woodland",
        "statement": "Ancient trees and their continuing care shape this woodland.",
        "spatial_scope": "The woodland in the subject region, without implied interiors.",
        "temporal_scope": "The checked local opening.", "eligibility_reason": "Direct original description in this frame.",
        "evidence_ids": [proof]}], "writer_gaps": []})


def assessment_for(packet, *, decision="approve"):
    proof = packet["proposal"]["observations"][0]["evidence_ids"]
    return CaptionObservationAssessment.model_validate({"proposal_sha256": packet["proposal_sha256"],
        "frame_sha256": packet["frame_sha256"], "decisions": [{"observation_key": "living-woodland",
            "decision": decision, "evidence_ids": proof, "reason": "Checked original scope and source qualification."}],
        "writer_gaps": []})


class Runner:
    config = SimpleNamespace(editorial_input_target=12000)

    def __init__(self, library, *, reject=False, fault=None):
        self.library, self.reject, self.fault = library, reject, fault
        self.calls = []

    def phase(self, page, name, role, model, instruction, packet, **kwargs):
        self.calls.append((name, role, deepcopy(packet), kwargs))
        payload = proposal_for(packet) if model is CaptionObservationProposal else assessment_for(packet,
            decision="reject" if self.reject else "approve")
        originals = packet_original_records(packet)
        if self.fault == "cached-proof" and model is CaptionObservationProposal:
            payload.observations[0].evidence_ids = [next(eid for eid, row in self.library._records.items()
                if "old visitor" in row["text"])]
            originals.pop(payload.observations[0].evidence_ids[0], None)
        elif self.fault == "stale-frame" and model is CaptionObservationAssessment:
            payload.frame_sha256 = "c" * 64
        elif self.fault == "stale-proposal" and model is CaptionObservationAssessment:
            payload.proposal_sha256 = "c" * 64
        elif self.fault == "duplicate-check" and model is CaptionObservationAssessment:
            payload.decisions.append(payload.decisions[0].model_copy(deep=True))
        elif self.fault == "wrong-gap-field" and model is CaptionObservationProposal:
            payload.writer_gaps = [WriterGap(key="bad", field_path="/currently/text", explanation="Wrong role",
                material=True, evidence_ids=[])]
        kwargs["semantic_validator"](payload, set(originals))
        if self.fault == "missing-check-delivery" and model is CaptionObservationAssessment:
            originals = {}
        actual_packet = {**deepcopy(packet), **({"source_discovery_leads": [{"document_id": "discovery-only"}]}
            if kwargs["source_tools"] else {})}
        return SimpleNamespace(payload=payload, actual_originals=originals,
            history=[{"role": "user", "content": json.dumps(actual_packet)}],
            artifact_path="editorial/zone-grove/" + name + ".json", operation_id="op-" + name)


def test_source_led_packet_excludes_history_inventory_and_check_receives_only_necessary_originals():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    before = deepcopy(originals)
    runner = Runner(library)
    result = research_caption_observations(runner, basis, accepted_originals=originals, max_turns=2)
    assert len(runner.calls) == 2
    source, check = runner.calls
    assert source[1] == "zone-grove-research" and source[3]["source_tools"]
    assert check[1] == "zone-grove-boundary" and not check[3]["source_tools"]
    assert source[3]["max_turns"] == check[3]["max_turns"] == 2
    assert not {"accounts", "brief", "safe_material_to_retain", "prepared_plan", "landmarks", "writer_context",
        "previous_caption", "page", "manuscript"} & source[2].keys()
    assert "observations" not in source[2] and "proposal" not in source[2]
    check_originals = packet_original_records(check[2])
    assert not any("old visitor" in row["text"] for row in check_originals.values())
    assert result.assignment is not None and result.accepted_observation_keys == ["living-woodland"]
    assert result.assignment.observations == result.proposal.observations
    assert result.assignment.checked_boundary_sha256 == digest(basis.boundary.model_dump(mode="json"))
    assert [origin.role for origin in result.origins] == ["source", "independent_check"]
    assert result.origins[1].original_delivery == original_delivery_receipt(check_originals)
    assert originals == before


def test_rejected_observation_cannot_be_rewritten_or_promoted_to_assignment():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    result = research_caption_observations(Runner(library, reject=True), basis,
        accepted_originals=originals, max_turns=1)
    assert result.assignment is None and not result.accepted_observation_keys
    assert result.writer_gaps[0].material and result.writer_gaps[0].field_path == CAPTION_FIELD
    assert result.proposal.observations[0].statement == "Ancient trees and their continuing care shape this woodland."


@pytest.mark.parametrize("fault", ["cached-proof", "stale-frame", "stale-proposal", "duplicate-check",
                                  "wrong-gap-field", "missing-check-delivery"])
def test_unread_proof_changed_frame_and_cross_field_authority_are_rejected(fault):
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    with pytest.raises(ValueError):
        research_caption_observations(Runner(library, fault=fault), basis, accepted_originals=originals, max_turns=1)


def test_unread_owner_opening_does_not_become_authorized_from_library_cache():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    originals.pop(basis.boundary.entry_basis_evidence_ids[0])
    with pytest.raises(ValueError, match="accepted source owner"):
        research_caption_observations(Runner(library), basis, accepted_originals=originals, max_turns=1)


def test_caption_source_return_delivers_new_proof_to_both_source_and_independent_check():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    key, record = next((key, row) for key, row in originals.items() if "old visitor" in row["text"])
    request = {"field_path": CAPTION_FIELD, "findings": [{"evidence_ids": [key],
        "explanation": "Reconsider the supplied description's actual scope."}]}
    runner = Runner(library)
    result = research_caption_observations(runner, basis, accepted_originals=originals,
        max_turns=1, correction_request=request, correction_originals={key: record},
        phase_prefix="guide-caption-observations-repair-0")
    assert result.assignment is not None
    for _, _, packet, _ in runner.calls:
        assert packet_original_records(packet)[key] == record
        assert packet["correction_request"] == request
        assert "prior_manuscript" not in packet and "prepared_plan" not in packet


def test_caption_source_return_rejects_cached_but_undelivered_proof_before_dispatch():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    key, record = next((key, row) for key, row in originals.items() if "old visitor" in row["text"])
    originals.pop(key)
    runner = Runner(library)
    with pytest.raises(ValueError, match="accepted source return"):
        research_caption_observations(runner, basis, accepted_originals=originals, max_turns=1,
            correction_request={"field_path": CAPTION_FIELD, "evidence_ids": [key]}, correction_originals={key: record})
    assert not runner.calls


def test_individually_supported_observations_do_not_override_material_basis_purpose_gap():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)

    class PurposeGapRunner(Runner):
        def phase(self, *args, **kwargs):
            phase = super().phase(*args, **kwargs)
            if isinstance(phase.payload, CaptionObservationAssessment):
                phase.payload.writer_gaps = [WriterGap(key="representative-perspective", field_path=CAPTION_FIELD,
                    explanation="These locally accurate observations do not establish what the place as a whole is like.",
                    material=True, evidence_ids=list(phase.payload.decisions[0].evidence_ids))]
            return phase

    result = research_caption_observations(PurposeGapRunner(library), basis,
        accepted_originals=originals, max_turns=1)
    assert all(row.decision == "approve" for row in result.assessment.decisions)
    assert result.assignment is None
    assert result.writer_gaps[0].key == "representative-perspective"


def test_missing_descriptive_essentials_return_to_source_owner_without_invented_caption():
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)

    class GapRunner(Runner):
        def phase(self, page, name, role, model, instruction, packet, **kwargs):
            if model is CaptionObservationProposal:
                payload = CaptionObservationProposal(observations=[], writer_gaps=[WriterGap(key="interior-description",
                    field_path=CAPTION_FIELD, explanation="A focused original interior description is missing.",
                    material=True, evidence_ids=[])])
            else:
                payload = CaptionObservationAssessment(proposal_sha256=packet["proposal_sha256"],
                    frame_sha256=packet["frame_sha256"], decisions=[], writer_gaps=[])
            kwargs["semantic_validator"](payload, set(packet_original_records(packet)))
            return SimpleNamespace(payload=payload, actual_originals=packet_original_records(packet),
                history=[{"role": "user", "content": json.dumps(packet)}], operation_id="op-" + name,
                artifact_path="editorial/zone-grove/" + name + ".json")

    result = research_caption_observations(GapRunner(library), basis, accepted_originals=originals, max_turns=1)
    assert result.assignment is None and not result.proposal.observations
    assert result.writer_gaps[0].key == "interior-description" and result.writer_gaps[0].material


class Provider:
    def __init__(self, *, invalid=False):
        self.requests, self.invalid = [], invalid

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(body["input"][0]["content"])
        terminal = "submit_caption_observations" if "proposal" not in packet else "submit_caption_observation_check"
        payload = proposal_for(packet) if terminal == "submit_caption_observations" else assessment_for(packet)
        raw = payload.model_dump(mode="json")
        if self.invalid and terminal == "submit_caption_observations":
            raw["observations"][0]["evidence_ids"] = ["unread-proof"]
        number = len(self.requests)
        return httpx.Response(200, json={"id": f"descriptor-{number}", "status": "completed", "output": [{
            "type": "function_call", "name": terminal, "arguments": json.dumps(raw), "call_id": f"descriptor-call-{number}"}],
            "usage": {"input_tokens": 1000, "output_tokens": 150}})


def test_real_runner_records_both_producers_shared_accounting_and_no_call_replay(tmp_path):
    provider = Provider()
    run = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        result = research_caption_observations(run, basis, accepted_originals=originals, max_turns=2)
        assert result.assignment is not None and len(provider.requests) == 2
        assert run.state.data["counters"]["zone-grove-research"] == 1
        assert run.state.data["counters"]["zone-grove-boundary"] == 1
        for origin in result.origins:
            artifact = json.loads((run.directory / origin.artifact_path).read_text(encoding="utf-8"))
            assert artifact["header"]["model_operation_id"] == origin.operation_id
            assert artifact["header"]["input_hashes"]["packet"] == origin.phase_input_sha256
            assert artifact["original_delivery"] == origin.original_delivery
        replay = research_caption_observations(run, basis, accepted_originals=originals, max_turns=2)
        assert replay == result and len(provider.requests) == 2
        assert any(tool["name"] != "submit_caption_observations" for tool in provider.requests[0]["tools"])
        assert [tool["name"] for tool in provider.requests[1]["tools"]] == ["submit_caption_observation_check"]
    finally:
        run.sources.close()


def test_invalid_source_proposal_stops_at_shared_bound_without_caption_or_check_call(tmp_path):
    provider = Provider(invalid=True)
    run = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        with pytest.raises(ResearchRuntimeError, match="within phase allowance"):
            research_caption_observations(run, basis, accepted_originals=originals, max_turns=1)
        assert len(provider.requests) == 1 and run.state.data["counters"]["zone-grove-research"] == 1
        failed = run.directory / "editorial/zone-grove/guide-caption-observations-failed.json"
        assert failed.exists()
        assert not (run.directory / "editorial/zone-grove/guide-caption-observations-check.json").exists()
    finally:
        run.sources.close()


def test_focused_original_read_can_supply_a_new_observation_without_cache_promotion(tmp_path):
    class ReadingProvider(Provider):
        def __call__(self, request):
            body = json.loads(request.content)
            packet = json.loads(body["input"][0]["content"])
            if not self.requests:
                self.requests.append(body)
                document_id = packet["primary_documents"][0]["document_id"]
                return httpx.Response(200, json={"id": "read-description", "status": "completed", "output": [{
                    "type": "function_call", "name": "read_source", "call_id": "read-description-call",
                    "arguments": json.dumps({"document_id": document_id, "selection": None, "start": 0, "max_chars": 6000})}],
                    "usage": {"input_tokens": 1000, "output_tokens": 80}})
            if "proposal" not in packet:
                self.requests.append(body)
                actual = packet_original_records(packet)
                for item in body["input"]:
                    if item.get("type") == "function_call_output":
                        actual.update(packet_original_records(json.loads(item["output"])))
                payload = proposal_for({"source_records": list(actual.values())}).model_dump(mode="json")
                return httpx.Response(200, json={"id": "new-observation", "status": "completed", "output": [{
                    "type": "function_call", "name": "submit_caption_observations", "call_id": "new-observation-call",
                    "arguments": json.dumps(payload)}], "usage": {"input_tokens": 1300, "output_tokens": 150}})
            return super().__call__(request)

    provider = ReadingProvider()
    run = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        new_eid = next(eid for eid, row in originals.items() if "green woodland" in row["text"])
        originals.pop(new_eid)
        # The record exists in the local reader, but is deliberately absent from
        # the admitted owner delivery and initial descriptor packet.
        assert run.library.record(new_eid)
        result = research_caption_observations(run, basis, accepted_originals=originals, max_turns=3)
        assert result.assignment is not None and len(provider.requests) == 3
        first_packet = json.loads(provider.requests[0]["input"][0]["content"])
        assert new_eid not in packet_original_records(first_packet)
        assert result.proposal.observations[0].evidence_ids == [new_eid]
        assert new_eid in result.origins[0].original_delivery["evidence_ids"]
        assert new_eid in result.origins[1].original_delivery["evidence_ids"]
        assert new_eid in packet_original_records(result.assignment.model_dump(mode="json"))
        assert new_eid not in originals
        assert run.state.data["counters"]["zone-grove-research"] == 2
        assert run.state.data["counters"]["zone-grove-boundary"] == 1
    finally:
        run.sources.close()
