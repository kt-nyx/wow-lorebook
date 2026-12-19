"""The separate caption receives originals and cannot own another prose field."""

from __future__ import annotations

import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from research_fakes import ScriptedCodex
from test_guide_question_scope import research as scope_research
from test_guide_question_scope import scoped_boundary

from pipeline.research import guide_caption, stage
from pipeline.research.codex_runtime import CodexCampaignLedger
from pipeline.research.guide_authoring import LoreLinkOccurrence, WriterGap
from pipeline.research.guide_caption import (
    CAPTION_FIELD,
    CaptionAssignment,
    CaptionObservation,
    CaptionResult,
    build_caption_assignment,
    caption_packet,
    caption_phase,
    finalize_caption,
    revise_caption_assignment,
    validate_caption_assignment,
    validate_caption_producer,
    validate_caption_result,
    validate_caption_reuse,
)
from pipeline.research.guide_delivery import packet_original_records
from pipeline.research.guide_models import GuideBoundaryCheckPayload
from pipeline.research.library import SourceLibrary
from pipeline.research.models import BoundaryCheckPayload, Constraint, Depiction
from pipeline.research.runtime import ResearchRuntimeError, digest


def saved_rows():
    return [{
        "entity_id": "zone-grove", "entity_type": "zone", "name": "The Grove",
        "source_id": "grove", "url": "https://warcraft.wiki.gg/wiki/The_Grove", "revision_id": "mw:1",
        "infobox": {"Location": "The Continent"},
        "section_blocks": [
            {"section_role": "lead", "text": "The Grove is a green woodland where keepers tend ancient trees."},
            {"section_role": "opening", "text": "The woodland keepers remain at their ancient trees."},
            {"section_role": "later", "text": "A later fire destroys the woodland. This later outcome is protected."},
            {"section_role": "unused", "text": "An old visitor's description is stored privately."},
        ],
    }]


def inputs(library):
    doc = next(iter(library.documents))
    units = library.read(doc, max_chars=6000)["units"]
    eids = [unit["evidence_id"] for unit in units]
    opening = Depiction.model_validate({
        "label": "The standing woodland", "representation": "The established persistent depiction",
        "local_situation": "The keepers remain at their trees.", "status": "supported", "evidence_ids": [eids[1]],
        "entry_basis": {"representation_evidence_ids": [eids[1]], "local_state_evidence_ids": [eids[1]],
                        "reason": "The original describes their continuing presence."},
        "alternative_or_null": None,
    })
    boundary = BoundaryCheckPayload.model_validate({
        "entry_situation": opening.local_situation, "entry_basis_evidence_ids": [eids[1]],
        "constraints": [{"key": "later-fire", "subject": "zone-grove",
                         "scope": {"factions": [], "representation_refs": [], "qualification": None},
                         "disposition": "protected", "text": "Do not disclose the later fire.",
                         "material": True, "evidence_ids": [eids[2]], "reason": "It occurs after this opening."}],
        "safe_material_to_retain": [], "open_questions": [], "findings": [], "disposition": "pass",
    })
    observation = CaptionObservation(
        key="woodland", statement="Ancient trees and their continuing care shape the woodland.",
        spatial_scope="The Grove's woodland, not an unspecified interior.",
        temporal_scope="The independently checked local opening, before the later fire.",
        eligibility_reason="The original describes the woodland; the checked opening retains the keepers.",
        evidence_ids=[eids[0]],
    )
    return dict(page_id="zone-grove", page_kind="zone", page_name="The Grove", depiction_key="standing",
                checked_opening=opening, boundary=boundary, observations=[observation],
                accepted_originals={unit["evidence_id"]: unit for unit in units}, library=library)


@pytest.fixture
def caption_inputs():
    return inputs(SourceLibrary(saved_rows()))


