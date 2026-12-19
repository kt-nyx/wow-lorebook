"""The independent body cannot author the caption or borrow its source authority."""
import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from test_guide_authoring import draft_for, plain_page, plan_for, sources
from test_guide_caption import inputs as caption_inputs
from test_guide_caption import make_run

from pipeline.research.guide_authoring import (
    AuthorFieldEvidence,
    authored_fields,
    finalize_bound_links,
    frozen_url_fields,
)
from pipeline.research.guide_body import (
    GuideBodyDraftPayload,
    assemble_guide,
    body_authored_fields,
    body_phase,
    finalize_body,
    validate_body,
)
from pipeline.research.guide_caption import (
    CaptionObservation,
    build_caption_assignment,
    finalize_caption,
)
from pipeline.research.models import BoundaryCheckPayload, Depiction
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest


def body_case(tmp_path, kind="zone"):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selection, plan, _ = plan_for(page, library, units)
    full = draft_for(page, units[0]["evidence_id"]).model_dump(mode="json")
    full["page"].pop("at_a_glance")
    full["field_evidence"] = [row for row in full["field_evidence"] if row["field_path"] != "/at_a_glance/text"]
    payload = GuideBodyDraftPayload.model_validate(full)
    records = {unit["evidence_id"]: unit for unit in units}
    return library, page, selection, plan, payload, records


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_body_has_exact_public_authored_leaves_except_caption(tmp_path, kind):
    library, page, selection, plan, payload, records = body_case(tmp_path, kind)
    expected = authored_fields(page)
    expected.pop("/at_a_glance/text")
    assert body_authored_fields(payload.page) == expected
    validate_body(payload, selection=selection, plan=plan, library=library, original_records=records)
    raw = payload.model_dump(mode="json")
    raw["page"]["at_a_glance"] = {"text": "An unauthorized caption.", "segments": []}
    with pytest.raises(ValidationError):
        GuideBodyDraftPayload.model_validate(raw)


@pytest.mark.parametrize("fault", ["missing-proof", "duplicate-proof", "caption-proof", "unread-proof",
                                  "metadata", "chapter", "map", "references"])
def test_body_rejects_unauthorized_structure_or_cross_role_proof(tmp_path, fault):
    library, _, selection, plan, payload, records = body_case(tmp_path)
    if fault == "missing-proof":
        payload.field_evidence.pop()
    elif fault == "duplicate-proof":
        payload.field_evidence.append(payload.field_evidence[0].model_copy(deep=True))
    elif fault == "caption-proof":
        payload.field_evidence.append(AuthorFieldEvidence(field_path="/at_a_glance/text", evidence_ids=list(records)[:1]))
    elif fault == "unread-proof":
        payload.field_evidence[0].evidence_ids = [next(reversed(records))]
        records.pop(next(reversed(records)))
    elif fault == "metadata":
        payload.page.name = "Another identity"
    elif fault == "chapter":
        payload.page.history_sections[0].id = "unplanned-chapter"
    elif fault == "map":
        payload.page.story_invitations[0].map_target.x = 0.123
    else:
        payload.page.currently.segments = [{"text": payload.page.currently.text, "reference_id": None}]
    with pytest.raises((ValueError, AttributeError)):
        validate_body(payload, selection=selection, plan=plan, library=library, original_records=records)


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_accepted_body_is_independent_of_a_caption_but_retains_actual_delivery(tmp_path, kind):
    library, _, selection, plan, payload, records = body_case(tmp_path, kind)
    before = deepcopy(payload.model_dump(mode="json"))
    assignment, _, _ = caption_for(selection, plan, library, records)
    phase = SimpleNamespace(payload=payload, actual_originals=records,
                            history=[{"role": "user", "content": json.dumps(body_packet(records, assignment))}],
                            operation_id="body-operation", artifact_path="editorial/body-phase.json")
    prepared = finalize_body(phase, selection=selection, plan=plan, library=library)
    assert prepared.result.model_dump(mode="json") == before
    assert prepared.page_id == selection.page_id
    assert prepared.producer.artifact_path == phase.artifact_path
    assert prepared.original_records == records
    assert set(prepared.original_delivery["evidence_ids"]) == set(records)
    assert "at_a_glance" not in prepared.result.page.model_dump(mode="json")


