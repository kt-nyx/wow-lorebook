"""Source-first understanding is distinct from the private story/safety dossier."""
from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from test_guide_aag_descriptive import AagRunner
from test_guide_caption import make_run, saved_rows
from test_guide_descriptive import basis_inputs

from pipeline.research.guide_aag_contracts import (
    DescriptiveResearchPackageV4,
    DescriptiveWriterBriefV3,
    PlaceResearchAssessmentV1,
    PlaceResearchProposalV1,
    build_aag_writer_brief,
    decode_aag_brief,
    decode_aag_package,
    validate_aag_assessment,
    validate_aag_package,
)
from pipeline.research.guide_aag_research import research_aag_package
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.library import SourceLibrary
from pipeline.research.runtime import digest


def place_proposal(originals):
    eid, row = next((eid, row) for eid, row in originals.items() if "green woodland" in row["text"])
    quote = "a green woodland where keepers tend ancient trees"
    start = row["text"].index(quote)
    return {"notes": [{"key": "woodland", "kind": "description",
        "text": "A woodland of ancient trees actively tended by its keepers.",
        "spatial_scope": "The subject woodland, without claims about interiors.",
        "evidence_spans": [{"evidence_id": eid, "start": start, "end": start + len(quote), "text": quote}],
        "visual_observation_ids": []}],
        "understanding": {"text": "A living, cared-for woodland whose ancient trees and keepers belong to the same setting.",
            "support_note_keys": ["woodland"],
            "representative_basis": "The overview describes the woodland itself and the continuing care of its trees, rather than one isolated camp.",
            "scope_limits": ["The description establishes no particular room, weather or literal sound."]},
        "limitations": [], "writer_gaps": [], "visual_observations": []}


def place_assessment(packet, *, reject=False, adequate="sufficient"):
    return {"proposal_sha256": packet["proposal_sha256"], "frame_sha256": packet["frame_sha256"],
        "decisions": [{"note_key": n["key"], "decision": "reject" if reject else "approve",
            "evidence_ids": [s["evidence_id"] for s in n["evidence_spans"]], "visual_observation_ids": [],
            "reason": "The whole descriptive crop supports its stated woodland scope in the checked opening."}
            for n in packet["proposal"]["notes"]],
        "understanding_decision": "reject" if reject else "approve",
        "descriptive_adequacy": "unusable" if reject else adequate,
        "adequacy_reason": "The material establishes the character of the woodland, not disconnected site facts."
            if not reject else "The proposed understanding has no surviving source support.", "writer_gaps": []}


class PlaceRunner(AagRunner):
    def phase(self, page, name, role, model, instruction, packet, **kwargs):
        if model not in {PlaceResearchProposalV1, PlaceResearchAssessmentV1}:
            return super().phase(page, name, role, model, instruction, packet, **kwargs)
        self.calls.append((name, role, deepcopy(packet), kwargs))
        originals = packet_original_records(packet)
        history = [{"role": "user", "content": json.dumps(packet)}]
        if model is PlaceResearchProposalV1:
            doc = packet["primary_documents"][0]["document_id"]
            read = self.library.read(doc, max_chars=6000)
            originals.update(packet_original_records(read))
            history.append({"type": "function_call_output", "call_id": "place-read", "output": json.dumps(read)})
            payload = model.model_validate(place_proposal(originals))
        else:
            payload = model.model_validate(place_assessment(packet, reject=self.reject))
        kwargs["semantic_validator"](payload, set(originals))
        return SimpleNamespace(payload=payload, actual_originals=originals, history=history,
            artifact_path="editorial/zone-grove/" + name + ".json", operation_id="op-" + name)


def place_inputs(*, reject=False):
    library = SourceLibrary(saved_rows())
    basis, originals = basis_inputs(library)
    runner = PlaceRunner(library, reject=reject)
    package = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256="a" * 64, max_turns=3, semantic_version=4)
    brief = build_aag_writer_brief(package, library=library) if package.ready else None
    return runner, package, brief


def test_source_first_research_and_full_private_checker_produce_complete_connected_brief():
    runner, package, brief = place_inputs()
    source, check = runner.calls
    forbidden = {"source_records", "checked_opening", "entry_situation", "constraints", "source_discovery_leads"}
    assert not forbidden & source[2].keys()
    assert not packet_original_records(source[2])
    assert source[3]["source_profile"] == "place"
    assert source[3]["policy_profile"] == check[3]["policy_profile"] == "place_research"
    assert check[2]["frame"] == package.frame
    assert "later fire" in json.dumps(check[2])
    assert package.ready and package.adequate
    assert isinstance(package, DescriptiveResearchPackageV4)
    assert isinstance(brief, DescriptiveWriterBriefV3)
    assert brief.understanding == package.accepted_understanding == package.proposal.understanding
    assert len(brief.notes) == len(package.accepted_notes)
    assert "later fire" not in brief.model_dump_json()
    assert decode_aag_package(json.loads(package.model_dump_json())) == package
    assert decode_aag_brief(json.loads(brief.model_dump_json())) == brief
    validate_aag_package(package, library=runner.library)


def test_rejected_dependency_cannot_leave_an_approved_understanding():
    runner, package, brief = place_inputs()
    assessment = package.assessment.model_copy(deep=True)
    assessment.decisions[0].decision = "reject"
    with pytest.raises(ValueError, match="rejected support"):
        validate_aag_assessment(assessment, proposal=package.proposal,
            frame_sha256=package.frame_sha256, originals=packet_original_records(package.model_dump(mode="json")))
    _, rejected, brief = place_inputs(reject=True)
    assert rejected.accepted_understanding is None and not rejected.ready and brief is None
    assert any(g.material for g in rejected.writer_gaps)