def result_for(assignment, **changes):
    value = {
        "page_id": assignment.page_id, "assignment_sha256": digest(assignment.model_dump(mode="json")),
        "text": "Ancient trees fill the Grove, tended by keepers whose work gives the woodland a sense of care.",
        "evidence_ids": sorted(assignment.descriptive_evidence_ids), "lore_links": [], "writer_gaps": [],
        "private_rationale": "Continued care among ancient trees supports an impression of an inhabited, tended woodland.",
    }
    return CaptionResult.model_validate({**value, **changes})


def phase_for(assignment, result=None, **changes):
    return SimpleNamespace(payload=result or result_for(assignment),
                           actual_originals=packet_original_records(assignment.model_dump(mode="json")),
                           operation_id="caption-operation-1", artifact_path="editorial/zone-grove/guide-caption-0.json",
                           **changes)


def test_actual_packet_contains_only_owned_assignment_and_exact_needed_originals(caption_inputs):
    originals_before = deepcopy(caption_inputs["accepted_originals"])
    assignment = build_caption_assignment(**caption_inputs)
    packet = caption_packet(assignment, library=caption_inputs["library"])
    assert set(packet) == set(CaptionAssignment.model_fields) | {"assignment_sha256", "owned_field", "caption_policy", "generation_policy"}
    assert packet["owned_field"] == CAPTION_FIELD
    assert packet["checked_opening"] == caption_inputs["checked_opening"].model_dump(mode="json")
    assert packet["observations"] == [caption_inputs["observations"][0].model_dump(mode="json")]
    assert packet["constraints"] == [caption_inputs["boundary"].constraints[0].model_dump(mode="json")]
    delivered = packet_original_records(packet)
    assert len(delivered) == 3
    assert all(row == originals_before[eid] for eid, row in delivered.items())
    assert not any("old visitor" in row["text"] for row in delivered.values())
    assert caption_inputs["accepted_originals"] == originals_before
    with pytest.raises(ValidationError, match="Extra inputs"):
        CaptionAssignment.model_validate({**assignment.model_dump(mode="json"), "previous_caption": "An answer key."})


@pytest.mark.parametrize("with_scope_decision", [False, True])
def test_actual_guide_boundary_subtype_and_full_hash_survive_caption_assignment(caption_inputs, with_scope_decision):
    original = caption_inputs["boundary"]
    boundary = GuideBoundaryCheckPayload.model_validate(original.model_dump(mode="json"))
    if with_scope_decision:
        eid = original.entry_basis_evidence_ids[0]
        boundary = scoped_boundary(scope_research(eid), eid)
        boundary.entry_situation = original.entry_situation
        boundary.constraints.extend(original.constraints)
    caption_inputs["boundary"] = boundary
    assignment = build_caption_assignment(**caption_inputs)
    assert assignment.checked_boundary_sha256 == digest(boundary.model_dump(mode="json"))
    assert assignment.entry_situation == boundary.entry_situation
    assert assignment.constraints == boundary.constraints


def test_source_cache_is_not_source_owner_delivery(caption_inputs):
    missing = next(iter(caption_inputs["observations"][0].evidence_ids))
    assert caption_inputs["library"].record(missing)
    caption_inputs["accepted_originals"].pop(missing)
    with pytest.raises(ValueError, match="not delivered to its accepted source owner"):
        build_caption_assignment(**caption_inputs)


@pytest.mark.parametrize("field,value", [("text", "Invented detail."), ("phase", ["a different incarnation"]),
                                          ("document_id", "doc-elsewhere")])
def test_original_text_and_scope_are_checked_against_exact_reader(caption_inputs, field, value):
    eid = caption_inputs["observations"][0].evidence_ids[0]
    caption_inputs["accepted_originals"][eid][field] = value
    with pytest.raises(ValueError, match="differs from its source reader"):
        build_caption_assignment(**caption_inputs)


