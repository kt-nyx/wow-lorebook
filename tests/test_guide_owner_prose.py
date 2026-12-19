"""Small owner edits use existing originals without inventing material findings."""
from hashlib import sha256
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from test_guide_authoring import draft_for, plain_page, plan_for, sources

from pipeline.research.guide_authoring import finalize_author_draft
from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_owner_prose import (
    OwnerProseFieldRequest,
    OwnerProseRequest,
    load_owner_prose_request,
    owner_prose_scope,
    owner_prose_writer_packet,
    validate_owner_prose_targets,
)
from pipeline.research.runtime import canonical_bytes, digest


def write_binding(root, name, value):
    raw = canonical_bytes(value)
    (root / name).write_bytes(raw)
    return GuideArtifactBinding(root_id="unit", path=name, raw_sha256=sha256(raw).hexdigest(),
        canonical_payload_sha256=digest(value))


def record(field="/currently/text", page_id="zone-greenwood", evidence="ev-original"):
    return OwnerProseRequest.model_validate_json(canonical_bytes(dict(page_id=page_id,
        parent_page_sha256="1" * 64, user_instruction="Please fix the short explanation without changing the rest.",
        requests=[dict(key="clarity", field_paths=[field], instruction="Briefly identify the existing institution.",
            evidence_ids=[evidence])])))


def test_owner_request_is_not_a_synthetic_source_finding():
    packet = owner_prose_writer_packet(record())
    assert packet["factual_authority"] is False
    assert packet["owner_request"]["requests"][0]["instruction"]
    assert not {"source_review", "severity", "requested_action", "prose_review_findings"} & packet.keys()
    assert owner_prose_scope(SimpleNamespace(kind="owner_prose_return", work_scope={})) is None


@pytest.mark.parametrize("fault", ["page", "digest", "scope", "caption", "metadata"])
def test_owner_targets_are_exact_existing_non_caption_prose(fault):
    r = record("/at_a_glance/text" if fault == "caption" else "/currently/text")
    options = dict(page_id=r.page_id, page_sha256=r.parent_page_sha256,
        body_fields=r.body_fields, editable_fields={"/currently/text", "/at_a_glance/text"})
    if fault == "page":
        options["page_id"] = "zone-other"
    elif fault == "digest":
        options["page_sha256"] = "2" * 64
    elif fault == "scope":
        options["body_fields"] = {"/history_sections/0/body/text"}
    elif fault == "metadata":
        r = record("/story_invitations/0/map_target/x")
        options["body_fields"] = r.body_fields
    with pytest.raises(ValueError, match="guide, fields or caption"):
        validate_owner_prose_targets(r, **options)


@pytest.mark.parametrize("kind,field", [("zone", "/currently/text"), ("instance", "/overview/text")])
def test_exact_originals_and_prior_display_are_required(tmp_path, kind, field):
    library, units = sources(tmp_path)
    page = plain_page(kind)
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    prepared = finalize_author_draft(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=[])
    page_id = getattr(page, "zone_id", None) or page.instance_id
    r = record(field, page_id, units[0]["evidence_id"]).model_copy(update={"parent_page_sha256": prepared.page_sha256})
    scope = SimpleNamespace(owner_request=write_binding(tmp_path, "request.json", r.model_dump(mode="json")),
        prepared_draft=write_binding(tmp_path, "prepared.json", prepared.model_dump(mode="json")), body_fields=(field,))
    kwargs = dict(roots={"unit": tmp_path}, prior_draft=draft, prepared_draft=prepared,
        library=library, offered_evidence_ids={units[0]["evidence_id"]})
    assert load_owner_prose_request(scope, **kwargs) == r
    with pytest.raises(ValueError, match="not delivered"):
        load_owner_prose_request(scope, **{**kwargs, "offered_evidence_ids": set()})
    (tmp_path / "request.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="hash_mismatch"):
        load_owner_prose_request(scope, **kwargs)


def test_known_portrait_requests_include_both_display_leaves(tmp_path):
    library, units = sources(tmp_path)
    page = plain_page("instance")
    index = next(i for i, c in enumerate(page.characters)
        if not c.disclosure.identity_is_spoiler and not c.disclosure.presence_is_spoiler)
    field = f"/characters/{index}/default/description/text"
    selection, plan, _ = plan_for(page, library, units)
    draft = draft_for(page, units[0]["evidence_id"])
    prepared = finalize_author_draft(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=set(library._records), lore_targets=[])
    r = record(field, page.instance_id, units[0]["evidence_id"]).model_copy(
        update={"parent_page_sha256": prepared.page_sha256})
    scope = SimpleNamespace(owner_request=write_binding(tmp_path, "request.json", r.model_dump(mode="json")),
        prepared_draft=write_binding(tmp_path, "prepared.json", prepared.model_dump(mode="json")), body_fields=(field,))
    with pytest.raises(ValueError, match="default/revealed"):
        load_owner_prose_request(scope, roots={"unit": tmp_path}, prior_draft=draft,
            prepared_draft=prepared, library=library, offered_evidence_ids={units[0]["evidence_id"]})


def test_duplicate_requests_do_not_create_ambiguous_edit_permission():
    row = record().requests[0].model_dump(mode="json")
    with pytest.raises(ValidationError, match="repeats"):
        OwnerProseRequest.model_validate_json(canonical_bytes({**record().model_dump(mode="json"),
            "requests": [row, row]}))
    with pytest.raises(ValidationError, match="repeats"):
        OwnerProseFieldRequest.model_validate_json(canonical_bytes({**row, "evidence_ids": ["ev-a", "ev-a"]}))