def caption_for(selection, plan, library, records, *, name="caption-one"):
    eid = next(iter(records))
    opening = Depiction.model_validate({
        "label": "A checked local opening", "representation": "The selected persistent incarnation",
        "local_situation": "The local inhabitants remain in their established setting.",
        "status": "supported", "evidence_ids": [eid], "entry_basis": {
            "representation_evidence_ids": [eid], "local_state_evidence_ids": [eid], "reason": "The original gives the setting."},
        "alternative_or_null": None,
    })
    boundary = BoundaryCheckPayload(entry_situation=opening.local_situation, entry_basis_evidence_ids=[eid],
        constraints=[], safe_material_to_retain=[], open_questions=[], findings=[], disposition="pass")
    assignment = build_caption_assignment(page_id=selection.page_id, page_kind="zone" if selection.page_id.startswith("zone-") else "instance",
        page_name=selection.name, depiction_key=plan.plan.depiction_key, checked_opening=opening, boundary=boundary,
        observations=[CaptionObservation(key="setting", statement=records[eid]["text"], spatial_scope="The original's exact local setting.",
            temporal_scope="The checked local opening.", eligibility_reason="The original describes the setting at this opening.", evidence_ids=[eid])],
        accepted_originals=records, library=library)
    from pipeline.research.guide_caption import CaptionResult

    result = CaptionResult(page_id=selection.page_id, assignment_sha256=digest(assignment.model_dump(mode="json")),
        text="The woodland feels carefully tended, with its keepers watching over ancient trees.", evidence_ids=[eid],
        lore_links=[], writer_gaps=[], private_rationale="Care for trees supports the impression of a tended woodland.")
    phase = SimpleNamespace(payload=result, actual_originals={eid: records[eid]}, operation_id=name,
        artifact_path=f"editorial/{selection.page_id}/{name}.json")
    return assignment, finalize_caption(phase, assignment=assignment, library=library), phase


def body_packet(records, assignment):
    boundary = BoundaryCheckPayload(entry_situation=assignment.entry_situation,
        entry_basis_evidence_ids=assignment.entry_basis_evidence_ids, constraints=assignment.constraints,
        safe_material_to_retain=[], open_questions=[], findings=[], disposition="pass")
    return {"source_records": list(records.values()), "brief": {"depiction": assignment.checked_opening.model_dump(mode="json")},
            "independent_boundary": boundary.model_dump(mode="json"),
            "checked_source_frame": {"depiction_key": assignment.depiction_key,
                "checked_opening_sha256": digest(assignment.checked_opening.model_dump(mode="json")),
                "checked_boundary_sha256": assignment.checked_boundary_sha256}}


def prepared_case(tmp_path, kind="zone"):
    library, page, selection, plan, payload, records = body_case(tmp_path, kind)
    assignment, caption, _ = caption_for(selection, plan, library, records)
    phase = SimpleNamespace(payload=payload, actual_originals=records,
        history=[{"role": "user", "content": canonical_bytes(body_packet(records, assignment)).decode()}],
        operation_id="body-native", artifact_path=f"editorial/{selection.page_id}/body-native.json")
    body = finalize_body(phase, selection=selection, plan=plan, library=library)
    return library, page, selection, plan, body, assignment, caption


@pytest.mark.parametrize("kind", ["zone", "instance"])
def test_actual_composition_preserves_two_outputs_and_whole_public_link_projection(tmp_path, kind):
    library, _, selection, plan, body, assignment, caption = prepared_case(tmp_path, kind)
    bound, receipt = assemble_guide(body, caption, assignment=assignment, selection=selection, plan=plan,
        library=library, lore_targets=[], source_packet={"source_records": [{"evidence_id": "unrelated-cache-entry"}]})
    assert bound.draft.page.at_a_glance.text == caption.result.text
    raw = bound.draft.page.model_dump(mode="json")
    raw.pop("at_a_glance")
    assert raw == body.result.page.model_dump(mode="json")
    assert receipt.field_owners["/at_a_glance/text"] == "caption"
    assert {path for path, owner in receipt.field_owners.items() if owner == "body"} == set(body_authored_fields(body.result.page))
    assert bound.field_sources["/at_a_glance/text"] == caption.field_sources["/at_a_glance/text"]
    assert "unrelated-cache-entry" not in bound.offered_evidence_ids
    prepared = finalize_bound_links(bound, [], library=library)
    assert prepared.structurally_complete and prepared.page.at_a_glance.text == caption.result.text


@pytest.mark.parametrize("fault", ["different-frame", "stale-body-plan", "body-proof", "caption-delivery", "lore-catalog"])
def test_composition_rejects_stale_or_conflicting_authority(tmp_path, fault):
    library, _, selection, plan, body, assignment, caption = prepared_case(tmp_path)
    if fault == "different-frame":
        assignment.depiction_key = "another-opening"
    elif fault == "stale-body-plan":
        body.plan_sha256 = "0" * 64
    elif fault == "body-proof":
        body.field_sources = {}
    elif fault == "caption-delivery":
        caption.original_delivery["evidence_ids"] = []
    else:
        from pipeline.research.guide_authoring import ApprovedLoreTarget

        body.lore_targets = [ApprovedLoreTarget(id="extra", wiki_url="https://warcraft.wiki.gg/wiki/Extra", evidence_ids=[next(iter(body.original_records))])]
    with pytest.raises(ValueError):
        assemble_guide(body, caption, assignment=assignment, selection=selection, plan=plan,
            library=library, lore_targets=[], source_packet={})