def test_missing_understanding_needs_a_real_gap_and_limited_adequacy_is_distinct():
    runner, package, _ = place_inputs()
    missing = package.proposal.model_copy(update={"understanding": None}, deep=True)
    from pipeline.research.guide_aag_contracts import validate_aag_proposal
    originals = packet_original_records(package.model_dump(mode="json"))
    with pytest.raises(ValueError, match="explicit material"):
        validate_aag_proposal(missing, originals=originals)
    limited = package.model_copy(deep=True)
    limited.assessment.descriptive_adequacy = "limited"
    limited.package_sha256 = digest(limited.model_dump(mode="json", exclude={"package_sha256"}))
    validate_aag_package(limited, library=runner.library)
    assert limited.ready and not limited.adequate


class PlaceProvider:
    """Exercise ordinary source dispatch and actual delivery without a model call."""
    def __init__(self):
        self.requests = []

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(next(x["content"] for x in body["input"] if x.get("role") == "user"))
        if "submit_place_research_check" in {t["name"] for t in body["tools"]}:
            name, args = "submit_place_research_check", place_assessment(packet)
        else:
            outputs = [json.loads(x["output"]) for x in body["input"] if x.get("type") == "function_call_output"]
            reads = [value for value in outputs if "units" in value]
            if reads:
                name, args = "submit_place_research", place_proposal(packet_original_records(reads[-1]))
            else:
                name, args = "read_source", {"document_id": packet["primary_documents"][0]["document_id"],
                    "selection": None, "start": 0, "max_chars": 6000}
        return httpx.Response(200, json={"id": "place-" + str(len(self.requests)), "status": "completed",
            "output": [{"type": "function_call", "name": name, "arguments": json.dumps(args),
                "call_id": "place-call-" + str(len(self.requests))}], "usage": {"input_tokens": 1000, "output_tokens": 300}})


def test_real_phase_uses_scoped_tools_canonical_source_receipts_and_delivery(tmp_path):
    provider = PlaceProvider()
    run = make_run(tmp_path, provider)
    try:
        basis, originals = basis_inputs(run.library)
        run.sources._discovered_documents["old-story-lead"] = {"document_id": "old-story-lead", "name": "Old story"}
        package = research_aag_package(run, basis, accepted_originals=originals,
            seed_sha256="a" * 64, max_turns=4, semantic_version=4)
        assert package.ready and len(provider.requests) == 3
        first = provider.requests[0]
        assert not {"inspect_roster", "inspect_story_structure", "inspect_quest_fields", "register_targets",
            "inspect_npc_coordinates", "inspect_quest_offer_variant"} & {t["name"] for t in first["tools"]}
        assert "old-story-lead" not in json.dumps(first)
        source = json.loads((run.directory / package.origins[0].artifact_path).read_text())
        assert source["source_reads"][0]["name"] == "read_source"
        assert package.origins[0].original_delivery["evidence_ids"]
        assert list((run.directory / "sources/results").glob("*.json"))
    finally:
        run.sources.close()


def test_v2_uses_only_representation_and_preserves_v1_package():
    runner, old, old_brief = place_inputs()
    old_json = old.model_dump_json()
    from pipeline.research.guide_descriptive import _frame
    from pipeline.research.place_research import PLACE_RESEARCH_POLICY_V2
    basis, originals = basis_inputs(runner.library)
    runner.manifest = {"frozen": {"place_research_profile": PLACE_RESEARCH_POLICY_V2}}
    package = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256=old.seed_sha256, max_turns=3, semantic_version=4,
        phase_prefix="place-v2-fresh")
    source, check = runner.calls[-2:]
    assert source[2]["incarnation"] == {"representation": basis.brief.depiction.representation}
    assert "label" not in source[2]["incarnation"]
    assert check[2]["frame"] == _frame(basis)
    assert package.research_input["descriptive_research_policy"] == PLACE_RESEARCH_POLICY_V2
    validate_aag_package(old, library=runner.library)
    assert old.model_dump_json() == old_json
    assert decode_aag_package(json.loads(package.model_dump_json())) == package
    assert decode_aag_package(json.loads(old_json)) == old
    # An explicit new source-owned proposal can reconsider a v1 package; it is
    # never relabelled or silently used as fresh v2 research.
    reconsidered = research_aag_package(runner, basis, accepted_originals=originals,
        seed_sha256=old.seed_sha256, max_turns=3, semantic_version=4,
        phase_prefix="place-v2-reconsider", prior_package=old,
        feedback=["Reassess environmental character from the retained place evidence."])
    assert reconsidered.package_sha256 != old.package_sha256
    assert reconsidered.research_input["descriptive_research_policy"] == PLACE_RESEARCH_POLICY_V2


def test_unknown_place_policy_cannot_inherit_default_behavior():
    runner, package, _ = place_inputs()
    runner.manifest = {"frozen": {"place_research_profile": "place_character_research.unknown"}}
    basis, originals = basis_inputs(runner.library)
    with pytest.raises(ValueError, match="Unknown place research policy"):
        research_aag_package(runner, basis, accepted_originals=originals,
            seed_sha256=package.seed_sha256, max_turns=3, semantic_version=4)