def test_arbitrary_cached_original_cannot_join_caption_packet(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    unused = next(row for row in caption_inputs["accepted_originals"].values() if "old visitor" in row["text"])
    assignment.source_records.append(unused)
    with pytest.raises(ValueError, match="exactly its descriptive"):
        validate_caption_assignment(assignment, library=caption_inputs["library"])


def test_context_without_original_coordinates_is_not_caption_fact_proof():
    rows = saved_rows()
    rows[0].pop("section_blocks")
    rows[0]["body"] = "A body retained without original block coordinates."
    library = SourceLibrary(rows)
    doc = next(iter(library.documents))
    record = library.read(doc, max_chars=6000)["units"][0]
    assert record["pointer_status"] == "context_only"
    base = inputs(SourceLibrary(saved_rows()))
    base["library"] = library
    eid = record["evidence_id"]
    base["checked_opening"].evidence_ids = [eid]
    base["checked_opening"].entry_basis.representation_evidence_ids = [eid]
    base["checked_opening"].entry_basis.local_state_evidence_ids = [eid]
    base["boundary"].entry_basis_evidence_ids = [eid]
    base["boundary"].constraints[0].evidence_ids = [eid]
    base["observations"][0].evidence_ids = [eid]
    base["accepted_originals"] = {eid: record}
    with pytest.raises(ValueError, match="exact original source evidence"):
        build_caption_assignment(**base)


@pytest.mark.parametrize("change", ["unpassed-boundary", "different-opening", "replace-constraint", "different-kind"])
def test_checked_frame_and_protected_constraints_cannot_be_silently_replaced(caption_inputs, change):
    if change == "unpassed-boundary":
        caption_inputs["boundary"].disposition = "revise"
    elif change == "different-opening":
        caption_inputs["checked_opening"].local_situation = "The woodland is already destroyed."
    elif change == "different-kind":
        caption_inputs["page_kind"] = "instance"
    else:
        replacement = caption_inputs["boundary"].constraints[0].model_copy(deep=True)
        replacement.text = "The later fire can be disclosed."
        caption_inputs["additional_constraints"] = [replacement]
    with pytest.raises(ValueError):
        build_caption_assignment(**caption_inputs)


def test_reconciled_constraint_keeps_same_safety_meaning_with_additional_proof(caption_inputs):
    extra = caption_inputs["boundary"].constraints[0].model_copy(deep=True)
    extra.reason = "The reconciled source owner explains the same protected outcome."
    extra.evidence_ids = [*extra.evidence_ids, caption_inputs["observations"][0].evidence_ids[0]]
    caption_inputs["additional_constraints"] = [extra]
    assignment = build_caption_assignment(**caption_inputs)
    assert assignment.constraints[0].text == caption_inputs["boundary"].constraints[0].text
    assert assignment.constraints[0].reason == caption_inputs["boundary"].constraints[0].reason
    assert assignment.constraints[0].evidence_ids == extra.evidence_ids


def test_safety_original_is_delivered_without_becoming_caption_claim_permission(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    safety_eid = assignment.constraints[0].evidence_ids[0]
    assert safety_eid in packet_original_records(assignment.model_dump(mode="json"))
    result = result_for(assignment, evidence_ids=[safety_eid])
    with pytest.raises(ValueError, match="eligible descriptive observations"):
        validate_caption_result(result, assignment=assignment, library=caption_inputs["library"],
                                offered_evidence_ids=set(caption_inputs["accepted_originals"]))


@pytest.mark.parametrize("wrong", ["link", "gap"])
def test_result_cannot_claim_another_field(caption_inputs, wrong):
    assignment = build_caption_assignment(**caption_inputs)
    changes = ({"lore_links": [LoreLinkOccurrence(field_path="/currently/text", exact_phrase="keepers", target_id="keepers")]}
               if wrong == "link" else {"writer_gaps": [WriterGap(key="gap", field_path="/history_sections/0/body/text",
                                                                  explanation="Missing detail", material=True, evidence_ids=[])]})
    with pytest.raises(ValueError, match="owns only"):
        result_for(assignment, **changes)


def test_research_gap_can_be_retained_without_fabricated_prose(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    result = result_for(assignment, text=None, evidence_ids=[], writer_gaps=[WriterGap(
        key="missing-description", field_path=CAPTION_FIELD, explanation="Need an original description of the interior.",
        material=True, evidence_ids=[])])
    prepared = finalize_caption(phase_for(assignment, result), assignment=assignment, library=caption_inputs["library"])
    assert not prepared.ready and prepared.field_sources == {} and prepared.field_evidence == []
    assert prepared.result.text is None and prepared.result.writer_gaps[0].material


def test_caption_requires_actual_phase_delivery_even_when_cache_and_id_set_are_complete(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    phase = phase_for(assignment)
    phase.offered = set(caption_inputs["accepted_originals"])
    phase.actual_originals = {}
    with pytest.raises(ValueError, match="did not receive its exact eligible original packet"):
        finalize_caption(phase, assignment=assignment, library=caption_inputs["library"])


@pytest.mark.parametrize("change", ["description", "opening", "disclosure", "policy", "text", "proof", "producer"])
def test_reuse_rejects_changed_dependencies_and_component_tampering(caption_inputs, monkeypatch, change):
    assignment = build_caption_assignment(**caption_inputs)
    prepared = finalize_caption(phase_for(assignment), assignment=assignment, library=caption_inputs["library"])
    if change == "description":
        assignment.observations[0].spatial_scope = "Only the southern part of the woodland."
    elif change == "opening":
        assignment.checked_opening.representation = "A different persistent incarnation"
    elif change == "disclosure":
        assignment.constraints[0].text = "A newly protected identity must remain private."
    elif change == "policy":
        monkeypatch.setattr(guide_caption, "CAPTION_INSTRUCTION", guide_caption.CAPTION_INSTRUCTION + " Changed policy.")
    elif change == "text":
        prepared.result.text = "An unsupported replacement."
    elif change == "proof":
        prepared.field_sources = {}
    else:
        prepared.producer.operation_id = "another-native-operation"
    with pytest.raises(ValueError, match="component or its dependencies changed"):
        validate_caption_reuse(prepared, assignment=assignment, library=caption_inputs["library"])


def test_unchanged_caption_has_exact_field_proof_and_no_body_dependency(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    prepared = finalize_caption(phase_for(assignment), assignment=assignment, library=caption_inputs["library"])
    validate_caption_reuse(prepared, assignment=assignment, library=caption_inputs["library"])
    assert prepared.ready
    assert [proof.field_path for proof in prepared.field_evidence] == [CAPTION_FIELD]
    assert set(prepared.field_sources) == {CAPTION_FIELD}
    eid = prepared.result.evidence_ids[0]
    assert prepared.field_sources[CAPTION_FIELD] == [caption_inputs["library"].pointer_for(eid)]
    assert "prepared_plan" not in assignment.model_dump()
    assert "page" not in prepared.result.model_dump()


def test_history_only_instruction_change_does_not_invalidate_caption(caption_inputs, monkeypatch):
    from pipeline.research import guide_prompts

    assignment = build_caption_assignment(**caption_inputs)
    prepared = finalize_caption(phase_for(assignment), assignment=assignment, library=caption_inputs["library"])
    monkeypatch.setattr(guide_prompts, "POLICY", guide_prompts.POLICY + " A new body history instruction.")
    validate_caption_reuse(prepared, assignment=assignment, library=caption_inputs["library"])


def test_only_same_owner_revision_gets_its_retained_caption_and_new_exact_input_binding(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    assert assignment.revision_guidance is None
    prepared = finalize_caption(phase_for(assignment), assignment=assignment, library=caption_inputs["library"])
    revised = revise_caption_assignment(prepared, assignment=assignment, library=caption_inputs["library"],
        feedback=["Make the overall impression clearer while preserving its supported setting."])
    assert revised.source_records == assignment.source_records and revised.checked_opening == assignment.checked_opening
    assert revised.revision_guidance.previous_text == prepared.result.text
    assert revised.revision_guidance.previous_result_sha256 == prepared.result_sha256
    assert digest(revised.model_dump(mode="json")) != prepared.assignment_sha256
    with pytest.raises(ValueError, match="dependencies changed"):
        validate_caption_reuse(prepared, assignment=revised, library=caption_inputs["library"])
    next_component = finalize_caption(phase_for(revised), assignment=revised, library=caption_inputs["library"])
    validate_caption_reuse(next_component, assignment=revised, library=caption_inputs["library"])


class CaptionProvider:
    def __init__(self, *, invalid_count=0):
        self.requests = []
        self.invalid_count = invalid_count

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        packet = json.loads(next(item["content"] for item in body["input"] if item.get("role") == "user"))
        assignment = CaptionAssignment.model_validate({key: packet[key] for key in CaptionAssignment.model_fields})
        result = result_for(assignment).model_dump(mode="json")
        if len(self.requests) <= self.invalid_count:
            result["text"] = "The woodland is green. Its keepers tend ancient trees. The trees are old."
        return httpx.Response(200, json={
            "id": f"caption-turn-{len(self.requests)}", "status": "completed", "output": [{
                "type": "function_call", "name": "submit_guide_caption", "arguments": json.dumps(result),
                "call_id": f"caption-call-{len(self.requests)}",
            }], "usage": {"input_tokens": 1000, "output_tokens": 100},
        })


def make_run(tmp_path, provider):
    source = tmp_path / "source"
    source.mkdir()
    rows = saved_rows()
    (source / "source_snapshots.json").write_text(json.dumps(rows), encoding="utf-8")
    manifest = [{key: row[key] for key in ("entity_id", "entity_type", "source_id", "url", "name")} for row in rows]
    (source / "source_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    ledger = CodexCampaignLedger(tmp_path / "campaign.json", "caption-tests")
    client = ScriptedCodex(ledger, provider)
    config = stage.ResearchConfiguration(publication_format="guide-v2", author_variant="separate")
    run = stage._prepare(source, tmp_path / "run", client, ledger, "caption-test", config, False)
    return run


def test_real_phase_uses_shared_limits_delivers_exact_packet_and_replays_without_new_call(tmp_path):
    provider = CaptionProvider(invalid_count=1)
    run = make_run(tmp_path, provider)
    try:
        assignment = build_caption_assignment(**inputs(run.library))
        phase = caption_phase(run, assignment=assignment, max_turns=2)
        prepared = finalize_caption(phase, assignment=assignment, library=run.library)
        assert prepared.ready and len(provider.requests) == 2
        assert run.state.data["counters"]["zone-grove-writer"] == 2
        for request in provider.requests:
            assert [tool["name"] for tool in request["tools"]] == ["submit_guide_caption"]
            delivered = json.loads(request["input"][0]["content"])
            assert delivered == caption_packet(assignment, library=run.library)
            assert request["instructions"] == guide_caption.CAPTION_BASE_POLICY + "\n\n" + guide_caption.CAPTION_INSTRUCTION
            from pipeline.research.guide_prompts import POLICY

            assert POLICY not in request["instructions"]
        saved = json.loads((run.directory / phase.artifact_path).read_text(encoding="utf-8"))
        assert saved["source_reads"] == []
        validate_caption_producer(prepared, saved)
        replay = caption_phase(run, assignment=assignment, max_turns=2)
        assert replay.operation_id == phase.operation_id and len(provider.requests) == 2
        assert finalize_caption(replay, assignment=assignment, library=run.library) == prepared
        for change in ("operation", "input", "page", "schema", "output", "delivery"):
            changed = deepcopy(saved)
            if change == "operation":
                changed["header"]["model_operation_id"] = "a-counterfeit-operation"
            elif change == "input":
                changed["header"]["input_hashes"]["packet"] = "0" * 64
            elif change == "page":
                changed["header"]["subject_id"] = "instance-elsewhere"
            elif change == "schema":
                changed["header"]["schema_version"] = "AuthorDraft.v1"
            elif change == "output":
                changed["payload"]["text"] = "An altered caption."
            else:
                changed["original_delivery"]["evidence_ids"] = []
            with pytest.raises(ValueError, match="native producer"):
                validate_caption_producer(prepared, changed)
    finally:
        run.sources.close()


def test_invalid_caption_stops_at_admitted_phase_bound_and_retains_failure_and_charge(tmp_path):
    provider = CaptionProvider(invalid_count=10)
    run = make_run(tmp_path, provider)
    try:
        assignment = build_caption_assignment(**inputs(run.library))
        with pytest.raises(ResearchRuntimeError, match="within phase allowance"):
            caption_phase(run, assignment=assignment, max_turns=1)
        assert len(provider.requests) == 1 and run.state.data["counters"]["zone-grove-writer"] == 1
        failed = json.loads((run.directory / "editorial/zone-grove/guide-caption-0-failed.json").read_text(encoding="utf-8"))
        assert failed["stop_kind"] == "phase_allowance"
        assert failed["last_terminal"]["arguments"]["text"].count(".") == 3
        assert failed["original_delivery"]["evidence_ids"] == sorted(packet_original_records(caption_packet(assignment, library=run.library)))
        assert not (run.directory / "editorial/zone-grove/guide-caption-0.json").exists()
    finally:
        run.sources.close()


def test_new_constraint_invalidates_reuse_even_if_caption_wording_still_seems_safe(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    prepared = finalize_caption(phase_for(assignment), assignment=assignment, library=caption_inputs["library"])
    caption_inputs["additional_constraints"] = [Constraint.model_validate({
        "key": "new-limit", "subject": "zone-grove", "scope": {"factions": [], "representation_refs": [], "qualification": None},
        "disposition": "context_only", "text": "Descriptions apply only to the established woodland, not distant interiors.",
        "material": True, "evidence_ids": assignment.observations[0].evidence_ids, "reason": "Newly checked spatial limit.",
    })]
    revised = build_caption_assignment(**caption_inputs)
    with pytest.raises(ValueError, match="dependencies changed"):
        validate_caption_reuse(prepared, assignment=revised, library=caption_inputs["library"])



def test_description_first_view_preserves_full_assignment_guards_and_originals(caption_inputs):
    assignment = build_caption_assignment(**caption_inputs)
    before = assignment.model_dump(mode="json")
    legacy = caption_packet(assignment, library=caption_inputs["library"])
    packet = caption_packet(assignment, library=caption_inputs["library"],
        packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW)
    assert assignment.model_dump(mode="json") == before
    assert packet["observations"] == legacy["observations"]
    assert packet["descriptive_original_ids"] == sorted(assignment.descriptive_evidence_ids)
    assert packet_original_records(packet) == packet_original_records(legacy)
    for key in ("checked_opening", "checked_boundary_sha256", "entry_basis_evidence_ids", "constraints"):
        assert packet["guard_context"][key] == legacy[key]
    assert "entry_situation" not in packet and "entry_situation" not in packet["guard_context"]
    assert legacy["entry_situation"] == packet["guard_context"]["checked_opening"]["local_situation"]
    assert packet["assignment_sha256"] == digest(before)
    assert guide_caption.caption_packet_view(packet, assignment=assignment,
        library=caption_inputs["library"]) == guide_caption.CAPTION_DESCRIPTION_VIEW
    assert guide_caption.caption_packet_view(legacy, assignment=assignment,
        library=caption_inputs["library"]) is None


@pytest.mark.parametrize("change", ["guard", "original", "hash", "unknown_view"])
def test_description_view_requires_exact_reproduction(caption_inputs, change):
    assignment = build_caption_assignment(**caption_inputs)
    packet = caption_packet(assignment, library=caption_inputs["library"],
        packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW)
    if change == "guard":
        packet["guard_context"]["constraints"] = []
    elif change == "original":
        packet["source_records"].pop()
    elif change == "hash":
        packet["caption_packet_view"]["view_sha256"] = "0" * 64
    else:
        packet["caption_packet_view"]["schema_version"] = "unknown.v1"
    with pytest.raises(ValueError):
        guide_caption.caption_packet_view(packet, assignment=assignment, library=caption_inputs["library"])


def test_description_first_native_phase_replays_exact_delivery(tmp_path):
    class ViewProvider(CaptionProvider):
        def __call__(self, request):
            body = json.loads(request.content)
            self.requests.append(body)
            packet = json.loads(body["input"][0]["content"])
            assert packet == caption_packet(self.assignment, library=run.library,
                packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW)
            result = result_for(self.assignment).model_dump(mode="json")
            return httpx.Response(200, json={"id": "caption-view-turn", "status": "completed", "output": [{
                "type": "function_call", "name": "submit_guide_caption", "arguments": json.dumps(result),
                "call_id": "caption-view-call"}], "usage": {"input_tokens": 1000, "output_tokens": 100}})
    provider = ViewProvider()
    run = make_run(tmp_path, provider)
    try:
        assignment = provider.assignment = build_caption_assignment(**inputs(run.library))
        phase = caption_phase(run, assignment=assignment, max_turns=2,
            packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW)
        prepared = finalize_caption(phase, assignment=assignment, library=run.library,
            packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW)
        validate_caption_reuse(prepared, assignment=assignment, library=run.library)
        saved = json.loads((run.directory / phase.artifact_path).read_text(encoding="utf-8"))
        validate_caption_producer(prepared, saved)
        replay = caption_phase(run, assignment=assignment, max_turns=2,
            packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW)
        assert replay.operation_id == phase.operation_id and len(provider.requests) == 1
        assert finalize_caption(replay, assignment=assignment, library=run.library,
            packet_view=guide_caption.CAPTION_DESCRIPTION_VIEW) == prepared
    finally:
        run.sources.close()



def test_retained_body_view_excludes_caption_only_references_and_keeps_body_urls(tmp_path):
    from test_guide_body import body_case

    from pipeline.contracts.guide_v2 import LoreReference, RichText, TextSegment

    page = body_case(tmp_path)[1]
    page.currently = RichText(text=page.currently.text,
        segments=[TextSegment(text=page.currently.text, reference_id="body-reference")])
    page.at_a_glance = RichText(text=page.at_a_glance.text,
        segments=[TextSegment(text=page.at_a_glance.text, reference_id="old-caption-reference")])
    body_ref = LoreReference(id="body-reference", wiki_url="https://warcraft.wiki.gg/wiki/Body_Source")
    page.references = [body_ref, LoreReference(id="old-caption-reference",
        wiki_url="https://warcraft.wiki.gg/wiki/Old_Caption_Source")]
    before = page.model_dump(mode="json")
    after = page.model_copy(deep=True)
    after.at_a_glance = RichText(text="A different caption.",
        segments=[TextSegment(text="A different caption.", reference_id="new-caption-reference")])
    after.references = [LoreReference(id="new-caption-reference",
        wiki_url="https://warcraft.wiki.gg/wiki/New_Caption_Source"), body_ref.model_copy(deep=True)]
    assert guide_caption.caption_body_display_view(page) == guide_caption.caption_body_display_view(after)
    assert page.model_dump(mode="json") == before
    after.references[1] = body_ref.model_copy(update={"wiki_url": "https://warcraft.wiki.gg/wiki/Different_Body_Source"})
    assert guide_caption.caption_body_display_view(page) != guide_caption.caption_body_display_view(after)