def test_caption_only_and_body_only_replacements_preserve_the_other_component(tmp_path):
    library, _, selection, plan, body, assignment, caption = prepared_case(tmp_path)
    def assemble(b, c):
        return assemble_guide(b, c, assignment=assignment, selection=selection, plan=plan,
            library=library, lore_targets=[], source_packet={})[0]
    first = assemble(body, caption)
    changed_caption = caption.result.model_copy(deep=True)
    changed_caption.text = "Ancient trees shelter a woodland still tended by its keepers."
    phase = SimpleNamespace(payload=changed_caption, actual_originals={row["evidence_id"]: row for row in assignment.source_records},
                            operation_id="caption-two", artifact_path="editorial/caption-two.json")
    second_caption = finalize_caption(phase, assignment=assignment, library=library)
    second = assemble(body, second_caption)
    assert second.draft.page.currently == first.draft.page.currently
    changed_body = body.result.model_copy(deep=True)
    changed_body.page.currently.text = "The woodland keepers continue tending the trees."
    phase = SimpleNamespace(payload=changed_body, actual_originals=body.original_records,
        history=[{"role": "user", "content": canonical_bytes(body_packet(body.original_records, assignment)).decode()}],
        operation_id="body-two", artifact_path="editorial/body-two.json")
    second_body = finalize_body(phase, selection=selection, plan=plan, library=library)
    third = assemble(second_body, second_caption)
    assert third.draft.page.at_a_glance == second.draft.page.at_a_glance
    assert third.draft.page.currently.text == changed_body.page.currently.text


class BodyProvider:
    def __init__(self, payload, *, invalid=False):
        self.payload, self.invalid, self.requests = payload, invalid, []

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        raw = self.payload.model_dump(mode="json")
        if self.invalid:
            raw["field_evidence"][0]["evidence_ids"] = ["ev-cache-only"]
        return httpx.Response(200, json={"id": "body-result", "status": "completed", "output": [{
            "type": "function_call", "name": "submit_guide_body", "call_id": "body-call", "arguments": json.dumps(raw)}],
            "usage": {"input_tokens": 1000, "output_tokens": 100}})


@pytest.mark.parametrize("invalid", [False, True])
def test_body_real_phase_enforces_original_delivery_without_optional_custom_validator(tmp_path, invalid):
    provider = BodyProvider(None, invalid=invalid)
    run = make_run(tmp_path, provider)
    try:
        page = plain_page()
        page.zone_id = "zone-grove"
        units = list(caption_inputs(run.library)["accepted_originals"].values())
        selection, plan, _ = plan_for(page, run.library, units)
        raw = draft_for(page, units[0]["evidence_id"]).model_dump(mode="json")
        raw["page"].pop("at_a_glance")
        raw["field_evidence"] = [row for row in raw["field_evidence"] if row["field_path"] != "/at_a_glance/text"]
        provider.payload = GuideBodyDraftPayload.model_validate(raw)
        frame = caption_inputs(run.library)
        packet = {"source_records": units, "approved_lore_targets": [],
            "brief": {"depiction": frame["checked_opening"].model_dump(mode="json")},
            "independent_boundary": frame["boundary"].model_dump(mode="json"),
            "checked_source_frame": {"depiction_key": plan.plan.depiction_key,
                "checked_opening_sha256": digest(frame["checked_opening"].model_dump(mode="json")),
                "checked_boundary_sha256": digest(frame["boundary"].model_dump(mode="json"))}}
        if invalid:
            with pytest.raises(ResearchRuntimeError, match="within phase allowance"):
                body_phase(run, selection=selection, prepared_plan=plan, packet=packet, max_turns=1, name="guide-body-0")
        else:
            phase = body_phase(run, selection=selection, prepared_plan=plan, packet=packet, max_turns=1, name="guide-body-0")
            assert finalize_body(phase, selection=selection, plan=plan, library=run.library).result == provider.payload
        assert len(provider.requests) == 1 and run.state.data["counters"]["zone-grove-writer"] == 1
        assert [tool["name"] for tool in provider.requests[0]["tools"]] == ["submit_guide_body"]
        delivered = json.loads(next(item["content"] for item in provider.requests[0]["input"]
                                    if item.get("role") == "user"))
        assert delivered["planned_field_evidence_paths"] == {
            "required_authored_fields": list(body_authored_fields(provider.payload.page)),
            "optional_frozen_url_fields": list(frozen_url_fields(page)),
        }
        schema = provider.requests[0]["tools"][0]["parameters"]
        assert "at_a_glance" not in schema["$defs"]["ZoneBodyPageV1"]["properties"]
    finally:
        run.sources.close()
